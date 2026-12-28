from __future__ import annotations

import json
from collections.abc import Collection
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub import job_activity, joblogs, repos
from sa_home_devlab.hub.queue_dispatch import READY_SQL
from sa_home_devlab.hub.queue_events import QueueEvents
from sa_home_devlab.hub.queue_projects import QueueProjects
from sa_home_devlab.hub.queue_rows import load_job, post_message, question_marks
from sa_home_devlab.hub.queue_transactions import QueueTransactions
from sa_home_devlab.wire import Message

NEWS_TIME_SQL = (
    "SELECT j.started,"
    " (SELECT MAX(created) FROM messages WHERE job_id = j.id AND kind != ?) AS news,"
    " (SELECT MAX(created) FROM messages WHERE job_id = j.id AND kind = ?) AS stalled,"
    " (SELECT changed FROM job_progress WHERE job_id = j.id) AS progress_changed"
    " FROM jobs j WHERE j.id = ?"
)
LIVE_CHANGED_SQL = "SELECT changed FROM job_live WHERE job_id = ?"

LIVE_KEYS = (
    protocol.FIELD_MODEL_STEPS,
    protocol.PAYLOAD_TOKENS,
    protocol.FIELD_SEGMENT_TOKENS,
    protocol.FIELD_REASONING_TOKENS,
    protocol.FIELD_USAGE_KNOWN,
    protocol.FIELD_PHASE,
    protocol.FIELD_CONTEXT_TOKENS,
    protocol.FIELD_CONTEXT_LIMIT,
    protocol.FIELD_FOLDS,
)


def parse(stamp):
    return datetime.fromisoformat(stamp) if stamp else None


