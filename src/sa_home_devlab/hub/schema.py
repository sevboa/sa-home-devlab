from __future__ import annotations

from collections.abc import Awaitable, Callable

from sa_home_node.db import Database, add_column_if_missing
from sa_home_node.time import utc_now

from sa_home_devlab import protocol

SCHEMA_VERSION = 5

Migration = Callable[[Database], Awaitable[None]]

SCHEMA = """
CREATE TABLE IF NOT EXISTS tokens (
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    hash TEXT NOT NULL UNIQUE,
    created TEXT NOT NULL,
    revoked TEXT,
    tools TEXT NOT NULL DEFAULT '',
    node TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (name, role)
);
CREATE TABLE IF NOT EXISTS heartbeats (
    name TEXT NOT NULL,
    role TEXT NOT NULL,
    data TEXT NOT NULL,
    seen TEXT NOT NULL,
    PRIMARY KEY (name, role)
);
CREATE TABLE IF NOT EXISTS state (
    key TEXT NOT NULL PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
    name TEXT PRIMARY KEY,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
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
    cost_usd REAL NOT NULL DEFAULT 0,
    params TEXT NOT NULL DEFAULT '{}',
    active_seconds REAL NOT NULL DEFAULT 0,
    active_since TEXT
);
CREATE INDEX IF NOT EXISTS jobs_queue ON jobs (status, priority DESC, seq);
CREATE TABLE IF NOT EXISTS messages (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT NOT NULL REFERENCES jobs(id),
    direction TEXT NOT NULL,
    kind TEXT NOT NULL,
    payload TEXT NOT NULL,
    created TEXT NOT NULL,
    read_at TEXT
);
CREATE INDEX IF NOT EXISTS messages_job ON messages (job_id, direction, seq);
CREATE TABLE IF NOT EXISTS job_progress (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    counter INTEGER NOT NULL,
    changed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS job_live (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    data TEXT NOT NULL,
    changed TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reviews (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    verdict TEXT NOT NULL,
    issues TEXT NOT NULL DEFAULT '[]',
    fix_commit TEXT,
    tests TEXT,
    client TEXT NOT NULL,
    created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS epics (
    id TEXT PRIMARY KEY,
    client TEXT NOT NULL,
    project TEXT NOT NULL,
    base_branch TEXT NOT NULL,
    branch TEXT NOT NULL,
    status TEXT NOT NULL,
    question TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL,
    finished TEXT,
    notes TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 0,
    carried_red TEXT NOT NULL DEFAULT '',
    final_job_id TEXT,
    final_fix_rounds INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS epic_tasks (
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
    architect_job_id TEXT,
    architect_answers INTEGER NOT NULL DEFAULT 0,
    review INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (epic_id, idx)
);
"""

KEYED_TABLES = {
    "tokens": "name, role, hash, created, revoked",
    "heartbeats": "name, role, data, seen",
}

ADD_ACTIVE_COLUMNS = (
    ("active_seconds", "REAL NOT NULL DEFAULT 0"),
    ("active_since", "TEXT"),
)

OPEN_RUNNING_ACTIVE = "UPDATE jobs SET active_since = ? WHERE status = ?"

WATCHES_SCHEMA = """
CREATE TABLE IF NOT EXISTS watch_subscriptions (
    chat_id TEXT NOT NULL,
    watched_id TEXT NOT NULL,
    PRIMARY KEY (chat_id, watched_id)
);
"""

ADVICES_SCHEMA = """
CREATE TABLE IF NOT EXISTS task_advices (
    id TEXT PRIMARY KEY,
    client TEXT NOT NULL,
    project TEXT NOT NULL,
    title TEXT NOT NULL,
    advices TEXT NOT NULL,
    reply TEXT NOT NULL DEFAULT '',
    created_id TEXT NOT NULL DEFAULT '',
    created TEXT NOT NULL
);
"""

