from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from typing import Any

from sa_home_devlab import protocol

ACTIVE_FIELDS = ("active_seconds", "active_since")


def _utc_now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class Job:
    id: str
    kind: str
    project: str
    client: str
    model: str
    task: str
    base_branch: str
    priority: int
    status: str
    executor: str | None
    created: str
    started: str | None
    finished: str | None
    tokens: int
    cost_usd: float
    params: dict[str, Any]
    active_seconds: float = 0.0
    active_since: str | None = None

    def active_s(self, now: datetime | None = None) -> int:
        if self.status == protocol.STATUS_RUNNING:
            return int(closed_active_seconds(self, now or _utc_now()))
        return int(self.active_seconds)


@dataclass(frozen=True)
class Message:
    seq: int
    job_id: str
    direction: str
    kind: str
    payload: dict[str, Any]
    created: str
    read: bool


def wire_job(job: Job) -> dict[str, Any]:
    data = asdict(job)
    for name in ACTIVE_FIELDS:
        del data[name]
    return data


def closed_active_seconds(job: Job, now: datetime) -> float:
    if not job.active_since:
        return job.active_seconds
    elapsed = (now - datetime.fromisoformat(job.active_since)).total_seconds()
    return job.active_seconds + max(0.0, elapsed)
