from __future__ import annotations

import asyncio

import pytest

from sa_home_devlab import protocol
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import (
    BASE,
    DONE,
    MODEL,
    PROJECT,
    call,
    claim_test,
    push_ref,
    register,
    submit,
)

store = hub_mcp_env.store
client = hub_mcp_env.client
alice = hub_mcp_env.alice
bob = hub_mcp_env.bob


async def test_devlab_test_with_depends_on_and_missing_ref(client, store, alice):
    await register(client, store, alice)
    _, first = await submit(client, alice)
    is_error, queued = await call(
        client, alice, protocol.TOOL_TEST, project=PROJECT, depends_on=[first["job"]["id"]]
    )
    assert not is_error
    expected_ref = protocol.AGENT_BRANCH_PREFIX + first["job"]["id"]
    assert queued["job"]["params"][protocol.FIELD_REF] == expected_ref
    assert queued["job"]["params"][protocol.PARAM_DEPENDS_ON] == [first["job"]["id"]]


async def test_devlab_test_with_fix_model(client, store, alice):
    await register(client, store, alice)
    _, first = await submit(client, alice)
    is_error, queued = await call(
        client,
        alice,
        protocol.TOOL_TEST,
        project=PROJECT,
        depends_on=[first["job"]["id"]],
        fix_model=MODEL,
    )
    assert not is_error
    assert queued["job"]["params"][protocol.PARAM_FIX_MODEL] == MODEL


async def test_devlab_test_fix_model_on_branch_ref(client, store, alice):
    await register(client, store, alice)
    is_error, queued = await call(
        client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, fix_model=MODEL
    )
    assert not is_error
    assert queued["job"]["params"][protocol.PARAM_FIX_MODEL] == MODEL


async def test_devlab_test_queues_without_waiting(client, store, alice):
    await register(client, store, alice)
    await push_ref(store, "test/alice/1")
    is_error, queued = await call(
        client, alice, protocol.TOOL_TEST, project=PROJECT, ref="test/alice/1", args=["-x"]
    )
    assert not is_error
    assert queued["result"] is None
    job = queued["job"]
    assert (job["kind"], job["status"]) == (protocol.JOB_KIND_TEST, protocol.STATUS_QUEUED)
    assert job["params"][protocol.FIELD_ARGS] == ["-x"]
    assert (await claim_test(store)).id == job["id"]


async def test_devlab_test_accepts_sha(client, store, alice):
    await register(client, store, alice)
    sha = await push_ref(store, "test/alice/1")
    is_error, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=sha)
    assert not is_error and queued["job"]["params"][protocol.FIELD_REF] == sha


@pytest.mark.parametrize("ref", ["test/alice/nope", "0" * 40, "-x"])
async def test_devlab_test_missing_ref_hints_push(client, store, alice, ref):
    await register(client, store, alice)
    is_error, text = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=ref)
    assert is_error and "git push" in text and "test/alice/" in text
    assert await store.queue.lookup.list_jobs() == []


@pytest.mark.parametrize("wait", [-1, protocol.TEST_WAIT_MAX_S + 1])
async def test_devlab_test_wait_is_bounded(client, store, alice, wait):
    await register(client, store, alice)
    is_error, _ = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=wait)
    assert is_error


