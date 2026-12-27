from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest

from sa_home_devlab import protocol as S
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.transitions import (
    TransitionRefused,
    active_after,
    check_transition,
    transition_job,
)
from sa_home_devlab.wire import Job

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)


def _job(
    status: str = S.STATUS_QUEUED,
    *,
    job_id: str = "job001",
    active_seconds: float = 0.0,
    active_since: str | None = None,
) -> Job:
    return Job(
        id=job_id,
        kind=S.JOB_KIND_AGENT,
        project="demo",
        client="c1",
        model="m1",
        task="task",
        base_branch="main",
        priority=0,
        status=status,
        executor="ex1" if status == S.STATUS_RUNNING else None,
        created=T0.isoformat(),
        started=T0.isoformat() if status == S.STATUS_RUNNING else None,
        finished=T0.isoformat() if status in S.TERMINAL_STATUSES else None,
        tokens=0,
        cost_usd=0.0,
        params={},
        active_seconds=active_seconds,
        active_since=active_since,
    )


async def _seed_job(
    store: HubStore,
    *,
    status: str = S.STATUS_QUEUED,
    executor: str | None = None,
    started: str | None = None,
    finished: str | None = None,
    active_seconds: float = 0.0,
    active_since: str | None = None,
) -> Job:
    await store.queue.projects.add_project("demo")
    await store._db.conn.execute(
        "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, priority,"
        " status, executor, created, started, finished, tokens, cost_usd, params,"
        " active_seconds, active_since)"
        " VALUES ('job001', 'agent', 'demo', 'c1', 'm1', 'task', 'main', 0,"
        " ?, ?, ?, ?, ?, 0, 0.0, '{}', ?, ?)",
        (status, executor, T0.isoformat(), started, finished, active_seconds, active_since),
    )
    await store._db.conn.commit()
    return await store.queue.lookup.get_job("job001")


@pytest.mark.parametrize("source", S.STATUSES)
@pytest.mark.parametrize("target", S.STATUSES)
async def test_transition_matrix_matches_protocol(tmp_path, source, target):
    job = _job(source)
    allowed = target in S.TRANSITIONS[source]
    store = HubStore(tmp_path)
    await store.open()
    try:
        seeded = await _seed_job(
            store,
            status=source,
            executor="ex1" if source == S.STATUS_RUNNING else None,
            started=T0.isoformat() if source == S.STATUS_RUNNING else None,
            finished=T0.isoformat() if source in S.TERMINAL_STATUSES else None,
            active_since=T0.isoformat() if source == S.STATUS_RUNNING else None,
        )
        if allowed:
            check_transition(job, target)
            await transition_job(store._db.conn, seeded, target, now=T0 + timedelta(seconds=10))
            await store._db.conn.commit()
            assert (await store.queue.lookup.get_job("job001")).status == target
        else:
            with pytest.raises(TransitionRefused) as info:
                check_transition(job, target)
            assert info.value.status == source
            with pytest.raises(TransitionRefused) as info2:
                await transition_job(store._db.conn, seeded, target, now=T0 + timedelta(seconds=10))
            assert info2.value.status == source
            assert (await store.queue.lookup.get_job("job001")).status == source
    finally:
        await store.close()


async def test_running_to_queued_requires_allow_requeue(tmp_path):
    store = HubStore(tmp_path)
    await store.open()
    try:
        seeded = await _seed_job(
            store,
            status=S.STATUS_RUNNING,
            executor="ex1",
            started=T0.isoformat(),
            active_seconds=15.0,
            active_since=T0.isoformat(),
        )
        with pytest.raises(TransitionRefused) as info:
            await transition_job(store._db.conn, seeded, S.STATUS_QUEUED, now=T0 + timedelta(seconds=25))
        assert info.value.status == S.STATUS_RUNNING

        new_params = {S.PARAM_ATTEMPTS: 1}
        await transition_job(
            store._db.conn,
            seeded,
            S.STATUS_QUEUED,
            now=T0 + timedelta(seconds=25),
            executor=None,
            params=new_params,
            allow_requeue=True,
        )
        await store._db.conn.commit()
        updated = await store.queue.lookup.get_job("job001")
        assert updated.status == S.STATUS_QUEUED
        assert updated.executor is None
        assert updated.finished is None
        assert updated.params == new_params
        assert updated.active_seconds == 40.0
        assert updated.active_since is None
        row = await store._db.fetch_one("SELECT params FROM jobs WHERE id = 'job001'")
        assert row is not None and json.loads(row["params"]) == new_params
    finally:
        await store.close()


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (S.STATUS_QUEUED, S.STATUS_QUEUED),
        (S.STATUS_DONE, S.STATUS_RUNNING),
        (S.STATUS_STOPPED, S.STATUS_RUNNING),
        (S.STATUS_DONE, S.STATUS_FAILED),
        (S.STATUS_STOPPED, S.STATUS_DONE),
    ],
)
def test_allow_requeue_does_not_open_other_forbidden_transitions(source, target):
    with pytest.raises(TransitionRefused) as info:
        check_transition(_job(source), target, allow_requeue=True)
    assert info.value.status == source


