from __future__ import annotations

import asyncio
import contextlib
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.executor.agent_state import (
    AGENT_STATE_FILE,
    OUTBOX_FILE,
    AgentState,
    Outbox,
    OutboxItem,
    ParkedEntry,
)
from sa_home_devlab.executor.agent_worker import AgentSettings, AgentWorker
from sa_home_devlab.executor.app import beat_forever
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.state_io import save_model
from sa_home_devlab.executor.worker import (
    STATE_FILE,
    ExecutorState,
    TestWorker,
    WorkerLoops,
    WorkerSettings,
    heartbeat_body,
    send_heartbeat,
)
from sa_home_devlab.hub.app import build_hub_app
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.wire import Job
from tests.unit.support.fakes import FakeNodes, FakeTestRunner, StaticCatalog

CLIENT = "client-node"
EXECUTOR = "executor-node"
OTHER_EXECUTOR = "other-executor"
MODEL = "test-model"
PROJECT = "demo"
REQUEUE_TEXT = "исполнитель не ведёт это задание"
START_TIME = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
OMIT = object()


class FakeHeartbeatHub:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.received = asyncio.Event()

    async def heartbeat(self, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        self.received.set()
        return {protocol.FIELD_QUEUED: 0}


class StubWorker:
    def __init__(self, jobs: list[str], held: list[str]) -> None:
        self._jobs = jobs
        self._held = held

    def scrub(self, text: str) -> str:
        return text

    @property
    def jobs(self) -> list[str]:
        return list(self._jobs)

    @property
    def held_jobs(self) -> list[str]:
        return list(self._held)

    @property
    def progress(self) -> dict[str, int]:
        return {}

    @property
    def live(self) -> dict[str, dict[str, Any]]:
        return {}


def make_worker_settings(work_dir: Path) -> WorkerSettings:
    return WorkerSettings(
        hub_url="http://hub.invalid",
        token="executor-token",
        work_dir=work_dir,
        poll_interval_s=1.0,
        heartbeat_interval_s=1.0,
    )


def make_agent_settings(work_dir: Path) -> AgentSettings:
    return AgentSettings(
        hub_url="http://hub.invalid",
        token="executor-token",
        work_dir=work_dir,
        poll_interval_s=1.0,
        heartbeat_interval_s=1.0,
    )


@pytest.fixture
async def store(tmp_path: Path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await hub_store.queue.projects.add(PROJECT)
    yield hub_store
    await hub_store.close()


async def start_job(
    store: HubStore, kind: str = protocol.JOB_KIND_AGENT, executor: str = EXECUTOR
) -> Job:
    if kind == protocol.JOB_KIND_AGENT:
        await store.queue.submit(CLIENT, PROJECT, MODEL, "# цель")
        claimed = await store.queue.dispatch.claim(executor, [MODEL], [protocol.JOB_KIND_AGENT])
    elif kind == protocol.JOB_KIND_TEST:
        await store.queue.submit_test(CLIENT, PROJECT, "master")
        claimed = await store.queue.dispatch.claim(executor, [], [protocol.JOB_KIND_TEST])
    elif kind == protocol.JOB_KIND_ASK:
        await store.queue.submit_ask(CLIENT, PROJECT, MODEL, "вопрос")
        claimed = await store.queue.dispatch.claim(executor, [], [protocol.JOB_KIND_ASK])
    else:
        raise AssertionError(f"unexpected job kind: {kind}")
    assert claimed is not None
    return claimed


@pytest.mark.parametrize(
    ("held", "expected"),
    [
        (None, None),
        ([], []),
        (["job-b", "job-a", "job-b"], ["job-a", "job-b"]),
    ],
)
def test_heartbeat_body_held_jobs(held: list[str] | None, expected: list[str] | None) -> None:
    body = heartbeat_body([], held=held)
    if expected is None:
        assert protocol.FIELD_HELD_JOBS not in body
    else:
        assert body[protocol.FIELD_HELD_JOBS] == expected


@pytest.mark.parametrize(
    ("held", "expected"),
    [
        (None, None),
        ([], []),
        (["job-b", "job-a", "job-b"], ["job-a", "job-b"]),
    ],
)
async def test_send_heartbeat_passes_held_jobs(
    held: list[str] | None, expected: list[str] | None
) -> None:
    hub = FakeHeartbeatHub()
    await send_heartbeat(hub, BusyTracker(), [], held=held)
    assert len(hub.bodies) == 1
    body = hub.bodies[0]
    if expected is None:
        assert protocol.FIELD_HELD_JOBS not in body
    else:
        assert body[protocol.FIELD_HELD_JOBS] == expected


async def test_worker_loops_held_jobs_matches_jobs(tmp_path: Path) -> None:
    hub = FakeHeartbeatHub()
    worker = WorkerLoops(hub, make_worker_settings(tmp_path))
    assert list(worker.held_jobs) == []
    worker._current = "job-loop"
    assert list(worker.held_jobs) == ["job-loop"]
    await worker.beat()
    assert hub.bodies[-1][protocol.FIELD_HELD_JOBS] == ["job-loop"]


def test_test_worker_held_jobs_includes_jobs_and_unsettled_state(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    idle = TestWorker(FakeHeartbeatHub(), FakeTestRunner(), make_worker_settings(empty_dir))
    assert list(idle.held_jobs) == []

    state_dir = tmp_path / "state"
    state_dir.mkdir()
    save_model(
        ExecutorState(current="job-unsettled", project=PROJECT, ref="master"),
        state_dir / STATE_FILE,
    )
    worker = TestWorker(FakeHeartbeatHub(), FakeTestRunner(), make_worker_settings(state_dir))
    assert worker.jobs == []
    assert set(worker.held_jobs) == {"job-unsettled"}
    worker._current = "job-running"
    assert set(worker.held_jobs) == {"job-running", "job-unsettled"}


async def test_agent_worker_held_jobs_includes_jobs_parked_and_outbox(
    tmp_path: Path, store: HubStore
) -> None:
    work_dir = tmp_path / "agent"
    work_dir.mkdir()
    save_model(
        AgentState(
            parked={
                "job-parked-1": ParkedEntry(job={}),
                "job-parked-2": ParkedEntry(job={}, answered=True),
            }
        ),
        work_dir / AGENT_STATE_FILE,
    )
    save_model(
        Outbox(
            items=[
                OutboxItem(job_id="job-outbox-1", kind=protocol.MSG_DONE),
                OutboxItem(job_id="job-outbox-2", kind=protocol.MSG_STEP_DONE),
                OutboxItem(job_id="job-parked-1", kind=protocol.MSG_QUESTION),
            ]
        ),
        work_dir / OUTBOX_FILE,
    )
    worker = AgentWorker(
        FakeHeartbeatHub(),
        lambda *args, **kwargs: None,
        lambda request: None,
        make_agent_settings(work_dir),
        StaticCatalog(),
    )
    worker._current = "job-running"
    assert set(worker.held_jobs) == {
        "job-running",
        "job-parked-1",
        "job-parked-2",
        "job-outbox-1",
        "job-outbox-2",
    }

    resumed_job = await start_job(store)
    resumed_dir = tmp_path / "resumed"
    resumed_dir.mkdir()
    save_model(AgentState(job=asdict(resumed_job)), resumed_dir / AGENT_STATE_FILE)
    resumed_worker = AgentWorker(
        FakeHeartbeatHub(),
        lambda *args, **kwargs: None,
        lambda request: None,
        make_agent_settings(resumed_dir),
        StaticCatalog(),
    )
    assert set(resumed_worker.held_jobs) == {resumed_job.id}


@pytest.mark.parametrize(
    ("worker_held", "expected"),
    [
        (([], []), []),
        ((["job-c", "job-a"], ["job-b", "job-a"]), ["job-a", "job-b", "job-c"]),
    ],
)
async def test_beat_forever_sends_union_of_held_jobs(
    worker_held: tuple[list[str], list[str]], expected: list[str]
) -> None:
    hub = FakeHeartbeatHub()
    workers = tuple(StubWorker([], held) for held in worker_held)
    task = asyncio.create_task(beat_forever(hub, BusyTracker(), workers, 10.0, workers[0]))
    try:
        async with asyncio.timeout(5.0):
            await hub.received.wait()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert hub.bodies[0][protocol.FIELD_HELD_JOBS] == expected


def test_lost_jobs_constant_and_store_attribute(store: HubStore) -> None:
    from sa_home_devlab.hub.lost_jobs import LOST_AFTER_S, LostJobs

    assert LOST_AFTER_S == 180.0
    assert isinstance(store.lost_jobs, LostJobs)


@pytest.mark.parametrize(
    ("steps", "expected_status", "expect_returned"),
    [
        ([(0, False)], protocol.STATUS_RUNNING, False),
        ([(0, False), (179, False)], protocol.STATUS_RUNNING, False),
        ([(0, False), (180, False)], protocol.STATUS_QUEUED, True),
        ([(0, False), (100, True), (200, False)], protocol.STATUS_RUNNING, False),
        ([(0, False), (100, True), (200, False), (380, False)], protocol.STATUS_QUEUED, True),
    ],
)
async def test_lost_jobs_timing_table(
    store: HubStore,
    steps: list[tuple[int, bool]],
    expected_status: str,
    expect_returned: bool,
) -> None:
    job = await start_job(store)
    returned: list[str] = []
    for index, (offset_s, lists_job) in enumerate(steps):
        held = [job.id] if lists_job else []
        returned = await store.lost_jobs.note(
            EXECUTOR, held, now=START_TIME + timedelta(seconds=offset_s)
        )
        if index < len(steps) - 1:
            assert returned == []

    updated = await store.queue.lookup.get_job(job.id)
    assert updated.status == expected_status
    if expect_returned:
        assert returned == [job.id]
        assert updated.executor is None
        message = await store.queue.lookup.last_message(job.id, protocol.MSG_REQUEUE)
        assert message is not None
        assert message.payload[protocol.PAYLOAD_TEXT] == REQUEUE_TEXT
    else:
        assert returned == []


async def test_lost_jobs_ignores_job_of_another_executor(store: HubStore) -> None:
    job = await start_job(store, executor=OTHER_EXECUTOR)
    first = await store.lost_jobs.note(EXECUTOR, [], now=START_TIME)
    second = await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=180))
    assert first == []
    assert second == []
    updated = await store.queue.lookup.get_job(job.id)
    assert updated.status == protocol.STATUS_RUNNING
    assert updated.executor == OTHER_EXECUTOR


async def test_lost_jobs_ignores_waiting_owner_status(store: HubStore) -> None:
    job = await start_job(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_QUESTION, executor=EXECUTOR)
    first = await store.lost_jobs.note(EXECUTOR, [], now=START_TIME)
    second = await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=180))
    assert first == []
    assert second == []
    updated = await store.queue.lookup.get_job(job.id)
    assert updated.status == protocol.STATUS_WAITING_OWNER


