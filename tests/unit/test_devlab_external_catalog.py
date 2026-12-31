from __future__ import annotations

from datetime import date, timedelta

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabAdvisorConfig
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.hub.epic_plan import PlanTask
from sa_home_devlab.hub.task_advisor import AdviceRequest, TaskAdvisor
from tests.unit import test_devlab_executor_flow as executor_tests

env = executor_tests.env


async def _send_gateway_heartbeat(env, gateway_name: str, model: str) -> None:
    token = await env.store.issue_token(gateway_name, protocol.ROLE_GATEWAY)
    principal = await env.store.authenticate(token)
    await env.store.heartbeat(
        principal,
        {
            protocol.FIELD_URL: "http://gw.test:8721",
            protocol.FIELD_MODELS: [
                {
                    protocol.MODEL_NAME: model,
                    protocol.MODEL_KIND: protocol.MODEL_KIND_LLAMACPP,
                    protocol.MODEL_REMOTE: False,
                }
            ],
        },
    )


async def _send_executor_heartbeat(env, model: str, quota_ok: bool) -> None:
    principal = await env.store.authenticate(env.executor_token)
    await env.store.heartbeat(
        principal,
        {
            protocol.FIELD_BUSY: False,
            protocol.FIELD_JOBS: [],
            protocol.FIELD_MODELS: [
                {
                    protocol.MODEL_NAME: model,
                    protocol.MODEL_KIND: protocol.MODEL_KIND_EXTERNAL,
                    protocol.MODEL_REMOTE: True,
                }
            ],
            protocol.FIELD_LIMITS: {
                model: {
                    protocol.LIMIT_QUOTA_OK: quota_ok,
                    protocol.LIMIT_REASON: "" if quota_ok else "daily_limit",
                    protocol.LIMIT_BUCKETS: {"weekly": 0.8},
                    protocol.LIMIT_DAILY_SPENT_PCT: 10.0 if not quota_ok else 1.0,
                    protocol.LIMIT_DAILY_LIMIT_PCT: 10.0,
                    protocol.LIMIT_DAILY_UNLOCKED: False,
                }
            },
        },
    )


async def test_catalog_includes_executor_external_models_and_limits(env):
    await _send_gateway_heartbeat(env, "gw-1", "model-small")
    await _send_executor_heartbeat(env, "cli-one", quota_ok=False)

    catalog = await env.store.models()
    by_name = {entry[protocol.MODEL_NAME]: entry for entry in catalog}

    assert "model-small" in by_name
    assert "cli-one" in by_name
    assert by_name["cli-one"][protocol.MODEL_KIND] == protocol.MODEL_KIND_EXTERNAL
    assert by_name["cli-one"][protocol.FIELD_LIMITS]["cli-one"][protocol.LIMIT_QUOTA_OK] is False


async def test_claim_skips_external_without_quota_and_uses_fallback(env):
    await _send_gateway_heartbeat(env, "gw-1", "model-small")
    await _send_executor_heartbeat(env, "cli-one", quota_ok=False)

    waiting_job = await env.store.queue.submit("client1", "demo", "cli-one", "# Task 1\nBody")
    fallback_job = await env.store.queue.submit(
        "client1",
        "demo",
        "cli-one",
        "# Task 2\nBody",
        fallback="model-small",
    )

    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)

    claimed = await hub.claim([protocol.JOB_KIND_AGENT], ["cli-one", "model-small"])
    assert claimed is not None
    assert claimed.id == fallback_job.id
    assert claimed.model == "model-small"
    assert claimed.params[protocol.PARAM_ORIGINAL_MODEL] == "cli-one"

    nothing = await hub.claim([protocol.JOB_KIND_AGENT], ["cli-one"])
    assert nothing is None
    still_queued = await env.store.queue.lookup.get_job(waiting_job.id)
    assert still_queued.status == protocol.STATUS_QUEUED


async def test_claim_delivers_external_when_quota_ok(env):
    await _send_executor_heartbeat(env, "cli-one", quota_ok=True)
    job = await env.store.queue.submit("client1", "demo", "cli-one", "# Task\nBody")

    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)

    claimed = await hub.claim([protocol.JOB_KIND_AGENT], ["cli-one"])
    assert claimed is not None
    assert claimed.id == job.id
    assert claimed.model == "cli-one"


async def test_claim_waits_when_gateway_silent_and_only_external_online(env):
    await _send_executor_heartbeat(env, "cli-one", quota_ok=True)
    job = await env.store.queue.submit(
        "client1",
        "demo",
        "model-small",
        "# Task\nBody",
        fallback="cli-one",
    )

    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)

    claimed = await hub.claim([protocol.JOB_KIND_AGENT], ["cli-one"])
    assert claimed is None
    still_queued = await env.store.queue.lookup.get_job(job.id)
    assert still_queued.status == protocol.STATUS_QUEUED


async def test_ask_and_advisor_reject_external_model(env):
    await _send_gateway_heartbeat(env, "gw-1", "model-small")
    await _send_executor_heartbeat(env, "cli-one", quota_ok=True)

    with pytest.raises(AssertionError, match="cli-one"):
        await env.mcp.call(
            protocol.TOOL_ASK,
            project="demo",
            template="Question: {q}",
            fields={"q": "hi"},
            model="cli-one",
        )

    advisor = TaskAdvisor(
        DevlabAdvisorConfig(model="cli-one", projects=["demo"]),
        env.store,
    )
    outcome = await advisor.advise(
        AdviceRequest("client1", "demo", "main", "Title", [PlanTask("Title", "# Task", "cli-one", "executor")])
    )
    assert outcome.warning is not None
    assert outcome.warning.key == "advice_absent"

    await env.push("base/main", {"a.txt": b"x\n"})
    created = await env.mcp.call(
        protocol.TOOL_SUBMIT,
        project="demo",
        model="cli-one",
        goal="Goal",
        bounds="Bounds",
        base_branch="base/main",
    )
    assert created["job"]["model"] == "cli-one"


async def test_heartbeat_returns_quota_unlocked_only_for_today(env):
    day = date(2026, 6, 15)
    env.store._today = lambda: day
    await env.store.unlock_quota("cli-one")

    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)

    reply_today = await hub.heartbeat({protocol.FIELD_BUSY: False, protocol.FIELD_JOBS: []})
    assert reply_today[protocol.FIELD_QUOTA_UNLOCKED] == {"cli-one": "2026-06-15"}

    env.store._today = lambda: day + timedelta(days=1)
    reply_next_day = await hub.heartbeat({protocol.FIELD_BUSY: False, protocol.FIELD_JOBS: []})
    assert reply_next_day[protocol.FIELD_QUOTA_UNLOCKED] == {}