async def test_set_started_preserves_first_timestamp(tmp_path):
    store = HubStore(tmp_path)
    await store.open()
    try:
        t1 = T0 + timedelta(seconds=10)
        t2 = T0 + timedelta(seconds=50)
        t3 = T0 + timedelta(seconds=90)
        t4 = T0 + timedelta(seconds=120)
        job = await _seed_job(store, status=S.STATUS_QUEUED)
        await transition_job(
            store._db.conn, job, S.STATUS_RUNNING, now=t1, executor="ex1", set_started=True
        )
        job = await store.queue.lookup.get_job("job001")
        assert job.started == t1.isoformat()
        await transition_job(store._db.conn, job, S.STATUS_DONE, now=t2)
        job = await store.queue.lookup.get_job("job001")
        await transition_job(store._db.conn, job, S.STATUS_QUEUED, now=t3)
        job = await store.queue.lookup.get_job("job001")
        await transition_job(
            store._db.conn, job, S.STATUS_RUNNING, now=t4, executor="ex2", set_started=True
        )
        await store._db.conn.commit()
        final = await store.queue.lookup.get_job("job001")
        assert final.started == t1.isoformat()
        assert final.executor == "ex2"
    finally:
        await store.close()


def test_active_after_tracks_running_segments():
    t1 = T0 + timedelta(seconds=30)
    t2 = T0 + timedelta(seconds=100)
    queued = _job(S.STATUS_QUEUED, active_seconds=12.0, active_since=None)
    assert active_after(queued, S.STATUS_RUNNING, T0) == (12.0, T0.isoformat())
    running = _job(S.STATUS_RUNNING, active_seconds=12.0, active_since=T0.isoformat())
    assert active_after(running, S.STATUS_RUNNING, t1) == (12.0, T0.isoformat())
    assert active_after(running, S.STATUS_WAITING_OWNER, t1) == (42.0, None)
    waiting = _job(S.STATUS_WAITING_OWNER, active_seconds=42.0, active_since=None)
    assert active_after(waiting, S.STATUS_STOPPED, t2) == (42.0, None)
    assert active_after(waiting, S.STATUS_RUNNING, t2) == (42.0, t2.isoformat())


@pytest.mark.parametrize(
    ("source", "target"),
    [
        (S.STATUS_QUEUED, S.STATUS_RUNNING),
        (S.STATUS_RUNNING, S.STATUS_WAITING_OWNER),
        (S.STATUS_WAITING_OWNER, S.STATUS_QUEUED),
        (S.STATUS_RUNNING, S.STATUS_DONE),
        (S.STATUS_RUNNING, S.STATUS_FAILED),
        (S.STATUS_QUEUED, S.STATUS_STOPPED),
    ],
)
async def test_finished_set_only_for_terminal_targets(tmp_path, source, target):
    store = HubStore(tmp_path)
    await store.open()
    try:
        moment = T0 + timedelta(seconds=42)
        seeded = await _seed_job(store, status=source)
        await transition_job(store._db.conn, seeded, target, now=moment)
        await store._db.conn.commit()
        updated = await store.queue.lookup.get_job("job001")
        expected = moment.isoformat() if target in S.TERMINAL_STATUSES else None
        assert updated.finished == expected
    finally:
        await store.close()
