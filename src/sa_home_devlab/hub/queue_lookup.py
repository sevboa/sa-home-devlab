from __future__ import annotations

import json
from collections.abc import Collection
from typing import Any

from sa_home_node.db import Database

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_dispatch import QUEUE_ORDER_ARGS, QUEUE_ORDER_SQL
from sa_home_devlab.hub.queue_rows import (
    JOB_COLUMNS,
    job_from_row,
    load_job,
    message_from_row,
    question_marks,
)
from sa_home_devlab.wire import Job, Message


class QueueLookup:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def last_message(self, job_id: str, kind: str) -> Message | None:
        cur = await self._db.conn.execute(
            "SELECT * FROM messages WHERE job_id = ? AND direction = ? AND kind = ?"
            " ORDER BY seq DESC LIMIT 1",
            (job_id, protocol.DIRECTION_TO_CLIENT, kind),
        )
        row = await cur.fetchone()
        return message_from_row(row) if row else None

    async def step_stats(self, job_ids: Collection[str]) -> dict[str, tuple[int, str]]:
        if not job_ids:
            return {}
        placeholders = question_marks(job_ids)
        cur = await self._db.conn.execute(
            f"SELECT job_id, COUNT(*) as cnt, MAX(seq) as max_seq "
            f"FROM messages WHERE job_id IN ({placeholders}) AND direction = ? AND kind = ? "
            f"GROUP BY job_id",
            (*job_ids, protocol.DIRECTION_TO_CLIENT, protocol.MSG_STEP_DONE),
        )
        rows = list(await cur.fetchall())
        if not rows:
            return {}
        job_ids_with_steps = [row["job_id"] for row in rows]
        placeholders2 = question_marks(job_ids_with_steps)
        cur = await self._db.conn.execute(
            f"SELECT job_id, payload FROM messages "
            f"WHERE job_id IN ({placeholders2}) AND direction = ? AND kind = ? "
            f"AND seq IN (SELECT MAX(seq) FROM messages WHERE job_id IN ({placeholders2}) "
            f"AND direction = ? AND kind = ? GROUP BY job_id)",
            (
                *job_ids_with_steps,
                protocol.DIRECTION_TO_CLIENT,
                protocol.MSG_STEP_DONE,
                *job_ids_with_steps,
                protocol.DIRECTION_TO_CLIENT,
                protocol.MSG_STEP_DONE,
            ),
        )
        last_steps = {
            row["job_id"]: json.loads(row["payload"]).get(protocol.PAYLOAD_TEXT, "")
            for row in await cur.fetchall()
        }
        return {row["job_id"]: (row["cnt"], last_steps.get(row["job_id"], "")) for row in rows}

    async def job_statuses(self, job_ids: Collection[str]) -> dict[str, str]:
        if not job_ids:
            return {}
        placeholders = question_marks(job_ids)
        cur = await self._db.conn.execute(
            f"SELECT id, status FROM jobs WHERE id IN ({placeholders})", tuple(job_ids)
        )
        return {row["id"]: row["status"] for row in await cur.fetchall()}

    async def slot_waiting(self, job_ids: Collection[str]) -> set[str]:
        if not job_ids:
            return set()
        placeholders = question_marks(job_ids)
        cur = await self._db.conn.execute(
            f"SELECT m1.job_id "
            f"FROM messages m1 "
            f"JOIN jobs j ON j.id = m1.job_id "
            f"WHERE m1.job_id IN ({placeholders}) "
            f"AND m1.direction = ? AND m1.kind = ? "
            f"AND m1.seq > COALESCE(("
            f" SELECT MAX(m2.seq) FROM messages m2 "
            f" WHERE m2.job_id = m1.job_id "
            f" AND m2.direction = ? AND m2.kind = ?"
            f"), 0) "
            f"AND j.status = ? AND j.kind = ?",
            (
                *job_ids,
                protocol.DIRECTION_TO_EXECUTOR,
                protocol.MSG_ANSWER,
                protocol.DIRECTION_TO_CLIENT,
                protocol.MSG_STARTED,
                protocol.STATUS_RUNNING,
                protocol.JOB_KIND_AGENT,
            ),
        )
        rows = await cur.fetchall()
        return {row["job_id"] for row in rows}

    async def get_job(self, job_id: str, client: str | None = None) -> Job:
        job = await load_job(self._db.conn, job_id)
        if client is not None and job.client != client:
            raise HubError("job_missing", job_id=job_id)
        return job

    async def list_jobs(
        self, client: str | None = None, statuses: Collection[str] | None = None
    ) -> list[Job]:
        where: list[str] = []
        args: list[Any] = []
        if client is not None:
            where.append("client = ?")
            args.append(client)
        if statuses is not None:
            where.append(f"status IN ({question_marks(statuses)})")
            args.extend(statuses)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        cur = await self._db.conn.execute(
            f"SELECT {JOB_COLUMNS} FROM jobs{clause} ORDER BY seq", args
        )
        return [job_from_row(row) for row in await cur.fetchall()]

    async def page_jobs(
        self,
        client: str | None,
        statuses: Collection[str] | None,
        offset: int,
        limit: int,
    ) -> tuple[list[Job], int]:
        where: list[str] = []
        args: list[Any] = []
        if client is not None:
            where.append("client = ?")
            args.append(client)
        if statuses is not None:
            where.append(f"status IN ({question_marks(statuses)})")
            args.extend(statuses)
        clause = f" WHERE {' AND '.join(where)}" if where else ""
        cur = await self._db.conn.execute(
            f"SELECT {JOB_COLUMNS} FROM jobs{clause} ORDER BY seq DESC LIMIT ? OFFSET ?",
            (*args, limit, offset),
        )
        jobs = [job_from_row(row) for row in await cur.fetchall()]
        cur = await self._db.conn.execute(f"SELECT count(*) AS n FROM jobs{clause}", args)
        row = await cur.fetchone()
        return jobs, row["n"] if row else 0

    async def active_jobs(self, offset: int, limit: int) -> tuple[list[Job], int]:
        where = f"WHERE status IN ({question_marks(protocol.ACTIVE_STATUSES)}, ?)"
        order = (
            f" ORDER BY CASE status WHEN ? THEN 0 WHEN ? THEN 0 ELSE 1 END,"
            f" CASE WHEN status IN ({question_marks(protocol.ACTIVE_STATUSES)}) THEN started END,"
            f" {QUEUE_ORDER_SQL}"
        )
        cur = await self._db.conn.execute(
            f"SELECT {JOB_COLUMNS} FROM jobs {where}{order} LIMIT ? OFFSET ?",
            (
                *protocol.ACTIVE_STATUSES,
                protocol.STATUS_QUEUED,
                *protocol.ACTIVE_STATUSES,
                *protocol.ACTIVE_STATUSES,
                *QUEUE_ORDER_ARGS,
                limit,
                offset,
            ),
        )
        jobs = [job_from_row(row) for row in await cur.fetchall()]
        cur = await self._db.conn.execute(
            f"SELECT COUNT(*) FROM jobs {where}",
            (*protocol.ACTIVE_STATUSES, protocol.STATUS_QUEUED),
        )
        row = await cur.fetchone()
        assert row is not None
        return jobs, row[0]
