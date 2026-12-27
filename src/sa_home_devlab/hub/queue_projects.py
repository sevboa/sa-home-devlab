from __future__ import annotations

import re

from sa_home_node.time import utc_now

from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_transactions import QueueTransactions

PROJECT_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class QueueProjects:
    def __init__(self, transactions: QueueTransactions) -> None:
        self._transactions = transactions

    async def add_project(self, name: str) -> str:
        name = name.strip()
        if not PROJECT_NAME_RE.match(name):
            raise HubError("project_name_invalid")
        async with self._transactions.transaction() as conn:
            cur = await conn.execute("SELECT 1 FROM projects WHERE name = ?", (name,))
            if await cur.fetchone():
                raise HubError("project_exists", name=name)
            await conn.execute(
                "INSERT INTO projects (name, created) VALUES (?, ?)", (name, utc_now().isoformat())
            )
        return name

    async def has_project(self, name: str) -> bool:
        cur = await self._transactions.db.conn.execute(
            "SELECT 1 FROM projects WHERE name = ?", (name,)
        )
        return await cur.fetchone() is not None

    async def remove_project(self, name: str) -> None:
        async with self._transactions.transaction() as conn:
            await conn.execute("DELETE FROM projects WHERE name = ?", (name,))

    async def projects(self) -> list[str]:
        cur = await self._transactions.db.conn.execute("SELECT name FROM projects ORDER BY name")
        return [row["name"] for row in await cur.fetchall()]