class QueueObservation:
    def __init__(
        self,
        transactions: QueueTransactions,
        events: QueueEvents,
        projects: QueueProjects,
        logs_root: Path,
        git_root: Path,
    ) -> None:
        self._transactions = transactions
        self._events = events
        self._projects = projects
        self.logs_root = logs_root
        self._git_root = git_root

    async def note_progress(self, progress: Any, now: datetime | None = None) -> None:
        if not isinstance(progress, dict):
            return
        stamp = (now or utc_now()).isoformat()
        async with self._transactions.transaction() as conn:
            for job_id, counter in progress.items():
                if isinstance(counter, bool) or not isinstance(counter, int):
                    continue
                cur = await conn.execute(
                    "SELECT counter FROM job_progress WHERE job_id = ?", (job_id,)
                )
                row = await cur.fetchone()
                if row is not None and row["counter"] == counter:
                    continue
                cur = await conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,))
                if await cur.fetchone() is None:
                    continue
                await conn.execute(
                    "INSERT INTO job_progress (job_id, counter, changed) VALUES (?, ?, ?)"
                    " ON CONFLICT(job_id) DO UPDATE SET counter = excluded.counter,"
                    " changed = excluded.changed",
                    (job_id, counter, stamp),
                )

    async def note_live(self, live: Any, now: datetime | None = None) -> None:
        if not isinstance(live, dict):
            return
        now = now or utc_now()
        stamp = now.isoformat()
        async with self._transactions.transaction() as conn:
            for job_id, entry in live.items():
                if not isinstance(entry, dict):
                    continue
                cur = await conn.execute("SELECT 1 FROM jobs WHERE id = ?", (job_id,))
                if await cur.fetchone() is None:
                    continue
                cur = await conn.execute(
                    "SELECT data FROM job_live WHERE job_id = ?", (job_id,)
                )
                row = await cur.fetchone()
                prev_phase = None
                if row:
                    prev_data = json.loads(row["data"])
                    prev_phase = prev_data.get(protocol.FIELD_PHASE)
                new_phase = entry.get(protocol.FIELD_PHASE)
                if new_phase != prev_phase:
                    cur = await conn.execute(
                        "SELECT status, active_seconds, active_since FROM jobs WHERE id = ?",
                        (job_id,),
                    )
                    job_row = await cur.fetchone()
                    if job_row and job_row["status"] == protocol.STATUS_RUNNING:
                        if new_phase == protocol.PHASE_MODEL_WAIT:
                            if job_row["active_since"]:
                                elapsed = (
                                    now - datetime.fromisoformat(job_row["active_since"])
                                ).total_seconds()
                                active_seconds = job_row["active_seconds"] + max(0.0, elapsed)
                                await conn.execute(
                                    "UPDATE jobs SET active_seconds = ?, active_since = NULL "
                                    "WHERE id = ?",
                                    (active_seconds, job_id),
                                )
                        elif prev_phase == protocol.PHASE_MODEL_WAIT:
                            await conn.execute(
                                "UPDATE jobs SET active_since = ? WHERE id = ?",
                                (now.isoformat(), job_id),
                            )
                data = {key: entry[key] for key in LIVE_KEYS if key in entry}
                await conn.execute(
                    "INSERT INTO job_live (job_id, data, changed) VALUES (?, ?, ?)"
                    " ON CONFLICT(job_id) DO UPDATE SET data = excluded.data,"
                    " changed = excluded.changed",
                    (job_id, json.dumps(data), stamp),
                )

    async def live_views(self, job_ids: Collection[str]) -> dict[str, dict[str, Any]]:
        if not job_ids:
            return {}
        cur = await self._transactions.db.conn.execute(
            f"SELECT job_id, data FROM job_live WHERE job_id IN ({question_marks(job_ids)})",
            tuple(job_ids),
        )
        return {row["job_id"]: json.loads(row["data"]) for row in await cur.fetchall()}

    async def news_times(self, job_id: str) -> dict[str, datetime | None]:
        cur = await self._transactions.db.conn.execute(
            NEWS_TIME_SQL, (protocol.MSG_STALLED, protocol.MSG_STALLED, job_id)
        )
        row = await cur.fetchone()
        if row is None:
            return {"news": None, "stalled": None, "progress_changed": None}
        return {
            "news": parse(row["news"]),
            "stalled": parse(row["stalled"]),
            "progress_changed": parse(row["progress_changed"]),
        }

    async def live_changed_at(self, job_id: str) -> datetime | None:
        cur = await self._transactions.db.conn.execute(LIVE_CHANGED_SQL, (job_id,))
        row = await cur.fetchone()
        return parse(row["changed"]) if row else None

    async def flag_stalled(
        self, threshold_s: float, executor_alive: bool, now: datetime | None = None
    ) -> list[Message]:
        now = now or utc_now()
        flagged: list[Message] = []
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                "SELECT j.id, j.started, ("
                " SELECT MAX(created) FROM messages WHERE job_id = j.id AND kind != ?) AS news,"
                " (SELECT MAX(created) FROM messages WHERE job_id = j.id AND kind = ?) AS flagged,"
                " (SELECT changed FROM job_progress WHERE job_id = j.id) AS progress_changed"
                " FROM jobs j WHERE j.status = ? AND j.kind = ?",
                (
                    protocol.MSG_STALLED,
                    protocol.MSG_STALLED,
                    protocol.STATUS_RUNNING,
                    protocol.JOB_KIND_AGENT,
                ),
            )
            rows = await cur.fetchall()
            for row in rows:
                last = job_activity.last_news_at(
                    parse(row["started"]), parse(row["news"]), parse(row["progress_changed"])
                )
                if last is None:
                    continue
                silent = (now - last).total_seconds()
                if silent < threshold_s:
                    continue
                flagged_at = parse(row["flagged"])
                if flagged_at and flagged_at > last:
                    continue
                payload = {
                    protocol.PAYLOAD_SILENT_MIN: int(silent // 60),
                    protocol.PAYLOAD_EXECUTOR_ALIVE: executor_alive,
                }
                flagged.append(
                    await post_message(
                        conn, row["id"], protocol.DIRECTION_TO_CLIENT, protocol.MSG_STALLED, payload
                    )
                )
        for msg in flagged:
            job = await load_job(self._transactions.db.conn, msg.job_id)
            await self._events.emit_job(job, "stalled")
        return flagged

    async def flag_waiting(
        self,
        threshold_s: float,
        executor_alive: bool,
        live_models: Collection[str],
        now: datetime | None = None,
    ) -> list[Message]:
        now = now or utc_now()
        flagged: list[Message] = []
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                "SELECT id, model, params, created FROM jobs "
                f"WHERE status = ? AND kind = ? AND {READY_SQL} "
                "ORDER BY seq",
                (protocol.STATUS_QUEUED, protocol.JOB_KIND_AGENT, protocol.STATUS_DONE),
            )
            rows = await cur.fetchall()
            for row in rows:
                created = datetime.fromisoformat(row["created"])
                waited = (now - created).total_seconds()
                if waited < threshold_s:
                    continue
                model = row["model"]
                params = json.loads(row["params"])
                fallback = params.get(protocol.PARAM_FALLBACK, "")
                if not executor_alive:
                    kind = protocol.MSG_EXECUTOR_OFFLINE
                elif model not in live_models and fallback not in live_models:
                    kind = protocol.MSG_WAITING_MODEL
                else:
                    continue
                cur = await conn.execute(
                    "SELECT 1 FROM messages WHERE job_id = ? AND kind = ?",
                    (row["id"], kind),
                )
                if await cur.fetchone():
                    continue
                payload = {protocol.PAYLOAD_WAITED_MIN: int(waited // 60)}
                flagged.append(
                    await post_message(
                        conn, row["id"], protocol.DIRECTION_TO_CLIENT, kind, payload
                    )
                )
        for msg in flagged:
            job = await load_job(self._transactions.db.conn, msg.job_id)
            await self._events.emit_job(job, msg.kind)
        return flagged

    async def purge(self, retention_days: int, now: datetime | None = None) -> int:
        border = ((now or utc_now()) - timedelta(days=retention_days)).isoformat()
        async with self._transactions.transaction() as conn:
            cur = await conn.execute(
                "DELETE FROM messages WHERE read_at IS NOT NULL AND read_at < ?", (border,)
            )
            removed = cur.rowcount
            await conn.execute(
                "DELETE FROM job_progress WHERE job_id IN"
                " (SELECT id FROM jobs WHERE finished IS NOT NULL AND finished < ?)",
                (border,),
            )
            await conn.execute(
                "DELETE FROM job_live WHERE job_id IN"
                " (SELECT id FROM jobs WHERE finished IS NOT NULL AND finished < ?)",
                (border,),
            )
            cur = await conn.execute(
                "SELECT id FROM jobs WHERE kind = ? AND finished IS NOT NULL AND finished < ?",
                (protocol.JOB_KIND_TEST, border),
            )
            expired = [row["id"] for row in await cur.fetchall()]
        for job_id in expired:
            joblogs.remove(self.logs_root, job_id)
        await self._sweep_wip(border)
        return removed

    async def _sweep_wip(self, border: str) -> None:
        for project in await self._projects.names():
            for job_id in await repos.list_wip_branches(self._git_root, project):
                if await self._wip_abandoned(job_id, border):
                    await repos.delete_branch(
                        self._git_root, project, f"{protocol.WIP_BRANCH_PREFIX}{job_id}"
                    )

    async def _wip_abandoned(self, job_id: str, border: str) -> bool:
        async with self._transactions.transaction() as conn:
            cur = await conn.execute("SELECT status, finished FROM jobs WHERE id = ?", (job_id,))
            row = await cur.fetchone()
        if row is None:
            return True
        ended = row["status"] in (protocol.STATUS_STOPPED, protocol.STATUS_FAILED)
        return ended and bool(row["finished"]) and row["finished"] < border
