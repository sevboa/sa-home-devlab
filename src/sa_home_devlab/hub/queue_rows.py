from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

import aiosqlite
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.wire import Job, Message

DEFAULT_PAGE = 100

JOB_COLUMNS = (
    "id, kind, project, client, model, task, base_branch, priority, status, executor, "
    "created, started, finished, tokens, cost_usd, params, active_seconds, active_since"
)


def job_from_row(row: aiosqlite.Row) -> Job:
    data = {key: row[key] for key in row.keys()}  # noqa: SIM118
    data["params"] = json.loads(data["params"])
    return Job(**data)


def message_from_row(row: aiosqlite.Row) -> Message:
    return Message(
        seq=row["seq"],
        job_id=row["job_id"],
        direction=row["direction"],
        kind=row["kind"],
        payload=json.loads(row["payload"]),
        created=row["created"],
        read=row["read_at"] is not None,
    )


def question_marks(values: Collection[Any]) -> str:
    return ",".join("?" * len(values))


async def post_message(
    conn: aiosqlite.Connection, job_id: str, direction: str, kind: str, payload: dict[str, Any]
) -> Message:
    now = utc_now().isoformat()
    cur = await conn.execute(
        "INSERT INTO messages (job_id, direction, kind, payload, created)"
        " VALUES (?, ?, ?, ?, ?)",
        (job_id, direction, kind, json.dumps(payload, ensure_ascii=False), now),
    )
    return Message(cur.lastrowid or 0, job_id, direction, kind, payload, now, False)


async def load_job(conn: aiosqlite.Connection, job_id: str) -> Job:
    cur = await conn.execute(f"SELECT {JOB_COLUMNS} FROM jobs WHERE id = ?", (job_id,))
    row = await cur.fetchone()
    if row is None:
        raise HubError("job_missing", job_id=job_id)
    return job_from_row(row)


async def notify_dependents(
    conn: aiosqlite.Connection, job: Job, status: str
) -> None:
    cur = await conn.execute(
        "SELECT j.id FROM jobs j, json_each(j.params, '$.depends_on') d "
        "WHERE j.status = ? AND j.client = ? AND d.value = ?",
        (protocol.STATUS_QUEUED, job.client, job.id),
    )
    dependent_ids = [row["id"] for row in await cur.fetchall()]
    for dep_id in dependent_ids:
        await post_message(
            conn,
            dep_id,
            protocol.DIRECTION_TO_CLIENT,
            protocol.MSG_DEPENDENCY_FAILED,
            {
                protocol.PAYLOAD_DEPENDENCY: job.id,
                protocol.PAYLOAD_DEPENDENCY_STATUS: status,
            },
        )
