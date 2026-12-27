from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.hub import mcp_limits
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import (
    BASE,
    MODEL,
    PARTS,
    PROJECT,
    all_jobs_app,
    call,
    goal_for_length,
    headers_for,
    register,
    submit,
)

store = hub_mcp_env.store
client = hub_mcp_env.client
alice = hub_mcp_env.alice
bob = hub_mcp_env.bob


async def test_job_lifecycle(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    assert submitted["job"]["base_branch"] == BASE
    assert submitted["warnings"]

    _, page = await call(client, alice, protocol.TOOL_LIST, statuses=[protocol.STATUS_QUEUED])
    jobs = page["jobs"]
    assert [j["id"] for j in jobs] == [job_id]
    assert "task" not in jobs[0] and "params" not in jobs[0]
    assert jobs[0][protocol.PARAM_PROFILE] == protocol.DEFAULT_PROFILE
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert detail["task"] == "## Цель\ng\n\n## Границы\nb\n"

    claimed = await store.queue.dispatch.claim("pc", [MODEL])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await store.queue.post_from_executor(
        job_id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "как?"}, executor="pc"
    )

    _, waiting = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert waiting["question"] == "как?"
    _, page = await call(client, alice, protocol.TOOL_LIST, statuses=[protocol.STATUS_WAITING_OWNER])
    assert page["jobs"][0]["question"] == "как?"

    _, first = await call(client, alice, protocol.TOOL_INBOX)
    assert [m["kind"] for m in first["messages"]] == [protocol.MSG_QUESTION]
    _, again = await call(client, alice, protocol.TOOL_INBOX)
    assert again["messages"] == []
    _, history = await call(client, alice, protocol.TOOL_INBOX, unread=False, job_id=job_id)
    assert [(m["kind"], m["read"]) for m in history["messages"]] == [(protocol.MSG_QUESTION, True)]
    _, answered = await call(client, alice, protocol.TOOL_ANSWER, id=job_id, text="так")
    assert answered["status"] == protocol.STATUS_RUNNING

    _, stopped = await call(client, alice, protocol.TOOL_STOP, id=job_id)
    assert stopped["status"] == protocol.STATUS_STOPPED
    _, resumed = await call(client, alice, protocol.TOOL_RESUME, id=job_id, text="правки", model="other")
    assert resumed["status"] == protocol.STATUS_QUEUED
    assert resumed["warnings"]
    assert (await store.queue.lookup.get_job(job_id)).model == "other"
    _, unlocked = await call(client, alice, protocol.TOOL_RESUME, id=job_id, unlock=["tests/test_a.py"])
    assert unlocked["status"] == protocol.STATUS_QUEUED


async def test_known_model_gives_no_warning(client, store, alice):
    await register(client, store, alice)
    gateway = await store.issue_token("gw", protocol.ROLE_GATEWAY)
    principal = await store.authenticate(gateway)
    await store.heartbeat(principal, {protocol.FIELD_MODELS: [{protocol.MODEL_NAME: MODEL}]})
    _, catalog = await call(client, alice, protocol.TOOL_MODELS)
    assert [m[protocol.MODEL_NAME] for m in catalog] == [MODEL]
    _, submitted = await submit(client, alice)
    assert submitted["warnings"] == []


async def test_submit_without_base_branch_pushed(client, store, alice):
    await register(client, store, alice)
    is_error, text = await submit(client, alice, base_branch="base/missing")
    assert is_error and "git push" in text and "base/missing" in text
    assert protocol.TOOL_BASE in text and protocol.TOOL_BRANCHES in text
    assert await store.queue.lookup.list_jobs() == []


async def test_task_is_composed_from_parts_in_order(client, store, alice):
    await register(client, store, alice)
    parts = {
        protocol.TASK_BOUNDS: "Менять можно только a.py.",
        protocol.TASK_SOURCES: "docs/a.md",
        protocol.TASK_EXAMPLE: "b.py",
        protocol.TASK_GOAL: "Сейчас нет.\nНужно, чтобы было.",
    }
    _, submitted = await submit(client, alice, **parts)
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=submitted["job"]["id"])
    assert detail["task"] == (
        "## Цель\nСейчас нет.\nНужно, чтобы было.\n\n## Образец\nb.py\n\n"
        "## Источники\ndocs/a.md\n\n## Границы\nМенять можно только a.py.\n"
    )


@pytest.mark.parametrize(
    "overrides, fragment",
    [
        ({"task": "# t"}, "goal и bounds"),
        ({protocol.TASK_GOAL: "  "}, "нужно поле goal"),
        ({protocol.TASK_BOUNDS: ""}, "нужно поле bounds"),
    ],
)
async def test_submit_without_parts_is_refused(client, store, alice, overrides, fragment):
    await register(client, store, alice)
    is_error, text = await submit(client, alice, **overrides)
    assert is_error and fragment in text
    assert await store.queue.lookup.list_jobs() == []


