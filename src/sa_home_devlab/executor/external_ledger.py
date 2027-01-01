from __future__ import annotations

from dataclasses import dataclass, fields
from pathlib import Path

from sa_home_node.db import Database

EXTERNAL_LEDGER_DB_NAME = "external_ledger.sqlite"

SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_quota (
    day TEXT NOT NULL,
    alias TEXT NOT NULL,
    last_weekly_pct REAL NOT NULL,
    spent_weekly_pct REAL NOT NULL DEFAULT 0,
    PRIMARY KEY (day, alias)
);
CREATE TABLE IF NOT EXISTS job_usage (
    job_id TEXT PRIMARY KEY,
    day TEXT NOT NULL,
    alias TEXT NOT NULL,
    cli_model TEXT NOT NULL,
    profile TEXT NOT NULL,
    project TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    thinking_tokens INTEGER NOT NULL DEFAULT 0,
    weekly_pct REAL NOT NULL DEFAULT 0,
    five_h_pct REAL NOT NULL DEFAULT 0,
    turns INTEGER NOT NULL DEFAULT 0,
    duration_s REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class DailyQuotaRecord:
    day: str
    alias: str
    last_weekly_pct: float
    spent_weekly_pct: float


@dataclass(frozen=True)
class JobUsageRecord:
    job_id: str
    day: str
    alias: str
    cli_model: str
    profile: str
    project: str
    input_tokens: int
    cache_read_tokens: int
    output_tokens: int
    thinking_tokens: int
    weekly_pct: float
    five_h_pct: float
    turns: int
    duration_s: float
    status: str


JOB_USAGE_FIELDS = tuple(item.name for item in fields(JobUsageRecord))
JOB_USAGE_COLUMNS = ", ".join(JOB_USAGE_FIELDS)
JOB_USAGE_PLACEHOLDERS = ", ".join("?" for _ in JOB_USAGE_FIELDS)
JOB_USAGE_UPSERT_SQL = (
    f"INSERT OR REPLACE INTO job_usage ({JOB_USAGE_COLUMNS})"
    f" VALUES ({JOB_USAGE_PLACEHOLDERS})"
)


class ExternalLedger:
    def __init__(self, data_dir: Path, db_name: str = EXTERNAL_LEDGER_DB_NAME) -> None:
        self._db = Database(data_dir / db_name)

    async def open(self) -> None:
        await self._db.open()
        await self._db.conn.executescript(SCHEMA)
        await self._db.conn.commit()

    async def close(self) -> None:
        await self._db.close()

    async def get_daily_quota(self, day: str, alias: str) -> DailyQuotaRecord | None:
        cursor = await self._db.conn.execute(
            "SELECT day, alias, last_weekly_pct, spent_weekly_pct"
            " FROM daily_quota WHERE day = ? AND alias = ?",
            (day, alias),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return DailyQuotaRecord(
            day=row["day"],
            alias=row["alias"],
            last_weekly_pct=float(row["last_weekly_pct"]),
            spent_weekly_pct=float(row["spent_weekly_pct"]),
        )

    async def get_latest_daily_quota(self, alias: str, before_day: str) -> DailyQuotaRecord | None:
        cursor = await self._db.conn.execute(
            "SELECT day, alias, last_weekly_pct, spent_weekly_pct"
            " FROM daily_quota WHERE alias = ? AND day < ? ORDER BY day DESC LIMIT 1",
            (alias, before_day),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return DailyQuotaRecord(
            day=row["day"],
            alias=row["alias"],
            last_weekly_pct=float(row["last_weekly_pct"]),
            spent_weekly_pct=float(row["spent_weekly_pct"]),
        )

    async def upsert_daily_quota(
        self,
        day: str,
        alias: str,
        last_weekly_pct: float,
        spent_weekly_pct: float,
    ) -> None:
        async with self._db.transaction() as connection:
            await connection.execute(
                "INSERT INTO daily_quota (day, alias, last_weekly_pct, spent_weekly_pct)"
                " VALUES (?, ?, ?, ?)"
                " ON CONFLICT(day, alias) DO UPDATE SET"
                " last_weekly_pct = excluded.last_weekly_pct,"
                " spent_weekly_pct = excluded.spent_weekly_pct",
                (day, alias, last_weekly_pct, spent_weekly_pct),
            )

    async def record_job(self, record: JobUsageRecord) -> None:
        values = tuple(getattr(record, name) for name in JOB_USAGE_FIELDS)
        async with self._db.transaction() as connection:
            await connection.execute(JOB_USAGE_UPSERT_SQL, values)

    async def update_job_quota(self, job_id: str, weekly_pct: float, five_h_pct: float) -> None:
        async with self._db.transaction() as connection:
            await connection.execute(
                "UPDATE job_usage SET weekly_pct = ?, five_h_pct = ? WHERE job_id = ?",
                (weekly_pct, five_h_pct, job_id),
            )

    async def get_job(self, job_id: str) -> JobUsageRecord | None:
        cursor = await self._db.conn.execute(
            f"SELECT {JOB_USAGE_COLUMNS} FROM job_usage WHERE job_id = ?",
            (job_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return JobUsageRecord(**{name: row[name] for name in JOB_USAGE_FIELDS})