async def test_lost_jobs_resets_count_when_status_leaves_running(store: HubStore) -> None:
    job = await start_job(store)
    assert await store.lost_jobs.note(EXECUTOR, [], now=START_TIME) == []
    await store.queue.post_from_executor(job.id, protocol.MSG_QUESTION, executor=EXECUTOR)
    assert await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=100)) == []
    await store.queue.post_from_client(CLIENT, job.id, protocol.MSG_ANSWER, {})
    assert await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=180)) == []
    assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_RUNNING
    assert await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=360)) == [
        job.id
    ]
    assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_QUEUED


@pytest.mark.parametrize(
    "kind",
    [protocol.JOB_KIND_AGENT, protocol.JOB_KIND_TEST, protocol.JOB_KIND_ASK],
)
async def test_lost_jobs_requeues_all_job_kinds(store: HubStore, kind: str) -> None:
    job = await start_job(store, kind=kind)
    assert await store.lost_jobs.note(EXECUTOR, [], now=START_TIME) == []
    returned = await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=180))
    assert returned == [job.id]
    updated = await store.queue.lookup.get_job(job.id)
    assert updated.status == protocol.STATUS_QUEUED
    assert updated.executor is None
    message = await store.queue.lookup.last_message(job.id, protocol.MSG_REQUEUE)
    assert message is not None
    assert message.payload[protocol.PAYLOAD_TEXT] == REQUEUE_TEXT


