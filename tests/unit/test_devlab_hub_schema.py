from __future__ import annotations

import pytest
from sa_home_node.db import Database

from sa_home_devlab.hub import schema
from sa_home_devlab.hub.watch import HubWatch

EXPECTED_TABLES = {
    "tokens",
    "heartbeats",
    "state",
    "projects",
    "jobs",
    "messages",
    "job_progress",
    "job_live",
    "reviews",
    "epics",
    "epic_tasks",
    "task_advices",
    "watch_subscriptions",
}
EXPECTED_INDEXES = {"jobs_queue", "messages_job"}


async def _tables(db: Database) -> set[str]:
    cur = await db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    )
    return {row["name"] for row in await cur.fetchall()}


async def _indexes(db: Database) -> set[str]:
    cur = await db.conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'index' AND name NOT LIKE 'sqlite_%'"
    )
    return {row["name"] for row in await cur.fetchall()}


async def _columns(db: Database, table: str) -> dict[str, int]:
    cur = await db.conn.execute(f"PRAGMA table_info({table})")
    return {row["name"]: row["pk"] for row in await cur.fetchall()}


async def _user_version(db: Database) -> int:
    cur = await db.conn.execute("PRAGMA user_version")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _dump_all(db: Database, tables: set[str] | None = None) -> dict[str, list[tuple]]:
    dump: dict[str, list[tuple]] = {}
    for table in sorted(EXPECTED_TABLES if tables is None else tables):
        cur = await db.conn.execute(f"SELECT * FROM {table} ORDER BY rowid")
        dump[table] = [tuple(row) for row in await cur.fetchall()]
    return dump


