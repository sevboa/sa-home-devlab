from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import BASE, DONE, MODEL, PROJECT, call, claim_test, register, submit

store = hub_mcp_env.store
client = hub_mcp_env.client
alice = hub_mcp_env.alice
bob = hub_mcp_env.bob


@pytest.mark.parametrize("tool", [protocol.TOOL_STATUS, protocol.TOOL_INBOX])
async def test_repeated_identical_call_is_marked_unchanged(client, store, alice, bob, tool):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    arguments = {protocol.FIELD_ID: submitted["job"]["id"]} if tool == protocol.TOOL_STATUS else {}
    _, first = await call(client, alice, tool, **arguments)
    _, second = await call(client, alice, tool, **arguments)
    _, third = await call(client, alice, tool, **arguments)
    assert protocol.FIELD_UNCHANGED not in first
    assert second[protocol.FIELD_UNCHANGED] is True
    assert third[protocol.FIELD_UNCHANGED] is True
    assert second[protocol.FIELD_NOTE]


async def grow_progress_counters(store, job_id):
    await store.queue.post_from_executor(
        job_id,
        protocol.MSG_STEP_DONE,
        {protocol.PAYLOAD_TOKENS: 500, protocol.PAYLOAD_COST_USD: 0.25},
        executor="pc",
    )
    await store.queue.observation.note_live({job_id: {protocol.FIELD_MODEL_STEPS: 7, protocol.FIELD_FOLDS: 1}})


async def ask_question(store, job_id):
    await store.queue.post_from_executor(
        job_id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "как?"}, executor="pc"
    )


@pytest.mark.parametrize(
    ("change", "expect_unchanged"),
    [(grow_progress_counters, True), (ask_question, False)],
    ids=["counters_grew", "status_changed"],
)
async def test_running_job_status_is_unchanged_only_without_meaningful_change(
    client, store, alice, change, expect_unchanged
):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    await change(store, job_id)
    _, after = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert (protocol.FIELD_UNCHANGED in after) is expect_unchanged


async def test_unchanged_is_kept_per_client(client, store, alice, bob):
    await call(client, alice, protocol.TOOL_INBOX)
    await call(client, alice, protocol.TOOL_INBOX)
    _, other = await call(client, bob, protocol.TOOL_INBOX)
    assert protocol.FIELD_UNCHANGED not in other


async def test_inbox_with_new_message_is_not_unchanged(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    await call(client, alice, protocol.TOOL_INBOX)
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(
        job_id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "как?"}, executor="pc"
    )
    _, news = await call(client, alice, protocol.TOOL_INBOX)
    assert protocol.FIELD_UNCHANGED not in news
    assert len(news["messages"]) == 1


async def test_inbox_drops_test_log_and_filters_by_date(client, store, alice):
    await register(client, store, alice)
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job = await claim_test(store)
    long_log = "." * 5000
    await store.queue.post_from_executor(
        job.id, protocol.MSG_TEST_DONE, {**DONE, protocol.PAYLOAD_TAIL: long_log}, executor="pc"
    )
    _, later = await call(client, alice, protocol.TOOL_INBOX, after="2999-01-01")
    assert later["messages"] == []
    _, found = await call(client, alice, protocol.TOOL_INBOX, job_id=queued["job"]["id"], before="2999-01-01")
    [message] = found["messages"]
    assert message["kind"] == protocol.MSG_TEST_DONE
    assert protocol.PAYLOAD_TAIL not in message["payload"]
    is_error, text = await call(client, alice, protocol.TOOL_INBOX, after="вчера")
    assert is_error and "вчера" in text