async def test_lost_jobs_respects_requeue_limit(store: HubStore) -> None:
    job = await start_job(store)
    for attempt in range(protocol.AGENT_MAX_REQUEUES):
        moment = START_TIME + timedelta(seconds=attempt * 600)
        assert await store.lost_jobs.note(EXECUTOR, [], now=moment) == []
        assert await store.lost_jobs.note(
            EXECUTOR, [], now=moment + timedelta(seconds=180)
        ) == [job.id]
        assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_QUEUED
        reclaimed = await store.queue.dispatch.claim(
            EXECUTOR, [MODEL], [protocol.JOB_KIND_AGENT]
        )
        assert reclaimed is not None and reclaimed.id == job.id

    final_start = START_TIME + timedelta(seconds=protocol.AGENT_MAX_REQUEUES * 600)
    assert await store.lost_jobs.note(EXECUTOR, [], now=final_start) == []
    await store.lost_jobs.note(EXECUTOR, [], now=final_start + timedelta(seconds=180))
    assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_FAILED
    assert await store.queue.lookup.last_message(job.id, protocol.MSG_FAILED) is not None


async def test_lost_jobs_count_starts_anew_after_hub_restart(tmp_path: Path) -> None:
    first_store = HubStore(tmp_path)
    await first_store.open()
    await first_store.queue.projects.add(PROJECT)
    job = await start_job(first_store)
    assert await first_store.lost_jobs.note(EXECUTOR, [], now=START_TIME) == []
    await first_store.close()

    restarted = HubStore(tmp_path)
    await restarted.open()
    try:
        assert (
            await restarted.lost_jobs.note(
                EXECUTOR, [], now=START_TIME + timedelta(seconds=180)
            )
            == []
        )
        assert (await restarted.queue.lookup.get_job(job.id)).status == protocol.STATUS_RUNNING
        assert await restarted.lost_jobs.note(
            EXECUTOR, [], now=START_TIME + timedelta(seconds=360)
        ) == [job.id]
        assert (await restarted.queue.lookup.get_job(job.id)).status == protocol.STATUS_QUEUED
    finally:
        await restarted.close()