async def test_fresh_db_migrates_to_current_version_with_all_tables_and_indexes(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    await db.open()
    try:
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
        assert await _tables(db) == EXPECTED_TABLES
        assert await _indexes(db) == EXPECTED_INDEXES
        assert "carried_red" in await _columns(db, "epics")
        assert (await db.fetch_one("PRAGMA integrity_check")) == {"integrity_check": "ok"}
        assert await db.fetch_all("PRAGMA foreign_key_check") == []
    finally:
        await db.close()


async def test_migrate_current_version_is_idempotent_noop(tmp_path, monkeypatch):
    db = Database(tmp_path / "hub.sqlite")
    await db.open()
    try:
        assert await schema.migrate(db) == schema.SCHEMA_VERSION

        async def boom(_db: Database) -> None:
            raise AssertionError("migration must not run on current version")

        monkeypatch.setattr(schema, "MIGRATIONS", ((1, boom), (2, boom), (3, boom)))
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
    finally:
        await db.close()


async def test_v0_full_db_emulating_live_migrates_byte_for_byte(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    await db.open()
    try:
        await db.conn.executescript(schema.SCHEMA)
        await db.conn.execute(
            "INSERT INTO tokens (name, role, hash, created, revoked, tools, node)"
            " VALUES ('tok1', 'client', 'h1', '2026-12-01T00:00:00+00:00', NULL, '[]', '')"
        )
        await db.conn.execute(
            "INSERT INTO heartbeats (name, role, data, seen)"
            " VALUES ('gw1', 'gateway', '{}', '2026-12-01T00:00:00+00:00')"
        )
        await db.conn.execute("INSERT INTO state (key, value) VALUES ('k1', 'v1')")
        await db.conn.execute(
            "INSERT INTO projects (name, created) VALUES ('demo', '2026-12-01T00:00:00+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, priority,"
            " status, executor, created, started, finished, tokens, cost_usd, params,"
            " active_seconds, active_since)"
            " VALUES ('j1', 'agent', 'demo', 'c1', 'm1', 't1', 'main', 2, 'done', 'ex1',"
            " '2026-12-01T00:00:00+00:00', '2026-12-01T00:01:00+00:00',"
            " '2026-12-01T00:02:00+00:00', 100, 0.5, '{\"a\": 1}', 60.0, NULL)"
        )
        await db.conn.execute(
            "INSERT INTO messages (job_id, direction, kind, payload, created, read_at)"
            " VALUES ('j1', 'to_client', 'done', '{\"text\": \"ok\"}',"
            " '2026-12-01T00:02:00+00:00', NULL)"
        )
        await db.conn.execute(
            "INSERT INTO job_progress (job_id, counter, changed)"
            " VALUES ('j1', 3, '2026-12-01T00:01:30+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO job_live (job_id, data, changed)"
            " VALUES ('j1', '{\"phase\": \"run\"}', '2026-12-01T00:01:30+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO reviews (job_id, verdict, issues, fix_commit, tests, client, created)"
            " VALUES ('j1', 'ok', '[]', NULL, 'pass', 'c1', '2026-12-01T00:03:00+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO epics (id, client, project, base_branch, branch, status, question,"
            " created, finished, notes, priority, carried_red)"
            " VALUES ('e1', 'c1', 'demo', 'main', 'epic/e1', 'done', '',"
            " '2026-12-01T00:00:00+00:00', '2026-12-01T00:05:00+00:00', 'n', 1, '[\"t\"]')"
        )
        await db.conn.execute(
            "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths,"
            " depends_on, job_id, outcome, commit_sha, marked, failures, architect_job_id,"
            " architect_answers)"
            " VALUES ('e1', 0, 'step', 'do', 'm1', 'dev', '[\"src\"]', '[]', 'j1', 'done',"
            " 'abc', '2026-12-01T00:02:00+00:00', 0, 'a1', 1)"
        )
        await db.conn.execute("PRAGMA user_version = 0")
        await db.conn.commit()
        legacy_tables = await _tables(db)
        before = await _dump_all(db, legacy_tables)

        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
        assert await _dump_all(db, legacy_tables) == before
        assert await _dump_all(db, {"watch_subscriptions"}) == {"watch_subscriptions": []}
        assert (await db.fetch_one("PRAGMA integrity_check")) == {"integrity_check": "ok"}
        assert await db.fetch_all("PRAGMA foreign_key_check") == []
    finally:
        await db.close()


async def test_legacy_v0_missing_columns_and_old_pk_migrates_to_v2(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    await db.open()
    try:
        await db.conn.executescript(
            """
            CREATE TABLE tokens (
                name TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                hash TEXT NOT NULL UNIQUE,
                created TEXT NOT NULL,
                revoked TEXT
            );
            CREATE TABLE heartbeats (
                name TEXT PRIMARY KEY,
                role TEXT NOT NULL,
                data TEXT NOT NULL,
                seen TEXT NOT NULL
            );
            CREATE TABLE projects (
                name TEXT PRIMARY KEY,
                created TEXT NOT NULL
            );
            CREATE TABLE jobs (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                kind TEXT NOT NULL,
                project TEXT NOT NULL REFERENCES projects(name),
                client TEXT NOT NULL,
                model TEXT NOT NULL,
                task TEXT NOT NULL,
                base_branch TEXT NOT NULL,
                priority INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL,
                executor TEXT,
                created TEXT NOT NULL,
                started TEXT,
                finished TEXT,
                tokens INTEGER NOT NULL DEFAULT 0,
                cost_usd REAL NOT NULL DEFAULT 0
            );
            CREATE TABLE epics (
                id TEXT PRIMARY KEY,
                client TEXT NOT NULL,
                project TEXT NOT NULL,
                base_branch TEXT NOT NULL,
                branch TEXT NOT NULL,
                status TEXT NOT NULL,
                question TEXT NOT NULL DEFAULT '',
                created TEXT NOT NULL,
                finished TEXT
            );
            CREATE TABLE epic_tasks (
                epic_id TEXT NOT NULL REFERENCES epics(id),
                idx INTEGER NOT NULL,
                title TEXT NOT NULL,
                task TEXT NOT NULL,
                model TEXT NOT NULL,
                profile TEXT NOT NULL,
                paths TEXT NOT NULL,
                depends_on TEXT NOT NULL,
                job_id TEXT,
                outcome TEXT NOT NULL DEFAULT '',
                commit_sha TEXT NOT NULL DEFAULT '',
                marked TEXT,
                failures INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (epic_id, idx)
            );
            """
        )
        await db.conn.execute(
            "INSERT INTO tokens VALUES ('t1', 'client', 'hash1', '2026-11-01T00:00:00+00:00', NULL)"
        )
        await db.conn.execute(
            "INSERT INTO heartbeats VALUES ('h1', 'gateway', '{}', '2026-11-01T00:00:00+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO projects VALUES ('demo', '2026-11-01T00:00:00+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, status,"
            " created) VALUES ('run1', 'agent', 'demo', 'c1', 'm1', 't', 'main', 'running',"
            " '2026-11-01T00:00:00+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, status,"
            " created) VALUES ('que1', 'agent', 'demo', 'c1', 'm1', 't', 'main', 'queued',"
            " '2026-11-01T00:00:00+00:00')"
        )
        await db.conn.execute(
            "INSERT INTO epics VALUES ('e1', 'c1', 'demo', 'main', 'epic/e1', 'active', '',"
            " '2026-11-01T00:00:00+00:00', NULL)"
        )
        await db.conn.execute(
            "INSERT INTO epic_tasks VALUES ('e1', 0, 'step', 'do', 'm1', 'dev', '[]', '[]',"
            " NULL, '', '', NULL, 0)"
        )
        await db.conn.execute("PRAGMA user_version = 0")
        await db.conn.commit()

        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
        tables = await _tables(db)
        assert tables == EXPECTED_TABLES
        assert not any(name.endswith("_legacy") for name in tables)

        token_cols = await _columns(db, "tokens")
        assert token_cols["name"] > 0 and token_cols["role"] > 0
        assert "tools" in token_cols and "node" in token_cols

        hb_cols = await _columns(db, "heartbeats")
        assert hb_cols["name"] > 0 and hb_cols["role"] > 0

        assert await db.fetch_one("SELECT name, role, tools, node FROM tokens") == {
            "name": "t1",
            "role": "client",
            "tools": "",
            "node": "",
        }
        assert await db.fetch_one("SELECT name, role FROM heartbeats") == {
            "name": "h1",
            "role": "gateway",
        }

        jobs = {
            row["id"]: row
            for row in await db.fetch_all(
                "SELECT id, params, active_seconds, active_since FROM jobs"
            )
        }
        assert jobs["run1"]["params"] == "{}"
        assert jobs["run1"]["active_seconds"] == 0
        assert jobs["run1"]["active_since"] is not None
        assert jobs["que1"]["params"] == "{}"
        assert jobs["que1"]["active_seconds"] == 0
        assert jobs["que1"]["active_since"] is None

        epic_cols = await _columns(db, "epics")
        assert {"notes", "priority", "carried_red"} <= set(epic_cols)
        task_cols = await _columns(db, "epic_tasks")
        assert {"architect_job_id", "architect_answers"} <= set(task_cols)

        assert (await db.fetch_one("PRAGMA integrity_check")) == {"integrity_check": "ok"}
        assert await db.fetch_all("PRAGMA foreign_key_check") == []
    finally:
        await db.close()


async def test_newer_schema_version_refuses_migration(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    await db.open()
    try:
        await db.conn.execute("PRAGMA user_version = 99")
        await db.conn.commit()
        with pytest.raises(RuntimeError, match="99"):
            await schema.migrate(db)
        assert await _user_version(db) == 99
    finally:
        await db.close()


async def _build_v1_db(tmp_path) -> Database:
    db = Database(tmp_path / "hub_v1.sqlite")
    await db.open()
    await db.conn.executescript(schema.SCHEMA)
    await db.conn.execute("INSERT INTO state (key, value) VALUES ('k1', 'v1')")
    await db.conn.execute(
        "INSERT INTO projects (name, created) VALUES ('demo', '2026-12-01T00:00:00+00:00')"
    )
    await db.conn.execute(
        "INSERT INTO epics (id, client, project, base_branch, branch, status, question,"
        " created) VALUES ('e1', 'c1', 'demo', 'main', 'epic/e1', 'active', '',"
        " '2026-12-01T00:00:00+00:00')"
    )
    await db.conn.execute("PRAGMA user_version = 1")
    await db.conn.commit()
    return db


async def _pk_columns(db: Database, table: str) -> set[str]:
    cur = await db.conn.execute(f"PRAGMA table_info({table})")
    return {row["name"] for row in await cur.fetchall() if row["pk"]}


async def test_v1_upgrade_to_v2_creates_working_watch_subscriptions_keeps_rows(tmp_path):
    db = await _build_v1_db(tmp_path)
    try:
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
        assert await _tables(db) == EXPECTED_TABLES
        assert await _pk_columns(db, "watch_subscriptions") == {"chat_id", "watched_id"}

        watch = HubWatch(db)
        await watch.watch("chat1", ["e1"])
        rows = await db.fetch_all(
            "SELECT chat_id, watched_id FROM watch_subscriptions"
            " ORDER BY chat_id, watched_id"
        )
        assert [(row["chat_id"], row["watched_id"]) for row in rows] == [("chat1", "e1")]
        assert await watch.watchers("job0", "e1") == [{"chat_id": "chat1", "ids": ["e1"]}]

        assert await db.fetch_one("SELECT key, value FROM state") == {"key": "k1", "value": "v1"}
        assert await db.fetch_one("SELECT name FROM projects") == {"name": "demo"}
        assert await db.fetch_one("SELECT id, status FROM epics") == {"id": "e1", "status": "active"}

        assert (await db.fetch_one("PRAGMA integrity_check")) == {"integrity_check": "ok"}
        assert await db.fetch_all("PRAGMA foreign_key_check") == []
    finally:
        await db.close()


async def test_v1_to_v2_creates_watch_table_without_executescript(tmp_path, monkeypatch):
    db = await _build_v1_db(tmp_path)
    try:
        calls: list[str] = []
        original = db.conn.executescript

        async def spy(script, *args, **kwargs):
            calls.append(script)
            return await original(script, *args, **kwargs)

        monkeypatch.setattr(db.conn, "executescript", spy)
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert calls == []
        assert await _pk_columns(db, "watch_subscriptions") == {"chat_id", "watched_id"}
    finally:
        await db.close()


async def test_migrate_database_already_at_version_left_as_is(tmp_path):
    db = await _build_v1_db(tmp_path)
    try:
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        watch = HubWatch(db)
        await watch.watch("chat1", ["e1", "j2"])
        before_tables = await _tables(db)
        before_watches = await db.fetch_all(
            "SELECT chat_id, watched_id FROM watch_subscriptions"
            " ORDER BY chat_id, watched_id"
        )
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
        assert await _tables(db) == before_tables
        assert await db.fetch_all(
            "SELECT chat_id, watched_id FROM watch_subscriptions"
            " ORDER BY chat_id, watched_id"
        ) == before_watches
    finally:
        await db.close()


async def test_v2_upgrade_adds_final_run_columns_and_keeps_epics(tmp_path):
    db = await _build_v1_db(tmp_path)
    try:
        for column, _ in schema.FINAL_RUN_COLUMNS:
            await db.conn.execute(f"ALTER TABLE epics DROP COLUMN {column}")
        await db.conn.execute(schema.WATCHES_SCHEMA)
        await db.conn.execute("PRAGMA user_version = 2")
        await db.conn.commit()
        before = await db.fetch_one("SELECT * FROM epics")
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert await _user_version(db) == schema.SCHEMA_VERSION
        assert await db.fetch_one("SELECT * FROM epics") == {
            **before,
            "final_job_id": None,
            "final_fix_rounds": 0,
        }
    finally:
        await db.close()
