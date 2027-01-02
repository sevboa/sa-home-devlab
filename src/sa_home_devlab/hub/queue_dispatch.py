from __future__ import annotations

import json
from collections.abc import Collection
from datetime import datetime, time
from typing import Any

import aiosqlite
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_rows import (
    JOB_COLUMNS,
    job_from_row,
    load_job,
    notify_dependents,
    question_marks,
)
from sa_home_devlab.hub.queue_transactions import QueueTransactions
from sa_home_devlab.hub.transitions import check_transition, transition_job
from sa_home_devlab.wire import Job

READY_SQL = (
    "NOT EXISTS (SELECT 1 FROM json_each(jobs.params, '$.depends_on') d "
    "JOIN jobs dep ON dep.id = d.value WHERE dep.status != ?)"
)

QUEUE_ORDER_SQL = (
    "(kind = ?) DESC, "
    "CASE json_extract(params, '$.purpose') "
    "WHEN ? THEN 0 WHEN ? THEN 2 ELSE 1 END ASC, "
    "priority DESC, seq"
)
QUEUE_ORDER_ARGS = (protocol.JOB_KIND_TEST, protocol.PURPOSE_FIX, protocol.PURPOSE_BENCH)


def in_windows(windows: Collection[str], moment: time) -> bool:
    if not windows:
        return True
    for window in windows:
        try:
            start, end = (time.fromisoformat(part) for part in window.split("-", maxsplit=1))
        except ValueError as exc:
            raise ValueError(f"окно стенда {window!r}: ожидается HH:MM-HH:MM") from exc
        if start <= end:
            if start <= moment < end:
                return True
        elif moment >= start or moment < end:
            return True
    return False


