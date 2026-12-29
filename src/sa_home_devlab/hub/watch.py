from __future__ import annotations

from collections.abc import Collection
from typing import Any

from sa_home_node.db import Database

from sa_home_devlab import protocol

WATCHERS_SQL = (
    "SELECT chat_id, watched_id FROM watch_subscriptions "
    "WHERE watched_id = ? OR watched_id = ? "
    "OR EXISTS (SELECT 1 FROM epic_tasks tasks "
    "WHERE tasks.epic_id = watch_subscriptions.watched_id AND tasks.job_id = ?) "
    "ORDER BY chat_id, watched_id"
)

EPIC_OF_JOB_SQL = (
    "SELECT epic_id FROM epic_tasks WHERE job_id = ? "
    "UNION SELECT json_extract(params, ?) FROM jobs WHERE id = ? AND kind = ? LIMIT 1"
)

WATCH_SQL = "INSERT OR IGNORE INTO watch_subscriptions (chat_id, watched_id) VALUES (?, ?)"

UNWATCH_SQL = "DELETE FROM watch_subscriptions WHERE chat_id = ? AND watched_id = ?"


class HubWatch:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def watch(self, chat_id: str, ids: Collection[str]) -> None:
        watched = list(dict.fromkeys(ids))
        if not watched:
            return
        async with self._db.transaction() as conn:
            await conn.executemany(
                WATCH_SQL, [(chat_id, watched_id) for watched_id in watched]
            )

    async def unwatch(self, chat_id: str, ids: Collection[str]) -> None:
        watched = list(dict.fromkeys(ids))
        if not watched:
            return
        async with self._db.transaction() as conn:
            for watched_id in watched:
                await conn.execute(UNWATCH_SQL, (chat_id, watched_id))

    async def epic_watchers(self, epic_id: str) -> list[str]:
        cur = await self._db.conn.execute(
            "SELECT watch_subscriptions.chat_id FROM watch_subscriptions"
            " JOIN epics ON epics.id = watch_subscriptions.watched_id"
            " WHERE watch_subscriptions.watched_id = ? AND epics.status = ?",
            (epic_id, protocol.EPIC_DONE),
        )
        return [str(row["chat_id"]) for row in await cur.fetchall()]

    async def epic_of_job(self, job_id: str) -> str:
        cur = await self._db.conn.execute(
            EPIC_OF_JOB_SQL,
            (job_id, "$." + protocol.PARAM_EPIC, job_id, protocol.JOB_KIND_TEST),
        )
        row = await cur.fetchone()
        return str(row["epic_id"] or "") if row else ""

    async def watchers(self, job_id: str, epic_id: str) -> list[dict[str, Any]]:
        cur = await self._db.conn.execute(WATCHERS_SQL, (job_id, epic_id, job_id))
        chats: dict[str, list[str]] = {}
        for row in await cur.fetchall():
            chats.setdefault(row["chat_id"], []).append(row["watched_id"])
        return [
            {"chat_id": chat_id, "ids": sorted(watched_ids)}
            for chat_id, watched_ids in chats.items()
        ]