async def test_task_at_limit_is_queued(client, store, alice):
    await register(client, store, alice)
    gateway = await store.issue_token("gw", protocol.ROLE_GATEWAY)
    principal = await store.authenticate(gateway)
    await store.heartbeat(principal, {protocol.FIELD_MODELS: [{protocol.MODEL_NAME: MODEL}]})
    goal = goal_for_length(protocol.TASK_LONG_CHARS)
    is_error, submitted = await submit(client, alice, goal=goal)
    assert not is_error
    assert submitted["job"]["id"]
    assert submitted["warnings"] == []


async def test_long_task_is_rejected(client, store, alice):
    await register(client, store, alice)
    size = protocol.TASK_LONG_CHARS + 1
    is_error, text = await submit(client, alice, goal=goal_for_length(size))
    assert is_error
    assert str(size) in text and "не поставлена" in text
    assert await store.queue.lookup.list_jobs() == []


async def test_title_heads_task_and_shows_in_list_and_status(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, title="  Заголовок задачи ")
    job_id = submitted["job"]["id"]
    assert submitted["job"][protocol.FIELD_TITLE] == "Заголовок задачи"
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert detail["task"] == "# Заголовок задачи\n\n## Цель\ng\n\n## Границы\nb\n"
    assert detail[protocol.FIELD_TITLE] == "Заголовок задачи"
    _, page = await call(client, alice, protocol.TOOL_LIST)
    assert [job[protocol.FIELD_TITLE] for job in page["jobs"]] == ["Заголовок задачи"]


@pytest.mark.parametrize("title", [None, "", "   "])
async def test_submit_without_title_keeps_task_as_before(client, store, alice, title):
    await register(client, store, alice)
    overrides = {} if title is None else {"title": title}
    _, submitted = await submit(client, alice, **overrides)
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=submitted["job"]["id"])
    assert detail["task"] == "## Цель\ng\n\n## Границы\nb\n"
    assert detail[protocol.FIELD_TITLE] == ""


async def test_multiline_title_is_refused(client, store, alice):
    await register(client, store, alice)
    is_error, text = await submit(client, alice, title="a\nb")
    assert is_error and "title — одна строка" in text
    assert await store.queue.lookup.list_jobs() == []


async def test_title_counts_toward_task_length(client, store, alice):
    await register(client, store, alice)
    goal = goal_for_length(protocol.TASK_LONG_CHARS)
    is_error, text = await submit(client, alice, goal=goal, title="T")
    assert is_error and "не поставлена" in text
    assert await store.queue.lookup.list_jobs() == []


async def test_long_bench_task_is_queued(client, store, alice):
    await register(client, store, alice)
    goal = goal_for_length(protocol.TASK_LONG_CHARS + 1)
    is_error, submitted = await submit(client, alice, goal=goal, purpose=protocol.PURPOSE_BENCH)
    assert not is_error
    assert submitted["job"]["id"]


async def test_submit_with_profile(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, profile="docs")
    assert submitted["job"]["params"]["profile"] == "docs"


async def test_submit_with_purpose(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, purpose="bench")
    assert submitted["job"]["params"]["purpose"] == "bench"


async def test_submit_with_depends_on(client, store, alice):
    await register(client, store, alice)
    _, first = await submit(client, alice)
    _, second = await submit(client, alice, depends_on=[first["job"]["id"]])
    assert second["job"]["params"]["depends_on"] == [first["job"]["id"]]


@pytest.mark.parametrize("deps", [0, 1, 2])
async def test_submit_without_base_branch_needs_single_dependency(client, store, alice, deps):
    await register(client, store, alice)
    first = [(await submit(client, alice))[1]["job"]["id"] for _ in range(deps)]
    arguments = {"project": PROJECT, "model": MODEL, **PARTS, "depends_on": first}
    is_error, reply = await call(client, alice, protocol.TOOL_SUBMIT, **arguments)
    assert is_error is (deps != 1)
    if deps == 1:
        assert reply["job"]["base_branch"] == protocol.AGENT_BRANCH_PREFIX + first[0]


async def test_submit_with_fallback(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, fallback="openrouter-free")
    assert submitted["job"]["params"]["fallback"] == "openrouter-free"


