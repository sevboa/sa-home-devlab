from __future__ import annotations

import aiosqlite

from sa_home_devlab.hub.epics import _epic


async def test_epic_row_with_column_from_newer_hub_still_loads():
    async with aiosqlite.connect(":memory:") as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT 'e1' AS id, 'c' AS client, 'p' AS project, 'base/x' AS base_branch, "
            "'epic/e1' AS branch, 'running' AS status, '' AS question, 't' AS created, "
            "NULL AS finished, '' AS notes, 3 AS priority, '' AS carried_red, 's' AS session"
        )
        row = await cursor.fetchone()
    epic = _epic(row)
    assert (epic.id, epic.priority, epic.status) == ("e1", 3, "running")
