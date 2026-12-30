from __future__ import annotations

import json
from dataclasses import asdict, dataclass

from sa_home_node.db import Database
from sa_home_node.time import utc_now

from sa_home_devlab.hub.errors import HubError


@dataclass(frozen=True)
class Advice:
    quote: str
    why: str
    fix: str


class TaskAdvices:
    def __init__(self, db: Database) -> None:
        self._db = db

    async def add(self, advice_id: str, client: str, project: str, title: str, advices: list[Advice]) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO task_advices (id, client, project, title, advices, created)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    advice_id,
                    client,
                    project,
                    title,
                    json.dumps([asdict(advice) for advice in advices], ensure_ascii=False),
                    utc_now().isoformat(),
                ),
            )

    async def check_reply(self, advice_id: str, client: str, reply: str) -> None:
        if not reply.strip():
            raise HubError("advice_reply_required", advice_id=advice_id)
        cur = await self._db.conn.execute(
            "SELECT 1 FROM task_advices WHERE id = ? AND client = ?", (advice_id, client)
        )
        if await cur.fetchone() is None:
            raise HubError("advice_unknown", advice_id=advice_id)

    async def close(self, advice_id: str, reply: str, created_id: str) -> None:
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE task_advices SET reply = ?, created_id = ? WHERE id = ?",
                (reply.strip(), created_id, advice_id),
            )