class QueueDispatch:
    def __init__(self, transactions: QueueTransactions, bench_windows: Collection[str]) -> None:
        self._transactions = transactions
        self._bench_windows = list(bench_windows)
        in_windows(self._bench_windows, time(0, 0))

    async def claim(
        self,
        executor: str,
        models: Collection[str],
        kinds: Collection[str] = (protocol.JOB_KIND_AGENT,),
        busy_bases: Collection[str] = (),
        live_models: Collection[str] | None = None,
        now: datetime | None = None,
    ) -> Job | None:
        unknown = [k for k in kinds if k not in protocol.JOB_KINDS]
        if unknown:
            raise HubError(
                "job_kinds_unknown", unknown=unknown, known=", ".join(protocol.JOB_KINDS)
            )
        fits: list[str] = []
        args: list[Any] = [protocol.STATUS_QUEUED]
        if protocol.JOB_KIND_TEST in kinds:
            fits.append("kind = ?")
            args.append(protocol.JOB_KIND_TEST)
        if protocol.JOB_KIND_ASK in kinds:
            fits.append("kind = ?")
            args.append(protocol.JOB_KIND_ASK)
        if protocol.JOB_KIND_AGENT in kinds and models:
            free_base = (
                f" AND base_branch NOT IN ({question_marks(busy_bases)})" if busy_bases else ""
            )
            fits.append(f"(kind = ? AND model IN ({question_marks(models)}){free_base})")
            args.extend([protocol.JOB_KIND_AGENT, *models, *busy_bases])
            busy = "EXISTS (SELECT 1 FROM jobs r WHERE r.status = ? AND r.model = jobs.model)"
            live = ""
            if live_models is not None:
                live = (
                    f" OR model NOT IN ({question_marks(live_models)})"
                    if live_models
                    else " OR 1 = 1"
                )
            fits.append(
                f"(kind = ? AND json_extract(params, '$.fallback') IN ({question_marks(models)})"
                f" AND ({busy}{live}){free_base})"
            )
            args.extend([protocol.JOB_KIND_AGENT, *models, protocol.STATUS_RUNNING])
            if live_models:
                args.extend(live_models)
            args.extend(busy_bases)
        if not fits:
            return None
        args.append(protocol.STATUS_DONE)
        bench, bench_args = self._bench_filter(now)
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                f"SELECT {JOB_COLUMNS} FROM jobs WHERE status = ? AND "
                f"({' OR '.join(fits)}) AND {READY_SQL}{bench}"
                f" ORDER BY {QUEUE_ORDER_SQL} LIMIT 1",
                (
                    *args,
                    *bench_args,
                    *QUEUE_ORDER_ARGS,
                ),
            )
            row = await cur.fetchone()
            if row is None:
                return None
            job = job_from_row(row)
            now_dt = utc_now()
            check_transition(job, protocol.STATUS_RUNNING)
            if protocol.PARAM_FALLBACK in job.params and job.model not in models:
                params = {**job.params, protocol.PARAM_ORIGINAL_MODEL: job.model}
                await conn.execute(
                    "UPDATE jobs SET model = ?, params = ? WHERE id = ?",
                    (
                        job.params[protocol.PARAM_FALLBACK],
                        json.dumps(params, ensure_ascii=False),
                        job.id,
                    ),
                )
            await transition_job(
                conn,
                job,
                protocol.STATUS_RUNNING,
                now=now_dt,
                executor=executor,
                set_started=True,
            )
            return await load_job(conn, job.id)

    async def queued_count(self) -> int:
        cur = await self._transactions.db.conn.execute(
            "SELECT count(*) AS n FROM jobs WHERE status = ?", (protocol.STATUS_QUEUED,)
        )
        row = await cur.fetchone()
        return row["n"] if row else 0

    async def local_demand(self, models: set[str]) -> bool:
        if not models:
            return False
        cur = await self._transactions.db.conn.execute(
            "SELECT 1 FROM jobs WHERE status IN (?, ?) AND model IN ("
            f"{question_marks(models)}) LIMIT 1",
            (protocol.STATUS_QUEUED, protocol.STATUS_RUNNING, *models),
        )
        return await cur.fetchone() is not None

    def _bench_filter(self, now: datetime | None) -> tuple[str, list[Any]]:
        if in_windows(self._bench_windows, (now or datetime.now()).time()):
            return "", []
        return (
            " AND COALESCE(json_extract(params, '$.purpose'), '') != ?",
            [protocol.PURPOSE_BENCH],
        )

    async def running_work(self) -> bool:
        cur = await self._transactions.db.conn.execute(
            "SELECT 1 FROM jobs WHERE status = ? LIMIT 1",
            (protocol.STATUS_RUNNING,),
        )
        return await cur.fetchone() is not None

    async def pending_work(self, now: datetime | None = None) -> bool:
        bench, bench_args = self._bench_filter(now)
        cur = await self._transactions.db.conn.execute(
            f"SELECT 1 FROM jobs WHERE status = ? AND "
            f"kind IN ({question_marks(protocol.JOB_KINDS)}) AND {READY_SQL}{bench}"
            " UNION ALL"
            " SELECT 1 FROM messages m JOIN jobs j ON j.id = m.job_id"
            " WHERE m.direction = ? AND m.read_at IS NULL AND m.kind != ?"
            f" AND j.executor IS NOT NULL AND j.status NOT IN ({question_marks(protocol.TERMINAL_STATUSES)})"
            " LIMIT 1",
            (
                protocol.STATUS_QUEUED,
                *protocol.JOB_KINDS,
                protocol.STATUS_DONE,
                *bench_args,
                protocol.DIRECTION_TO_EXECUTOR,
                protocol.MSG_RELEASE,
                *protocol.TERMINAL_STATUSES,
            ),
        )
        return await cur.fetchone() is not None


async def requeue(
    conn: aiosqlite.Connection, job: Job, payload: dict[str, Any]
) -> tuple[str, dict[str, Any]]:
    attempts = int(job.params.get(protocol.PARAM_ATTEMPTS, 0))
    limit = (
        protocol.TEST_MAX_REQUEUES
        if job.kind == protocol.JOB_KIND_TEST
        else protocol.AGENT_MAX_REQUEUES
    )
    if attempts >= limit:
        await transition_job(conn, job, protocol.STATUS_FAILED, now=utc_now())
        await notify_dependents(conn, job, protocol.STATUS_FAILED)
        if job.kind == protocol.JOB_KIND_TEST:
            text = f"исполнитель перезапускался во время прогона {attempts + 1} раз"
        else:
            text = f"модель недоступна, задание возвращалось в очередь {attempts + 1} раз"
        return protocol.MSG_FAILED, {protocol.PAYLOAD_TEXT: text}
    params = {**job.params, protocol.PARAM_ATTEMPTS: attempts + 1}
    await transition_job(
        conn,
        job,
        protocol.STATUS_QUEUED,
        now=utc_now(),
        executor=None,
        params=params,
        allow_requeue=True,
    )
    return protocol.MSG_REQUEUE, payload