async def test_devlab_test_wait_returns_result_in_time(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    job = None
    while job is None:
        await asyncio.sleep(0.01)
        job = await claim_test(store)
    assert not waiting.done()
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    is_error, done = await asyncio.wait_for(waiting, 2)
    assert not is_error
    assert done["job"]["status"] == protocol.STATUS_DONE
    assert done["result"][protocol.PAYLOAD_EXIT_CODE] == 1


async def test_devlab_test_wait_survives_requeue(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    job = None
    while job is None:
        await asyncio.sleep(0.01)
        job = await claim_test(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_REQUEUE, executor="pc")
    await asyncio.sleep(0.05)
    assert not waiting.done()
    again = await claim_test(store)
    assert again.id == job.id
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    is_error, done = await asyncio.wait_for(waiting, 2)
    assert not is_error
    assert done["job"]["status"] == protocol.STATUS_DONE


async def test_devlab_status_of_test_job_carries_result(client, store, alice):
    await register(client, store, alice)
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job_id = queued["job"]["id"]
    _, before = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert before["result"] is None
    job = await claim_test(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    _, after = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert after["status"] == protocol.STATUS_DONE
    assert after["result"][protocol.PAYLOAD_EXIT_CODE] == 1
    assert after["result"][protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_FAILED] == 1


async def test_devlab_status_of_agent_job_has_no_result(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    _, view = await call(client, alice, protocol.TOOL_STATUS, id=submitted["job"]["id"])
    assert "result" not in view


async def test_devlab_test_wait_failure_returns_reason(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    job = None
    while job is None:
        await asyncio.sleep(0.01)
        job = await claim_test(store)
    await store.queue.post_from_executor(
        job.id, protocol.MSG_FAILED, {protocol.PAYLOAD_TEXT: "нет образа"}, executor="pc"
    )
    _, failed = await asyncio.wait_for(waiting, 2)
    assert failed["job"]["status"] == protocol.STATUS_FAILED
    assert failed["result"][protocol.PAYLOAD_TEXT] == "нет образа"


async def test_devlab_test_wait_timeout_returns_id_and_result_goes_to_inbox(
    client, store, alice, monkeypatch
):
    await register(client, store, alice)
    monkeypatch.setattr(protocol, "TEST_WAIT_MAX_S", 1)
    started = asyncio.get_running_loop().time()
    is_error, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=1)
    assert not is_error and queued["result"] is None
    assert queued["job"]["status"] == protocol.STATUS_QUEUED
    assert asyncio.get_running_loop().time() - started < 3
    job = await claim_test(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    _, inbox = await call(client, alice, protocol.TOOL_INBOX)
    assert [m["kind"] for m in inbox["messages"]] == [protocol.MSG_TEST_DONE]


async def test_devlab_test_wait_does_not_block_other_requests(client, store, alice, bob):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    is_error, projects = await asyncio.wait_for(call(client, bob, protocol.TOOL_PROJECTS), 1)
    assert not is_error and projects == [PROJECT]
    assert (await asyncio.wait_for(client.get(protocol.HTTP_HEALTH_PATH), 1)).status == 200
    waiting.cancel()


async def test_devlab_test_log_returns_tail_and_ref(client, store, alice, bob, monkeypatch):
    await register(client, store, alice)
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job_id = queued["job"]["id"]
    is_error, text = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id)
    assert is_error and "нет файла" in text
    directory = store.logs_root / job_id
    directory.mkdir(parents=True)
    (directory / protocol.LOG_FILE_OUTPUT).write_text("0123456789")
    (directory / protocol.LOG_FILE_JUNIT).write_text("<xml/>")
    _, full = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id)
    assert (full["text"], full["truncated"], full["bytes"], full["ref"]) == (
        "0123456789",
        False,
        10,
        BASE,
    )
    monkeypatch.setattr(protocol, "LOG_TAIL_MAX_BYTES", 4)
    _, tail = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id)
    assert (tail["text"], tail["truncated"]) == ("6789", True)
    _, junit = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_JUNIT)
    assert junit["text"] == "ml/>"
    is_error, _ = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file="../x")
    assert is_error
    is_error, _ = await call(client, bob, protocol.TOOL_TEST_LOG, id=job_id)
    assert is_error


async def test_devlab_test_log_rejects_agent_job(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    is_error, _ = await call(client, alice, protocol.TOOL_TEST_LOG, id=submitted["job"]["id"])
    assert is_error


async def test_devlab_test_log_serves_agent_steps_journal(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    directory = store.logs_root / job_id
    directory.mkdir(parents=True)
    (directory / protocol.LOG_FILE_STEPS).write_text('{"step": 1}\n')
    _, data = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_STEPS)
    assert data["text"] == '{"step": 1}\n'
    assert protocol.FIELD_REF not in data
    is_error, _ = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_JUNIT)
    assert is_error