async def test_lost_jobs_continues_when_hub_refuses_one_job(
    store: HubStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await start_job(store)
    second = await start_job(store)
    assert await store.lost_jobs.note(EXECUTOR, [], now=START_TIME) == []

    real_post = store.queue.post_from_executor

    async def refusing_post(
        job_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        executor: str | None = None,
    ):
        if job_id == first.id:
            raise HubError("refused")
        return await real_post(job_id, kind, payload, executor=executor)

    monkeypatch.setattr(store.queue, "post_from_executor", refusing_post)
    returned = await store.lost_jobs.note(EXECUTOR, [], now=START_TIME + timedelta(seconds=180))
    assert returned == [second.id]
    assert (await store.queue.lookup.get_job(first.id)).status == protocol.STATUS_RUNNING
    assert (await store.queue.lookup.get_job(second.id)).status == protocol.STATUS_QUEUED


async def test_hub_heartbeat_returns_lost_job_when_held_jobs_present(store: HubStore) -> None:
    from sa_home_devlab.hub.lost_jobs import LOST_AFTER_S

    token = await store.issue_token(EXECUTOR, protocol.ROLE_EXECUTOR)
    job = await start_job(store)
    await store.lost_jobs.note(EXECUTOR, [], now=utc_now() - timedelta(seconds=LOST_AFTER_S + 1))

    async with TestClient(TestServer(build_hub_app(store, FakeNodes(EXECUTOR)))) as client:
        response = await client.post(
            protocol.HTTP_HEARTBEAT_PATH,
            json={protocol.FIELD_BUSY: False, protocol.FIELD_HELD_JOBS: []},
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status == 200
        assert (await response.json())[protocol.FIELD_OK] is True

    assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_QUEUED


@pytest.mark.parametrize(
    "held_value",
    [OMIT, None, "job-1", 123, {"job": 1}, [123], ["job-1", 2]],
)
async def test_hub_heartbeat_ignores_missing_or_invalid_held_jobs(
    store: HubStore, held_value: Any
) -> None:
    from sa_home_devlab.hub.lost_jobs import LOST_AFTER_S

    token = await store.issue_token(EXECUTOR, protocol.ROLE_EXECUTOR)
    job = await start_job(store)
    await store.lost_jobs.note(EXECUTOR, [], now=utc_now() - timedelta(seconds=LOST_AFTER_S + 1))

    body: dict[str, Any] = {protocol.FIELD_BUSY: False}
    if held_value is not OMIT:
        body[protocol.FIELD_HELD_JOBS] = held_value

    async with TestClient(TestServer(build_hub_app(store, FakeNodes(EXECUTOR)))) as client:
        response = await client.post(
            protocol.HTTP_HEARTBEAT_PATH,
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status == 200
        assert (await response.json())[protocol.FIELD_OK] is True

    assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_RUNNING


async def test_hub_heartbeat_for_gateway_does_not_requeue_executor_jobs(store: HubStore) -> None:
    from sa_home_devlab.hub.lost_jobs import LOST_AFTER_S

    token = await store.issue_token(EXECUTOR, protocol.ROLE_GATEWAY)
    job = await start_job(store)
    await store.lost_jobs.note(EXECUTOR, [], now=utc_now() - timedelta(seconds=LOST_AFTER_S + 1))

    async with TestClient(TestServer(build_hub_app(store, FakeNodes(EXECUTOR)))) as client:
        response = await client.post(
            protocol.HTTP_HEARTBEAT_PATH,
            json={
                protocol.FIELD_MODELS: [{protocol.MODEL_NAME: MODEL}],
                protocol.FIELD_HELD_JOBS: [],
            },
            headers={"Authorization": f"Bearer {token}"},
        )
        assert response.status == 200
        assert (await response.json())[protocol.FIELD_OK] is True

    assert (await store.queue.lookup.get_job(job.id)).status == protocol.STATUS_RUNNING