LEGACY_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("jobs", "params", "TEXT NOT NULL DEFAULT '{}'"),
    ("tokens", "tools", "TEXT NOT NULL DEFAULT ''"),
    ("tokens", "node", "TEXT NOT NULL DEFAULT ''"),
    ("epics", "notes", "TEXT NOT NULL DEFAULT ''"),
    ("epics", "priority", "INTEGER NOT NULL DEFAULT 0"),
    ("epics", "carried_red", "TEXT NOT NULL DEFAULT ''"),
    ("epic_tasks", "architect_job_id", "TEXT"),
    ("epic_tasks", "architect_answers", "INTEGER NOT NULL DEFAULT 0"),
    ("epic_tasks", "review", "INTEGER NOT NULL DEFAULT 0"),
)

FINAL_RUN_COLUMNS = (
    ("final_job_id", "TEXT"),
    ("final_fix_rounds", "INTEGER NOT NULL DEFAULT 0"),
)

EPIC_REVIEW_COLUMN = ("review", "INTEGER NOT NULL DEFAULT 0")


async def _user_version(db: Database) -> int:
    cur = await db.conn.execute("PRAGMA user_version")
    row = await cur.fetchone()
    return int(row[0]) if row is not None else 0


async def _keyed_by_name_only(db: Database, table: str) -> bool:
    cur = await db.conn.execute(f"PRAGMA table_info({table})")
    columns = list(await cur.fetchall())
    key = {row["name"] for row in columns if row["pk"]}
    return bool(columns) and key == {"name"}


async def _migrate_v0_to_v1(db: Database) -> None:
    legacy = [table for table in KEYED_TABLES if await _keyed_by_name_only(db, table)]
    for table in legacy:
        await db.conn.execute(f"ALTER TABLE {table} RENAME TO {table}_legacy")
    await db.conn.executescript(SCHEMA)
    for table in legacy:
        columns = KEYED_TABLES[table]
        await db.conn.execute(
            f"INSERT INTO {table} ({columns}) SELECT {columns} FROM {table}_legacy"
        )
        await db.conn.execute(f"DROP TABLE {table}_legacy")
    for table, column, decl in LEGACY_COLUMNS:
        await add_column_if_missing(db, table, column, decl)
    added_active = False
    for column, decl in ADD_ACTIVE_COLUMNS:
        if await add_column_if_missing(db, "jobs", column, decl) and column == "active_seconds":
            added_active = True
    if added_active:
        await db.conn.execute(
            OPEN_RUNNING_ACTIVE, (utc_now().isoformat(), protocol.STATUS_RUNNING)
        )
    await db.conn.execute("PRAGMA user_version = 1")
    await db.conn.commit()


async def _migrate_v1_to_v2(db: Database) -> None:
    async with db.transaction():
        await db.conn.execute(WATCHES_SCHEMA)
        await db.conn.execute("PRAGMA user_version = 2")


async def _migrate_v2_to_v3(db: Database) -> None:
    async with db.transaction():
        for column, decl in FINAL_RUN_COLUMNS:
            await add_column_if_missing(db, "epics", column, decl)
        await db.conn.execute("PRAGMA user_version = 3")


async def _migrate_v3_to_v4(db: Database) -> None:
    async with db.transaction():
        await db.conn.execute(ADVICES_SCHEMA)
        await db.conn.execute("PRAGMA user_version = 4")


async def _migrate_v4_to_v5(db: Database) -> None:
    async with db.transaction():
        await add_column_if_missing(db, "epic_tasks", *EPIC_REVIEW_COLUMN)
        await db.conn.execute("PRAGMA user_version = 5")


MIGRATIONS: tuple[tuple[int, Migration], ...] = (
    (1, _migrate_v0_to_v1),
    (2, _migrate_v1_to_v2),
    (3, _migrate_v2_to_v3),
    (4, _migrate_v3_to_v4),
    (5, _migrate_v4_to_v5),
)


async def migrate(db: Database) -> int:
    version = await _user_version(db)
    if version > SCHEMA_VERSION:
        raise RuntimeError(
            f"Схема БД версии {version} новее поддерживаемой {SCHEMA_VERSION}"
        )
    if version == SCHEMA_VERSION:
        return version
    for target, step in MIGRATIONS:
        if version < target:
            await step(db)
            version = target
    return version
