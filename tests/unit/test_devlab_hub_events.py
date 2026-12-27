from __future__ import annotations

from typing import Any

import pytest

from sa_home_devlab import protocol as S
from sa_home_devlab.hub.store import HubStore

PROJECT = "demo"
MODEL = "test-model"
EXECUTOR = "worker-node"
CLIENT = "claude-laptop"
TASK = "# цель\nсделать"


class RecordingEmitter:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, event_type: str, data: dict[str, Any]) -> None:
        self.events.append((event_type, data))


@pytest.fixture
async def store_with_emitter(tmp_path):
    emitter = RecordingEmitter()
    store = HubStore(tmp_path, emitter=emitter)
    await store.open()
    await store.queue.projects.add_project(PROJECT)
    yield store, emitter
    await store.close()


@pytest.fixture
async def store(tmp_path):
    s = HubStore(tmp_path)
    await s.open()
    await s.queue.projects.add_project(PROJECT)
    yield s
    await s.close()


async def submit(queue):
    return await queue.submit(CLIENT, PROJECT, MODEL, TASK)


async def running_job(queue):
    job = await submit(queue)
    await queue.dispatch.claim(EXECUTOR, [MODEL])
    return job


async def test_question_emits_devlab_job(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    await store.queue.post_from_executor(job.id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: "как делать?"})
    assert len(emitter.events) == 1
    event_type, payload = emitter.events[0]
    assert event_type == "devlab_job"
    assert payload["job_id"] == job.id
    assert payload["kind"] == "question"
    assert payload["text"] == "как делать?"
    assert payload["project"] == PROJECT
    assert payload["epic"] == ""
    assert payload["profile"] == "executor"


async def test_done_emits_devlab_job(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    await store.queue.post_from_executor(job.id, S.MSG_DONE)
    assert len(emitter.events) == 1
    event_type, payload = emitter.events[0]
    assert event_type == "devlab_job"
    assert payload["job_id"] == job.id
    assert payload["kind"] == "done"
    assert payload["project"] == PROJECT


async def test_flag_stalled_emits_stalled(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    await store.queue.observation.flag_stalled(threshold_s=0, executor_alive=False)
    stalled = [e for e in emitter.events if e[0] == "devlab_job" and e[1]["kind"] == "stalled"]
    assert len(stalled) == 1
    assert stalled[0][1]["job_id"] == job.id
    assert stalled[0][1]["project"] == PROJECT


async def test_hub_queue_without_emitter_works_as_before(store):
    job = await running_job(store.queue)
    msg = await store.queue.post_from_executor(job.id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: "?"})
    assert msg.kind == S.MSG_QUESTION
    assert (await store.queue.lookup.get_job(job.id)).status == S.STATUS_WAITING_OWNER


async def test_text_longer_than_300_truncated(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    long_text = "а" * 500
    await store.queue.post_from_executor(job.id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: long_text})
    assert len(emitter.events) == 1
    _, payload = emitter.events[0]
    assert payload["kind"] == "question"
    assert len(payload["text"]) == 300
    assert payload["text"] == long_text[:300]


async def test_epic_from_epic_tasks(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    async with store.queue.transactions.db.transaction() as conn:
        await conn.execute(
            "INSERT INTO epics (id, client, project, base_branch, branch, status, created)"
            " VALUES (?, ?, ?, ?, ?, ?, '')",
            ("epic-1", CLIENT, PROJECT, "base/main", "epic/epic-1", "active"),
        )
        await conn.execute(
            "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths,"
            " depends_on, job_id, outcome, commit_sha, failures)"
            " VALUES (?, 0, 't', 'task', ?, '', '[]', '[]', ?, '', '', 0)",
            ("epic-1", MODEL, job.id),
        )
    await store.queue.post_from_executor(job.id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: "vopros"})
    assert len(emitter.events) == 1
    _, payload = emitter.events[0]
    assert payload["epic"] == "epic-1"


async def test_profile_from_params(store_with_emitter):
    store, emitter = store_with_emitter
    job = await store.queue.submit(CLIENT, PROJECT, MODEL, TASK, profile="tester")
    await store.queue.dispatch.claim(EXECUTOR, [MODEL])
    await store.queue.post_from_executor(job.id, S.MSG_DONE)
    assert len(emitter.events) == 1
    _, payload = emitter.events[0]
    assert payload["profile"] == "tester"


async def test_profile_empty_when_not_in_params(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    import json
    async with store.queue.transactions.db.transaction() as conn:
        cur = await conn.execute("SELECT params FROM jobs WHERE id = ?", (job.id,))
        row = await cur.fetchone()
        params = json.loads(row["params"])
        params.pop(S.PARAM_PROFILE, None)
        await conn.execute(
            "UPDATE jobs SET params = ? WHERE id = ?",
            (json.dumps(params), job.id),
        )
    await store.queue.post_from_executor(job.id, S.MSG_DONE)
    assert len(emitter.events) == 1
    _, payload = emitter.events[0]
    assert payload["profile"] == ""


async def test_text_empty_when_no_payload_text(store_with_emitter):
    store, emitter = store_with_emitter
    job = await running_job(store.queue)
    await store.queue.post_from_executor(job.id, S.MSG_DONE)
    assert len(emitter.events) == 1
    _, payload = emitter.events[0]
    assert payload["text"] == ""
