from __future__ import annotations

import json
from datetime import datetime
from enum import Enum
from typing import Any

import aiosqlite
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.wire import Job, closed_active_seconds


class _Unset(Enum):
    TOKEN = 0


_UNSET = _Unset.TOKEN


class TransitionRefused(HubError):
    def __init__(self, status: str, **values: object) -> None:
        super().__init__("job_transition_refused", **values)
        self.status = status


def check_transition(job: Job, target: str, *, allow_requeue: bool = False) -> None:
    if target in protocol.TRANSITIONS[job.status]:
        return
    if allow_requeue and job.status == protocol.STATUS_RUNNING and target == protocol.STATUS_QUEUED:
        return
    raise TransitionRefused(job.status, job_id=job.id, source=job.status, target=target)


def active_after(job: Job, target: str, now: datetime) -> tuple[float, str | None]:
    if target == protocol.STATUS_RUNNING:
        if job.status == protocol.STATUS_RUNNING and job.active_since:
            return job.active_seconds, job.active_since
        return job.active_seconds, now.isoformat()
    if job.status == protocol.STATUS_RUNNING:
        return closed_active_seconds(job, now), None
    return job.active_seconds, None


async def transition_job(
    conn: aiosqlite.Connection,
    job: Job,
    target: str,
    *,
    now: datetime | None = None,
    executor: str | None | _Unset = _UNSET,
    set_started: bool = False,
    params: dict[str, Any] | None = None,
    allow_requeue: bool = False,
) -> None:
    check_transition(job, target, allow_requeue=allow_requeue)
    moment = now or utc_now()
    finished = moment.isoformat() if target in protocol.TERMINAL_STATUSES else None
    active_seconds, active_since = active_after(job, target, moment)
    extra_clauses: list[str] = []
    values: list[Any] = [target, finished, active_seconds, active_since]
    if executor is not _UNSET:
        extra_clauses.append(", executor = ?")
        values.append(executor)
    if set_started:
        extra_clauses.append(", started = COALESCE(started, ?)")
        values.append(moment.isoformat())
    if params is not None:
        extra_clauses.append(", params = ?")
        values.append(json.dumps(params, ensure_ascii=False))
    values.append(job.id)
    await conn.execute(
        "UPDATE jobs SET status = ?, finished = ?, active_seconds = ?, active_since = ?"
        f"{''.join(extra_clauses)} WHERE id = ?",
        tuple(values),
    )
