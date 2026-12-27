from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

import aiosqlite
from sa_home_node.db import Database


class QueueTransactions:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def transaction(self) -> AsyncGenerator[aiosqlite.Connection, None]:
        async with self._lock, self.db.transaction() as conn:
            yield conn
