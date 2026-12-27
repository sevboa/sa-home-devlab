from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_events import QueueEvents
from sa_home_devlab.hub.queue_rows import (
    DEFAULT_PAGE,
    load_job,
    message_from_row,
    post_message,
    question_marks,
)
from sa_home_devlab.hub.queue_transactions import QueueTransactions
from sa_home_devlab.wire import Job, Message


class QueueInbox:
    def __init__(self, transactions: QueueTransactions, events: QueueEvents) -> None:
        self._transactions = transactions
        self._events = events

    async def for_client(self, client: str, since: int = 0, limit: int = DEFAULT_PAGE) -> list[Message]:
        cur = await self._transactions.db.conn.execute(
            "SELECT m.* FROM messages m JOIN jobs j ON j.id = m.job_id"
            " WHERE j.client = ? AND m.direction = ? AND m.seq > ? ORDER BY m.seq LIMIT ?",
            (client, protocol.DIRECTION_TO_CLIENT, since, limit),
        )
        return [message_from_row(row) for row in await cur.fetchall()]

    async def client_messages(
        self,
        client: str | None,
        kinds: Collection[str],
        *,
        job_id: str | None = None,
        unread_only: bool = True,
        since: int = 0,
        created_after: str | None = None,
        created_before: str | None = None,
        limit: int = DEFAULT_PAGE,
    ) -> list[Message]:
        where = ["m.direction = ?", f"m.kind IN ({question_marks(kinds)})", "m.seq > ?"]
        args: list[Any] = [protocol.DIRECTION_TO_CLIENT, *kinds, since]
        if client is not None:
            where.append("j.client = ?")
            args.append(client)
        if job_id is not None:
            where.append("m.job_id = ?")
            args.append(job_id)
        if unread_only:
            where.append("m.read_at IS NULL")
        if created_after is not None:
            where.append("m.created >= ?")
            args.append(created_after)
        if created_before is not None:
            where.append("m.created < ?")
            args.append(created_before)
        cur = await self._transactions.db.conn.execute(
            "SELECT m.* FROM messages m JOIN jobs j ON j.id = m.job_id"
            f" WHERE {' AND '.join(where)} ORDER BY m.seq LIMIT ?",
            (*args, limit),
        )
        return [message_from_row(row) for row in await cur.fetchall()]

    async def mark_read(self, seqs: Collection[int]) -> int:
        if not seqs:
            return 0
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                "UPDATE messages SET read_at = ? WHERE read_at IS NULL"
                f" AND seq IN ({question_marks(seqs)})",
                (utc_now().isoformat(), *seqs),
            )
            return cur.rowcount

    async def max_seq(self) -> int:
        cur = await self._transactions.db.conn.execute(
            "SELECT COALESCE(MAX(seq), 0) AS n FROM messages"
        )
        row = await cur.fetchone()
        return row["n"] if row else 0

    async def for_all_clients(
        self, since: int = 0, limit: int = DEFAULT_PAGE
    ) -> list[tuple[Message, Job]]:
        cur = await self._transactions.db.conn.execute(
            "SELECT * FROM messages WHERE direction = ? AND seq > ? ORDER BY seq LIMIT ?",
            (protocol.DIRECTION_TO_CLIENT, since, limit),
        )
        messages = [message_from_row(row) for row in await cur.fetchall()]
        jobs: dict[str, Job] = {}
        for message in messages:
            if message.job_id not in jobs:
                jobs[message.job_id] = await load_job(self._transactions.db.conn, message.job_id)
        return [(message, jobs[message.job_id]) for message in messages]

    async def ack(self, client: str, upto: int) -> int:
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                "UPDATE messages SET read_at = ? WHERE direction = ? AND seq <= ?"
                " AND read_at IS NULL"
                " AND job_id IN (SELECT id FROM jobs WHERE client = ?)",
                (utc_now().isoformat(), protocol.DIRECTION_TO_CLIENT, upto, client),
            )
            return cur.rowcount

    async def poll(
        self,
        since: int = 0,
        job_id: str | None = None,
        executor: str | None = None,
        limit: int = DEFAULT_PAGE,
    ) -> list[Message]:
        if job_id is None and executor is None:
            raise HubError("poll_target_required")
        where: list[str] = []
        args: list[Any] = []
        if job_id is not None:
            where.append("m.job_id = ?")
            args.append(job_id)
        if executor is not None:
            where.append("j.executor = ?")
            args.append(executor)
        where.append(
            "NOT (m.kind = ? AND EXISTS (SELECT 1 FROM messages r "
            "WHERE r.job_id = m.job_id AND r.direction = ? AND r.kind = ? AND r.seq > m.seq))"
        )
        args.extend([protocol.MSG_STOP, protocol.DIRECTION_TO_EXECUTOR, protocol.MSG_RESUME])
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                "SELECT m.* FROM messages m JOIN jobs j ON j.id = m.job_id"
                f" WHERE m.direction = ? AND m.seq > ? AND {' AND '.join(where)}"
                " ORDER BY m.seq LIMIT ?",
                (protocol.DIRECTION_TO_EXECUTOR, since, *args, limit),
            )
            messages = [message_from_row(row) for row in await cur.fetchall()]
            if messages:
                await conn.execute(
                    "UPDATE messages SET read_at = COALESCE(read_at, ?)"
                    f" WHERE seq IN ({question_marks(messages)})",
                    (utc_now().isoformat(), *(m.seq for m in messages)),
                )
            return messages

    async def notify_client(self, job_id: str, kind: str, payload: dict[str, Any]) -> Message:
        async with self._transactions.transaction() as conn:
            job = await load_job(conn, job_id)
            message = await post_message(conn, job_id, protocol.DIRECTION_TO_CLIENT, kind, payload)
        self._events.wake_waiters(job_id)
        await self._events.emit_job(job, kind, payload.get(protocol.PAYLOAD_TEXT, ""))
        return message