async def test_release_requires_waiting_owner(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    is_error, text = await call(client, alice, protocol.TOOL_RELEASE, id=submitted["job"]["id"])
    assert is_error and "release" in text


async def test_other_client_sees_nothing(client, store, alice, bob):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    assert (await call(client, bob, protocol.TOOL_LIST))[1]["jobs"] == []
    assert (await call(client, bob, protocol.TOOL_STATUS, id=job_id))[0]
    assert (await call(client, bob, protocol.TOOL_STOP, id=job_id))[0]
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    assert (await call(client, bob, protocol.TOOL_INBOX))[1]["messages"] == []


async def test_devlab_review_writes_and_reads(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    claimed = await store.queue.dispatch.claim("pc", [MODEL])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await store.queue.post_from_executor(job_id, protocol.MSG_DONE, executor="pc")

    is_error, written = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED_WITH_FIXES,
        issues=[{"tag": protocol.ISSUE_SCOPE, "note": "лишний рефакторинг"}],
        fix_commit="abc123",
        tests="test_job_id",
    )
    assert not is_error
    assert written[protocol.FIELD_VERDICT] == protocol.REVIEW_ACCEPTED_WITH_FIXES
    assert written[protocol.FIELD_ISSUES] == [{"tag": protocol.ISSUE_SCOPE, "note": "лишний рефакторинг"}]
    assert written[protocol.FIELD_FIX_COMMIT] == "abc123"
    assert written[protocol.FIELD_TESTS] == "test_job_id"

    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS)
    assert not is_error
    assert len(reviews_list["reviews"]) == 1
    review = reviews_list["reviews"][0]
    assert review[protocol.FIELD_VERDICT] == protocol.REVIEW_ACCEPTED_WITH_FIXES
    assert review[protocol.FIELD_ISSUES] == [{"tag": protocol.ISSUE_SCOPE, "note": "лишний рефакторинг"}]
    assert review[protocol.FIELD_FIX_COMMIT] == "abc123"
    assert review[protocol.FIELD_TESTS] == "test_job_id"


async def test_devlab_review_invalid_verdict_is_tool_error(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    is_error, text = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict="invalid_verdict",
        issues=[],
    )
    assert is_error
    assert "вердикт" in text.lower()


async def test_devlab_review_invalid_issue_tag_is_tool_error(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    is_error, text = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED,
        issues=[{"tag": "bad_tag", "note": "note"}],
    )
    assert is_error
    assert "метка" in text.lower()


@pytest.mark.parametrize(
    "tag",
    [protocol.ISSUE_SCOPE, protocol.ISSUE_TASK_SPEC],
)
async def test_devlab_review_accepts_issue_tag(client, store, alice, tag):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    is_error, written = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED,
        issues=[{"tag": tag, "note": "note"}],
    )
    assert not is_error
    assert written[protocol.FIELD_ISSUES] == [{"tag": tag, "note": "note"}]


async def test_devlab_reviews_filter_by_model_and_since(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    claimed = await store.queue.dispatch.claim("pc", [MODEL])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await store.queue.post_from_executor(job_id, protocol.MSG_DONE, executor="pc")

    await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED,
        issues=[],
    )

    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS, model=MODEL)
    assert not is_error
    assert len(reviews_list["reviews"]) == 1

    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS, model="other")
    assert not is_error
    assert reviews_list["reviews"] == []

    from datetime import datetime, timedelta

    future = (datetime.now() + timedelta(days=1)).isoformat()
    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS, since=future)
    assert not is_error
    assert reviews_list["reviews"] == []


@pytest.mark.parametrize("arguments", [{"limit": 0}, {"limit": mcp_limits.LIST_MAX_LIMIT + 1}, {"offset": -1}])
async def test_list_rejects_bad_page(client, store, alice, arguments):
    is_error, text = await call(client, alice, protocol.TOOL_LIST, **arguments)
    assert is_error and text


async def test_list_pages_newest_first_with_total(client, store, alice):
    await register(client, store, alice)
    submitted = [(await submit(client, alice))[1]["job"]["id"] for _ in range(3)]
    _, first = await call(client, alice, protocol.TOOL_LIST, limit=2)
    assert first["total"] == 3
    assert [job["id"] for job in first["jobs"]] == submitted[:0:-1]
    _, rest = await call(client, alice, protocol.TOOL_LIST, limit=2, offset=2)
    assert [job["id"] for job in rest["jobs"]] == [submitted[0]]


async def test_all_jobs_client_sees_and_runs_foreign_jobs(store, alice):
    operator = await headers_for(store, "other")
    async with TestClient(TestServer(await all_jobs_app(store, "other"))) as client:
        await register(client, store, alice)
        _, submitted = await submit(client, alice)
        job_id = submitted["job"]["id"]
        _, page = await call(client, operator, protocol.TOOL_LIST)
        assert [job["id"] for job in page["jobs"]] == [job_id]
        assert page["jobs"][0]["client"] == "alice"
        _, mine = await call(client, operator, protocol.TOOL_LIST, client="other")
        assert mine["jobs"] == []
        assert not (await call(client, operator, protocol.TOOL_STATUS, id=job_id))[0]
        _, stopped = await call(client, operator, protocol.TOOL_STOP, id=job_id)
        assert stopped["status"] == protocol.STATUS_STOPPED
        _, resumed = await call(client, operator, protocol.TOOL_RESUME, id=job_id, text="ещё")
        assert resumed["status"] == protocol.STATUS_QUEUED
        assert (await store.queue.lookup.get_job(job_id)).client == "alice"
        _, own = await submit(client, operator)
        assert own["job"]["client"] == "other"
        assert (await call(client, alice, protocol.TOOL_STATUS, id=own["job"]["id"]))[0]
