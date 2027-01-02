from __future__ import annotations

import asyncio
import json
import logging
import secrets
from collections.abc import Collection, Sequence
from dataclasses import dataclass, fields
from pathlib import Path
from typing import Any

import aiosqlite
from sa_home_node.db import Database
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub import joblogs, repos
from sa_home_devlab.hub.epic_final import (
    FINAL_RUN_TITLE,
    FIX_TITLE,
    FinalFix,
    FinalGreen,
    FinalPending,
    FinalRun,
    FinalWait,
    failed_test_files,
    failure_names,
    fix_task_text,
    judge,
)
from sa_home_devlab.hub.epic_plan import (
    PlanTask,
    check_plan,
    epic_test_files,
    later_test_files,
    neighbors_note,
    parse_red_tests,
    red_tests_note,
    returned_test_task,
    review_wait_question,
    tester_locked_files,
)
from sa_home_devlab.hub.epic_reactions import (
    TERMINAL_RETRY_STATUSES,
    UNSET,
    AutoResumeFailed,
    EnsureEpicRunning,
    ReactionAction,
    ReactionInput,
    ResumeAfterTestFix,
    SetEpicStatus,
    SpawnArchitect,
    StopLiveArchitect,
    UpdateTask,
    WaitOwner,
    decide,
)
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue import HubQueue
from sa_home_devlab.hub.queue_jobs import (
    JOB_ID_ALPHABET,
    JOB_ID_LENGTH,
    insert_agent_job,
    insert_full_test_job,
    valid_base_branch,
)
from sa_home_devlab.hub.queue_projects import PROJECT_NAME_RE
from sa_home_devlab.hub.task_parts import compose_task, part_reasons
from sa_home_devlab.hub.tool_texts import Phrase, Phrases
from sa_home_devlab.wire import Job, Message

log = logging.getLogger(__name__)

OUTCOME_DONE = "done"
OUTCOME_FAILED = "failed"
OUTCOME_STOPPED = "stopped"
EPIC_ID_ATTEMPTS = 20
RESUME_AFTER_TEST_FIX = (
    "Тестер исправил тесты, о которых ты спрашивал: новая версия уже в рабочей копии. "
    "Прошлые выводы об этих тестах устарели, прогони их заново."
)
RED_TESTS_REPLACED = "\n\nСписок красных тестов из задачи заменён этим:"
LIVE_JOB_STATUSES = (protocol.STATUS_QUEUED, *protocol.ACTIVE_STATUSES)
FINAL_REPORT_MESSAGES = {
    protocol.STATUS_DONE: protocol.MSG_TEST_DONE,
    protocol.STATUS_FAILED: protocol.MSG_FAILED,
}


@dataclass(frozen=True)
class EpicTask:
    idx: int
    title: str
    task: str
    model: str
    profile: str
    paths: list[str]
    depends_on: list[int]
    job_id: str | None
    outcome: str
    commit: str
    marked: str | None
    failures: int
    architect_job_id: str | None
    architect_answers: int
    review: bool


@dataclass(frozen=True)
class Epic:
    id: str
    client: str
    project: str
    base_branch: str
    branch: str
    status: str
    question: str
    created: str
    finished: str | None
    notes: str = ""
    priority: int = 0
    carried_red: str = ""
    final_job_id: str | None = None
    final_fix_rounds: int = 0


EPIC_FIELDS = frozenset(field.name for field in fields(Epic))


def _epic(row: aiosqlite.Row) -> Epic:
    keys = set(row.keys())
    data = {key: row[key] for key in keys if key in EPIC_FIELDS}
    if "priority" not in keys:
        data["priority"] = 0
    if "carried_red" not in keys:
        data["carried_red"] = ""
    return Epic(**data)


def _task_update_fields(action: UpdateTask) -> dict[str, Any]:
    fields_to_set: dict[str, Any] = {}
    if not isinstance(action.outcome, type(UNSET)):
        fields_to_set["outcome"] = action.outcome
    if not isinstance(action.failures, type(UNSET)):
        fields_to_set["failures"] = action.failures
    if not isinstance(action.architect_job_id, type(UNSET)):
        fields_to_set["architect_job_id"] = action.architect_job_id
    if action.set_marked is True:
        fields_to_set["marked"] = utc_now().isoformat()
    elif action.set_marked is False:
        fields_to_set["marked"] = None
    return fields_to_set


def _epic_task(row: aiosqlite.Row) -> EpicTask:
    return EpicTask(
        idx=row["idx"],
        title=row["title"],
        task=row["task"],
        model=row["model"],
        profile=row["profile"],
        paths=json.loads(row["paths"]),
        depends_on=json.loads(row["depends_on"]),
        job_id=row["job_id"],
        outcome=row["outcome"],
        commit=row["commit_sha"],
        marked=row["marked"],
        failures=row["failures"],
        architect_job_id=row["architect_job_id"],
        architect_answers=row["architect_answers"],
        review=bool(row["review"]),
    )


def _str_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def parse_tasks(raw: Sequence[Any]) -> list[PlanTask]:
    reasons: list[Phrase] = []
    tasks: list[PlanTask] = []
    if not raw:
        raise HubError("epic_no_tasks")
    if len(raw) > protocol.EPIC_MAX_TASKS:
        raise HubError("epic_too_many_tasks", limit=protocol.EPIC_MAX_TASKS)
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            reasons.append(Phrase("task_not_object", index=i))
            continue
        unknown = sorted(set(item) - {*protocol.EPIC_TASK_KEYS, protocol.FIELD_TASK})
        if unknown:
            reasons.append(Phrase("task_unknown_fields", index=i, fields=", ".join(unknown)))
        parts = part_reasons(item)
        reasons.extend(Phrase("task_reason", index=i, reason=reason) for reason in parts)
        title, model = item.get("title", ""), item.get("model", "")
        profile = item.get("profile", protocol.DEFAULT_PROFILE)
        paths, deps = item.get("paths", []), item.get("depends_on", [])
        if not all(isinstance(v, str) for v in (title, model, profile)):
            reasons.append(Phrase("task_strings", index=i))
            continue
        if not model.strip() or not title.strip():
            reasons.append(Phrase("task_title_model_required", index=i))
        if parts:
            continue
        if not PROJECT_NAME_RE.match(profile.strip()):
            reasons.append(Phrase("task_profile_invalid", index=i, profile=profile))
        review = item.get("review", False)
        if not isinstance(review, bool):
            reasons.append(Phrase("task_review_flag", index=i))
        if not _str_list(paths):
            reasons.append(Phrase("task_paths_list", index=i))
            continue
        if not isinstance(deps, list) or not all(
            isinstance(d, int) and not isinstance(d, bool) for d in deps
        ):
            reasons.append(Phrase("task_depends_list", index=i))
            continue
        tasks.append(
            PlanTask(
                title.strip(),
                compose_task(item),
                model.strip(),
                profile.strip(),
                tuple(p.strip() for p in paths),
                tuple(deps),
                review=review,
            )
        )
    if reasons:
        raise HubError("plan_rejected", reasons=Phrases(reasons, "\n- "))
    return tasks


def architect_task_text(
    epic: Epic, task: EpicTask, tasks: Sequence[EpicTask], job: Job, reason: str, tail: str
) -> str:
    lines = [
        f"Эпик {epic.id}, задача {task.idx} ({task.title}), задание {job.id}",
        "",
        reason,
        "",
        f"Заметка владельца: {epic.notes}",
        "",
        "План эпика:",
    ]
    lines += [f"- {t.title}" for t in tasks]
    lines += [
        "",
        "Текущая задача:",
        task.task,
        "",
        tail,
    ]
    return "\n".join(lines)


def _tester_idx(task: EpicTask, tasks: Sequence[EpicTask]) -> int | None:
    return next((i for i in task.depends_on if tasks[i].profile == protocol.PROFILE_TESTER), None)


async def insert_epic_task(
    conn: aiosqlite.Connection, epic_id: str, idx: int, task: PlanTask, job_id: str | None = None
) -> None:
    await conn.execute(
        "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths, depends_on,"
        " job_id, review) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            epic_id,
            idx,
            task.title,
            task.task,
            task.model,
            task.profile,
            json.dumps(list(task.paths), ensure_ascii=False),
            json.dumps(list(task.depends_on)),
            job_id,
            int(task.review),
        ),
    )


class HubEpics:
    def __init__(
        self, db: Database, queue: HubQueue, git_root: Path, *, architect_model: str = ""
    ) -> None:
        self._db = db
        self._queue = queue
        self._git_root = git_root
        self._architect_model = architect_model.strip()
        self._lock = asyncio.Lock()
        queue.events.observers.append(self.sync)

    async def checked_tasks(
        self, project: str, base_branch: str, raw_tasks: Sequence[Any]
    ) -> list[PlanTask]:
        tasks = parse_tasks(raw_tasks)
        if not await self._queue.projects.has(project):
            raise HubError("project_unknown", project=project)
        if not valid_base_branch(base_branch):
            raise HubError(
                "epic_base_branch_invalid",
                base_prefix=protocol.BASE_BRANCH_PREFIX,
                agent_prefix=protocol.AGENT_BRANCH_PREFIX,
                epic_prefix=protocol.EPIC_BRANCH_PREFIX,
            )
        if not await repos.branch_exists(self._git_root, project, base_branch):
            raise HubError("hub_branch_missing", branch=base_branch)
        existing = await repos.tests_listing(self._git_root, project, base_branch)
        reasons = check_plan(tasks, existing)
        if reasons:
            raise HubError("plan_rejected", reasons=Phrases(reasons, "\n- "))
        return tasks

    async def submit(
        self,
        client: str,
        project: str,
        base_branch: str,
        raw_tasks: Sequence[Any],
        notes: str = "",
        priority: int = 0,
        carried_red: list[str] | None = None,
    ) -> dict[str, Any]:
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise HubError("epic_priority_integer")
        tasks = await self.checked_tasks(project, base_branch, raw_tasks)
        async with self._lock:
            epic_id = await self._free_id()
            branch = protocol.EPIC_BRANCH_PREFIX + epic_id
            await repos.create_branch(self._git_root, project, branch, base_branch)
            try:
                async with self._db.transaction() as conn:
                    carried_red_json = json.dumps(carried_red or [], ensure_ascii=False)
                    await conn.execute(
                        "INSERT INTO epics (id, client, project, base_branch, branch, status,"
                        " created, notes, priority, carried_red)"
                        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (
                            epic_id,
                            client,
                            project,
                            base_branch,
                            branch,
                            protocol.EPIC_RUNNING,
                            utc_now().isoformat(),
                            notes,
                            priority,
                            carried_red_json,
                        ),
                    )
                    for i, t in enumerate(tasks):
                        await insert_epic_task(conn, epic_id, i, t)
            except BaseException:
                await repos.delete_branch(self._git_root, project, branch)
                raise
            await self._advance(epic_id)
        return await self.view(client, epic_id)

    async def _free_id(self) -> str:
        for _ in range(EPIC_ID_ATTEMPTS):
            epic_id = "".join(secrets.choice(JOB_ID_ALPHABET) for _ in range(JOB_ID_LENGTH))
            cur = await self._db.conn.execute("SELECT 1 FROM epics WHERE id = ?", (epic_id,))
            if not await cur.fetchone():
                return epic_id
        raise HubError("epic_id_exhausted")

    async def _load(self, epic_id: str) -> Epic:
        cur = await self._db.conn.execute("SELECT * FROM epics WHERE id = ?", (epic_id,))
        row = await cur.fetchone()
        if row is None:
            raise HubError("epic_missing", epic_id=epic_id)
        return _epic(row)

    async def _tasks(self, epic_id: str) -> list[EpicTask]:
        cur = await self._db.conn.execute(
            "SELECT * FROM epic_tasks WHERE epic_id = ? ORDER BY idx", (epic_id,)
        )
        return [_epic_task(row) for row in await cur.fetchall()]

    async def view(self, client: str | None, epic_id: str) -> dict[str, Any]:
        epic = await self._load(epic_id)
        if client is not None and epic.client != client:
            raise HubError("epic_missing", epic_id=epic_id)
        tasks = await self._tasks(epic_id)
        statuses = await self._queue.lookup.job_statuses([t.job_id for t in tasks if t.job_id])
        current = next((t.idx for t in tasks if t.outcome != OUTCOME_DONE), None)
        return {
            "id": epic.id,
            "project": epic.project,
            "base_branch": epic.base_branch,
            "branch": epic.branch,
            "status": epic.status,
            "question": epic.question,
            "created": epic.created,
            "finished": epic.finished,
            protocol.FIELD_NOTES: epic.notes,
            "current": current,
            protocol.FIELD_FINAL_RUN: await self._final_run_view(epic),
            "tasks": [
                {
                    "index": t.idx,
                    "title": t.title,
                    "model": t.model,
                    "profile": t.profile,
                    "paths": t.paths,
                    "depends_on": t.depends_on,
                    "job_id": t.job_id,
                    "job_status": statuses.get(t.job_id or "", ""),
                    "outcome": t.outcome,
                    "commit": t.commit,
                    "marked": t.marked,
                    "failures": t.failures,
                    "architect_job_id": t.architect_job_id,
                    "architect_answers": t.architect_answers,
                    "review": t.review,
                }
                for t in tasks
            ],
        }

    async def _final_run_view(self, epic: Epic) -> dict[str, Any] | None:
        if epic.final_job_id is None:
            return None
        run = await self._final_run(epic, epic.final_job_id)
        return {
            protocol.FIELD_JOB_ID: run.job_id,
            "job_status": run.job_status,
            "fix_rounds": run.fix_rounds,
            protocol.PAYLOAD_FAILURES: failure_names(
                run.report.get(protocol.PAYLOAD_FAILURES) or []
            ),
            protocol.PAYLOAD_FLAKY: failure_names(run.report.get(protocol.PAYLOAD_FLAKY) or []),
        }

    async def task_totals(self, epic_ids: Collection[str]) -> dict[str, int]:
        if not epic_ids:
            return {}
        marks = ", ".join("?" for _ in epic_ids)
        cur = await self._db.conn.execute(
            f"SELECT epic_id, COUNT(*) AS total FROM epic_tasks WHERE epic_id IN ({marks})"
            " GROUP BY epic_id",
            tuple(epic_ids),
        )
        return {row["epic_id"]: row["total"] for row in await cur.fetchall()}

    async def task_titles_by_job(self, job_ids: Collection[str]) -> dict[str, str]:
        if not job_ids:
            return {}
        marks = ", ".join("?" for _ in job_ids)
        cur = await self._db.conn.execute(
            f"SELECT job_id, title FROM epic_tasks WHERE job_id IN ({marks})",
            tuple(job_ids),
        )
        return {row["job_id"]: row["title"] for row in await cur.fetchall()}

    async def active_summaries(self) -> list[dict[str, Any]]:
        cur = await self._db.conn.execute(
            "SELECT id FROM epics WHERE status IN (?, ?) ORDER BY created",
            (protocol.EPIC_RUNNING, protocol.EPIC_WAITING_OWNER),
        )
        summaries = []
        for row in await cur.fetchall():
            epic = await self._load(row["id"])
            tasks = await self._tasks(epic.id)
            current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            summaries.append(
                {
                    protocol.FIELD_ID: epic.id,
                    protocol.FIELD_TITLE: tasks[0].title if tasks else "",
                    "project": epic.project,
                    protocol.FIELD_STATUS: epic.status,
                    protocol.FIELD_QUESTION: epic.question,
                    "done": sum(1 for t in tasks if t.outcome == OUTCOME_DONE),
                    "total": len(tasks),
                    "current_title": current.title if current else FINAL_RUN_TITLE,
                    "current_job": current.job_id if current else epic.final_job_id,
                }
            )
        return summaries

    async def resume(self, epic_id: str, approve: str = "") -> dict[str, Any]:
        async with self._lock:
            epic = await self._load(epic_id)
            if epic.status == protocol.EPIC_DONE:
                raise HubError("epic_already_done", epic_id=epic_id)
            tasks = await self._tasks(epic_id)
            current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            waiting = await self._waiting_review(epic, current)
            if approve:
                if waiting is None or approve != waiting[1].id:
                    raise HubError(
                        "epic_approve_wrong",
                        epic_id=epic_id,
                        approve=approve,
                        waiting=waiting[1].id if waiting else Phrase("epic_approve_none"),
                    )
                if not await self._merge(epic, waiting[0], waiting[1]):
                    return {
                        protocol.FIELD_ID: epic_id,
                        protocol.FIELD_STATUS: (await self._load(epic_id)).status,
                    }
                tasks = await self._tasks(epic_id)
                current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            elif waiting is not None and epic.status == protocol.EPIC_WAITING_OWNER:
                return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: epic.status}
            if current is not None and current.job_id is not None:
                job = await self._queue.lookup.get_job(current.job_id)
                if job.status in (protocol.STATUS_FAILED, protocol.STATUS_STOPPED):
                    await self._queue.post_from_client(
                        job.client,
                        job.id,
                        protocol.MSG_RESUME,
                        {protocol.PAYLOAD_TEXT: "Продолжение по слову владельца."},
                        observe=False,
                    )
                if current.architect_job_id:
                    await self._stop_live_job(job.client, current.architect_job_id)
                await self._update_task(
                    epic_id,
                    current.idx,
                    outcome="",
                    marked=None,
                    failures=0,
                    architect_job_id=None,
                )
            if current is None:
                await self._forget_finished_final_run(epic)
            await self._set_epic(epic_id, protocol.EPIC_RUNNING)
            await self._advance(epic_id)
            status = (await self._load(epic_id)).status
            return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: status}

    async def _waiting_review(self, epic: Epic, task: EpicTask | None) -> tuple[EpicTask, Job] | None:
        if task is None or not task.review or task.job_id is None:
            return None
        job = await self._queue.lookup.get_job(task.job_id)
        if job.status != protocol.STATUS_DONE:
            return None
        return task, job

    async def stop(self, epic_id: str) -> dict[str, Any]:
        async with self._lock:
            epic = await self._load(epic_id)
            if epic.status == protocol.EPIC_DONE:
                raise HubError("epic_already_done", epic_id=epic_id)
            await self._set_epic(epic_id, protocol.EPIC_STOPPED)
            await self._stop_current(epic)
            return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: protocol.EPIC_STOPPED}

    async def delete(self, epic_id: str) -> dict[str, Any]:
        async with self._lock:
            epic = await self._load(epic_id)
            await self._stop_current(epic)
            async with self._db.transaction() as conn:
                await conn.execute("DELETE FROM epic_tasks WHERE epic_id = ?", (epic_id,))
                await conn.execute("DELETE FROM epics WHERE id = ?", (epic_id,))
            await repos.delete_branch(self._git_root, epic.project, epic.branch)
            return {protocol.FIELD_ID: epic_id, protocol.FIELD_STATUS: protocol.EPIC_DELETED}

    async def _stop_current(self, epic: Epic) -> None:
        tasks = await self._tasks(epic.id)
        current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
        job_ids = (current.job_id, current.architect_job_id) if current else (epic.final_job_id,)
        for job_id in filter(None, job_ids):
            await self._stop_live_job(epic.client, job_id)

    async def sync(self, job_id: str) -> None:
        cur = await self._db.conn.execute(
            "SELECT epic_id, idx, job_id, architect_job_id FROM epic_tasks"
            " WHERE job_id = ? OR architect_job_id = ?",
            (job_id, job_id),
        )
        row = await cur.fetchone()
        if row is None:
            await self._sync_final_run(job_id)
            return
        trigger = None if row["job_id"] == job_id else row["architect_job_id"]
        async with self._lock:
            if trigger is None and await self._remerge(row["epic_id"], row["idx"], job_id):
                return
            await self._advance(row["epic_id"], trigger)

    async def _sync_final_run(self, job_id: str) -> None:
        cur = await self._db.conn.execute(
            "SELECT id FROM epics WHERE final_job_id = ?", (job_id,)
        )
        row = await cur.fetchone()
        if row is None:
            return
        async with self._lock:
            await self._advance(row["id"])

    async def _remerge(self, epic_id: str, idx: int, job_id: str) -> bool:
        epic = await self._load(epic_id)
        if epic.status == protocol.EPIC_STOPPED:
            return False
        task = next(t for t in await self._tasks(epic_id) if t.idx == idx)
        if task.outcome != OUTCOME_DONE:
            return False
        job = await self._queue.lookup.get_job(job_id)
        if job.status != protocol.STATUS_DONE:
            return True
        try:
            sha = await repos.merge_branch(
                self._git_root,
                epic.project,
                epic.branch,
                protocol.AGENT_BRANCH_PREFIX + job.id,
                f"epic {epic.id}: задача {task.idx} ({task.title}), повтор задания {job.id}",
            )
        except HubError as exc:
            log.warning("эпик %s: итог повторного круга %s не слит: %s", epic.id, job.id, exc)
            return True
        if sha != task.commit:
            await self._update_task(
                epic.id, task.idx, commit_sha=sha, marked=utc_now().isoformat()
            )
            await self._restart_final_run(epic)
        return True

    async def _restart_final_run(self, epic: Epic) -> None:
        if epic.status == protocol.EPIC_DONE or epic.final_job_id is None:
            return
        await self._stop_live_job(epic.client, epic.final_job_id)
        await self._update_epic(epic.id, final_job_id=None)
        await self._ensure_running(epic)
        await self._advance(epic.id)

    async def _forget_finished_final_run(self, epic: Epic) -> None:
        if epic.final_job_id is None:
            return
        job = await self._queue.lookup.get_job(epic.final_job_id)
        if job.status in protocol.TERMINAL_STATUSES:
            await self._update_epic(epic.id, final_job_id=None, final_fix_rounds=0)

    async def resume_all(self) -> None:
        cur = await self._db.conn.execute(
            "SELECT id FROM epics WHERE status NOT IN (?, ?)",
            (protocol.EPIC_DONE, protocol.EPIC_STOPPED),
        )
        async with self._lock:
            for row in await cur.fetchall():
                await self._advance(row["id"], None)

    async def _set_epic(
        self, epic_id: str, status: str, question: str = "", finished: str | None = None
    ) -> None:
        erase = status in (protocol.EPIC_DONE, protocol.EPIC_STOPPED)
        async with self._db.transaction() as conn:
            notes = ""
            if not erase:
                cur = await conn.execute("SELECT notes FROM epics WHERE id = ?", (epic_id,))
                row = await cur.fetchone()
                notes = row[protocol.FIELD_NOTES] if row else ""
            await conn.execute(
                "UPDATE epics SET status = ?, question = ?, finished = ?, notes = ? WHERE id = ?",
                (status, question, finished, notes, epic_id),
            )

    async def _update_epic(self, epic_id: str, **fields: Any) -> None:
        columns = ", ".join(f"{name} = ?" for name in fields)
        async with self._db.transaction() as conn:
            await conn.execute(
                f"UPDATE epics SET {columns} WHERE id = ?", (*fields.values(), epic_id)
            )

    async def _update_task(self, epic_id: str, idx: int, **fields: Any) -> None:
        columns = ", ".join(f"{name} = ?" for name in fields)
        async with self._db.transaction() as conn:
            await conn.execute(
                f"UPDATE epic_tasks SET {columns} WHERE epic_id = ? AND idx = ?",
                (*fields.values(), epic_id, idx),
            )

    async def _epic_tasks_columns(self) -> list[str]:
        cur = await self._db.conn.execute("PRAGMA table_info(epic_tasks)")
        return [row["name"] for row in await cur.fetchall()]

    async def _red_tests_before(self, task: EpicTask, tasks: Sequence[EpicTask]) -> list[str]:
        red: list[str] = []
        for earlier in (tasks[i] for i in task.depends_on):
            if earlier.profile != protocol.PROFILE_TESTER or earlier.job_id is None:
                continue
            message = await self._queue.lookup.last_message(earlier.job_id, protocol.MSG_DONE)
            summary = message.payload.get(protocol.PAYLOAD_SUMMARY) if message else None
            if isinstance(summary, str):
                red += parse_red_tests(summary)
        return list(dict.fromkeys(red))

    async def collect_carried_red(self, epic_id: str) -> list[str]:
        await self._load(epic_id)
        tasks = await self._tasks(epic_id)
        red: list[str] = []
        for task in tasks:
            if task.profile != protocol.PROFILE_TESTER or task.outcome != OUTCOME_DONE:
                continue
            has_unfinished_dev = False
            for other in tasks:
                if other.profile == protocol.PROFILE_TESTER:
                    continue
                if task.idx in other.depends_on and other.outcome != OUTCOME_DONE:
                    has_unfinished_dev = True
                    break
            if not has_unfinished_dev:
                continue
            if task.job_id is None:
                continue
            message = await self._queue.lookup.last_message(task.job_id, protocol.MSG_DONE)
            summary = message.payload.get(protocol.PAYLOAD_SUMMARY) if message else None
            if isinstance(summary, str):
                red += parse_red_tests(summary)
        return list(dict.fromkeys(red))

    async def _enqueue(self, epic: Epic, task: EpicTask, tasks: Sequence[EpicTask]) -> None:
        is_tester = task.profile == protocol.PROFILE_TESTER
        red = [] if is_tester else await self._red_tests_before(task, tasks)
        if not is_tester:
            current_red = await self.collect_carried_red(epic.id)
            stored_red = json.loads(epic.carried_red) if epic.carried_red else []

            tester_files = set()
            for t in tasks:
                if t.profile == protocol.PROFILE_TESTER and t.outcome == OUTCOME_DONE:
                    tester_files.update(t.paths)

            current_set = set(current_red)
            filtered_stored = [
                test
                for test in stored_red
                if test in current_set or not any(f in test for f in tester_files)
            ]

            skipped_files = set(later_test_files(tasks, task.idx))
            red = [
                test
                for test in dict.fromkeys(filtered_stored + current_red + red)
                if test.split("::", 1)[0] not in skipped_files
            ]
        plan_tasks = [
            PlanTask(t.title, t.task, t.model, t.profile, tuple(t.paths), tuple(t.depends_on)) for t in tasks
        ]
        extra = neighbors_note(plan_tasks, task.idx) if is_tester else ""
        async with self._db.transaction() as conn:
            job = await insert_agent_job(
                conn,
                epic.client,
                epic.project,
                task.model,
                task.task + red_tests_note(red) + extra,
                epic.branch,
                epic.priority,
                task.profile,
                protocol.PURPOSE_DEV,
                extra_params={
                    protocol.PARAM_EPIC: epic.id,
                    protocol.PARAM_EPIC_INDEX: task.idx,
                    protocol.PARAM_PATHS: task.paths,
                    protocol.PARAM_EPIC_SKIP_TESTS: later_test_files(tasks, task.idx),
                    protocol.PARAM_EPIC_LOCKED: tester_locked_files(tasks, task.idx),
                    protocol.PARAM_EPIC_RED_TESTS: red,
                },
            )
            await conn.execute(
                "UPDATE epic_tasks SET job_id = ? WHERE epic_id = ? AND idx = ?",
                (job.id, epic.id, task.idx),
            )

    async def _stop_live_job(self, client: str, job_id: str) -> None:
        job = await self._queue.lookup.get_job(job_id)
        if job.status in LIVE_JOB_STATUSES:
            await self._queue.post_from_client(client, job_id, protocol.MSG_STOP, observe=False)

    async def _architect_saw(self, epic_id: str, idx: int, question: Message) -> bool:
        cur = await self._db.conn.execute(
            "SELECT 1 FROM jobs WHERE json_extract(params, ?) = ? AND json_extract(params, ?) = ?"
            " AND json_extract(params, ?) = ? AND created >= ? LIMIT 1",
            (
                "$." + protocol.PARAM_PROFILE,
                protocol.PROFILE_ARCHITECT_ANSWER,
                "$." + protocol.PARAM_EPIC,
                epic_id,
                "$." + protocol.PARAM_EPIC_INDEX,
                idx,
                question.created,
            ),
        )
        return await cur.fetchone() is not None

    async def _job_tail(self, job: Job) -> str:
        steps = joblogs.read_tail(
            self._queue.observation.logs_root,
            job.id,
            protocol.LOG_FILE_STEPS,
            protocol.EPIC_ARCHITECT_TAIL_BYTES,
        )
        text = steps[0] if steps else ""
        lines = text.splitlines() if text else []
        if len(lines) > protocol.EPIC_ARCHITECT_TAIL_STEPS:
            lines = lines[-protocol.EPIC_ARCHITECT_TAIL_STEPS :]
        tail = "\n".join(lines[-protocol.EPIC_ARCHITECT_TAIL_LINES :])
        return tail[-protocol.EPIC_ARCHITECT_TAIL_CHARS:]

    async def _architect_job(
        self, epic: Epic, task: EpicTask, tasks, job: Job, reason: str
    ) -> None:
        tail = await self._job_tail(job)
        wip_branch = protocol.WIP_BRANCH_PREFIX + job.id
        wip_ref = protocol.HEADS_REF_PREFIX + wip_branch
        base = (
            wip_branch
            if await repos.ref_exists(self._git_root, epic.project, wip_ref)
            else epic.branch
        )
        model = self._architect_model or task.model
        fallback = task.model if self._architect_model and self._architect_model != task.model else ""
        async with self._db.transaction() as conn:
            arch = await insert_agent_job(
                conn,
                epic.client,
                epic.project,
                model,
                architect_task_text(epic, task, tasks, job, reason, tail),
                base,
                epic.priority,
                protocol.PROFILE_ARCHITECT_ANSWER,
                protocol.PURPOSE_DEV,
                fallback=fallback,
                executor=job.executor,
                extra_params={
                    protocol.PARAM_EPIC: epic.id,
                    protocol.PARAM_EPIC_INDEX: task.idx,
                    protocol.PARAM_ARCHITECT_ANSWERS: task.architect_answers,
                    protocol.PARAM_EPIC_LOCKED: epic_test_files(tasks),
                },
            )
            await conn.execute(
                "UPDATE epic_tasks SET architect_job_id = ? WHERE epic_id = ? AND idx = ?",
                (arch.id, epic.id, task.idx),
            )

    async def _architect_done(
        self, epic: Epic, task: EpicTask, tasks: Sequence[EpicTask], job: Job, arch_id: str
    ) -> None:
        message = await self._queue.lookup.last_message(arch_id, protocol.MSG_DONE)
        summary = message.payload.get(protocol.PAYLOAD_SUMMARY) if message else None
        if not isinstance(summary, str):
            return await self._architect_unclear(epic, task, job, summary or "")
        first_line = summary.splitlines()[0].strip() if summary else ""
        if first_line.startswith(protocol.ANSWER_REPLY):
            answer_text = summary[len(protocol.ANSWER_REPLY) :].lstrip()
            await self._architect_answer(epic, task, job, answer_text)
            return
        if first_line.startswith(protocol.ANSWER_BAD_TEST):
            remark = summary[len(protocol.ANSWER_BAD_TEST) :].lstrip()
            await self._architect_test_wrong(epic, task, tasks, job, remark)
            return
        await self._architect_unclear(epic, task, job, summary)

    async def _architect_answer(
        self, epic: Epic, task: EpicTask, job: Job, answer_text: str
    ) -> None:
        answers = task.architect_answers + 1
        if job.status == protocol.STATUS_WAITING_OWNER:
            await self._update_task(
                epic.id, task.idx, architect_answers=answers, architect_job_id=None
            )
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_ANSWER,
                {protocol.PAYLOAD_TEXT: answer_text},
                observe=False,
            )
            await self._ensure_running(epic)
            return
        if job.status in (protocol.STATUS_FAILED, protocol.STATUS_STOPPED):
            await self._update_task(
                epic.id,
                task.idx,
                architect_answers=answers,
                architect_job_id=None,
                outcome="",
                marked=None,
                failures=0,
            )
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_RESUME,
                {protocol.PAYLOAD_TEXT: answer_text},
                observe=False,
            )
            await self._ensure_running(epic)
            return
        await self._set_epic(epic.id, protocol.EPIC_RUNNING)

    async def _architect_test_wrong(
        self,
        epic: Epic,
        task: EpicTask,
        tasks: Sequence[EpicTask],
        job: Job,
        remark: str,
    ) -> None:
        tester_idx = _tester_idx(task, tasks)
        if tester_idx is None:
            await self._architect_unclear(epic, task, job, remark)
            return
        tester_task = tasks[tester_idx]
        if tester_task.job_id is None:
            await self._architect_unclear(epic, task, job, remark)
            return
        if job.status in (protocol.STATUS_RUNNING, protocol.STATUS_WAITING_OWNER):
            await self._queue.post_from_client(
                job.client,
                job.id,
                protocol.MSG_STOP,
                {},
                observe=False,
            )
        await self._update_task(
            epic.id,
            tester_idx,
            job_id=None,
            outcome="",
            marked=None,
            failures=0,
        )
        if remark:
            text, paths = returned_test_task(tester_task.task, tester_task.paths, remark)
            await self._update_task(
                epic.id,
                tester_idx,
                task=text,
                paths=json.dumps(paths, ensure_ascii=False),
            )
        await self._set_epic(epic.id, protocol.EPIC_RUNNING)
        updated_tester_task = (await self._tasks(epic.id))[tester_idx]
        await self._enqueue(epic, updated_tester_task, tasks)
        enqueued_tester_task = (await self._tasks(epic.id))[tester_idx]
        await self._update_task(
            epic.id,
            task.idx,
            architect_answers=task.architect_answers + 1,
            architect_job_id=enqueued_tester_task.job_id,
            outcome="",
            marked=None,
            failures=0,
        )

    async def _ensure_running(self, epic: Epic) -> None:
        if epic.status != protocol.EPIC_RUNNING or epic.question:
            await self._set_epic(epic.id, protocol.EPIC_RUNNING)

    async def _red_tests_after_test_fix(
        self, epic: Epic, task: EpicTask, tasks: Sequence[EpicTask], job: Job
    ) -> list[str]:
        returned = tasks[_tester_idx(task, tasks)]
        corrected = await repos.changed_files(self._git_root, epic.project, returned.commit)
        former = job.params.get(protocol.PARAM_EPIC_RED_TESTS) or []
        untouched = [test for test in former if test.split("::", 1)[0] not in corrected]
        return list(dict.fromkeys(untouched + await self._red_tests_before(task, tasks)))

    async def _resume_after_test_fix(
        self, epic: Epic, task: EpicTask, tasks: Sequence[EpicTask], job: Job
    ) -> None:
        red = await self._red_tests_after_test_fix(epic, task, tasks, job)
        params = {**job.params, protocol.PARAM_EPIC_RED_TESTS: red}
        async with self._db.transaction() as conn:
            await conn.execute(
                "UPDATE jobs SET params = ? WHERE id = ?",
                (json.dumps(params, ensure_ascii=False), job.id),
            )
        text = RESUME_AFTER_TEST_FIX + (RED_TESTS_REPLACED + red_tests_note(red) if red else "")
        await self._queue.post_from_client(
            job.client,
            job.id,
            protocol.MSG_RESUME,
            {protocol.PAYLOAD_TEXT: text},
            observe=False,
        )

    async def _architect_unclear(self, epic: Epic, task: EpicTask, job: Job, summary: str) -> None:
        answers = task.architect_answers + 1
        await self._update_task(
            epic.id, task.idx, architect_answers=answers, architect_job_id=None
        )
        msg = await self._queue.lookup.last_message(job.id, protocol.MSG_QUESTION)
        original = msg.payload.get(protocol.PAYLOAD_TEXT, "") if msg else ""
        if original:
            combined = f"Вопрос работника: {original}\n\nРазбор архитектора:\n{summary}"
        else:
            combined = summary
        await self._wait(epic, job.id, combined)

    async def _architect_failed(self, epic: Epic, task: EpicTask, tasks, job: Job) -> None:
        return await self._react(epic, task, tasks, job, architect=False)

    async def _wait(self, epic: Epic, job_id: str, question: str) -> None:
        if epic.status == protocol.EPIC_WAITING_OWNER and epic.question == question:
            return
        await self._set_epic(epic.id, protocol.EPIC_WAITING_OWNER, question)
        await self._queue.inbox.notify_client(
            job_id,
            protocol.MSG_EPIC_WAITING,
            {protocol.PAYLOAD_TEXT: question, protocol.PARAM_EPIC: epic.id},
        )

    async def _advance(self, epic_id: str, trigger: str | None = None) -> None:
        while True:
            epic = await self._load(epic_id)
            if epic.status == protocol.EPIC_DONE:
                return
            tasks = await self._tasks(epic_id)
            current = next((t for t in tasks if t.outcome != OUTCOME_DONE), None)
            if epic.status == protocol.EPIC_STOPPED:
                return
            if current is None:
                if await self._advance_final_run(epic, tasks):
                    continue
                return
            if current.job_id is None:
                await self._enqueue(epic, current, tasks)
                return
            job = await self._queue.lookup.get_job(current.job_id)
            if trigger and trigger == current.architect_job_id:
                arch = await self._queue.lookup.get_job(trigger)
                if arch.status in (protocol.STATUS_QUEUED, protocol.STATUS_RUNNING):
                    return
                if arch.status == protocol.STATUS_DONE:
                    await self._architect_done(epic, current, tasks, job, trigger)
                    fresh = next(t for t in await self._tasks(epic_id) if t.idx == current.idx)
                    if fresh.architect_job_id != trigger:
                        return
                    continue
                await self._architect_failed(epic, current, tasks, job)
                return
            if job.status == protocol.STATUS_DONE:
                waiting = await self._waiting_review(epic, current)
                if waiting is not None:
                    await self._wait(
                        epic,
                        job.id,
                        review_wait_question(epic.id, current.idx, current.title, job.id),
                    )
                    return
                if not await self._merge(epic, current, job):
                    return
                continue
            await self._react(epic, current, tasks, job)
            return

    async def _advance_final_run(self, epic: Epic, tasks: Sequence[EpicTask]) -> bool:
        if epic.final_job_id is None:
            await self._start_final_run(epic)
            return False
        run = await self._final_run(epic, epic.final_job_id)
        match judge(run):
            case FinalPending():
                await self._resume_final_wait(epic)
            case FinalGreen():
                await self._set_epic(epic.id, protocol.EPIC_DONE, finished=utc_now().isoformat())
                await self._announce_done(epic.id)
            case FinalWait(text=text):
                await self._wait(epic, run.job_id, text)
            case FinalFix() as verdict:
                await self._add_fix_task(epic, tasks, run.job_id, verdict)
                return True
        return False

    async def _final_run(self, epic: Epic, job_id: str) -> FinalRun:
        job = await self._queue.lookup.get_job(job_id)
        kind = FINAL_REPORT_MESSAGES.get(job.status)
        message = await self._queue.lookup.last_message(job_id, kind) if kind else None
        report = message.payload if message else {}
        return FinalRun(epic.id, job_id, job.status, report, epic.final_fix_rounds)

    async def _start_final_run(self, epic: Epic) -> None:
        async with self._db.transaction() as conn:
            job = await insert_full_test_job(
                conn, epic.client, epic.project, epic.branch, {protocol.PARAM_EPIC: epic.id}
            )
            await conn.execute(
                "UPDATE epics SET final_job_id = ? WHERE id = ?", (job.id, epic.id)
            )

    async def _resume_final_wait(self, epic: Epic) -> None:
        if epic.status == protocol.EPIC_WAITING_OWNER:
            await self._update_epic(epic.id, final_fix_rounds=0)
            await self._ensure_running(epic)

    async def _add_fix_task(
        self, epic: Epic, tasks: Sequence[EpicTask], run_id: str, verdict: FinalFix
    ) -> None:
        names = failure_names(verdict.failures)
        existing = await repos.tests_listing(self._git_root, epic.project, epic.branch)
        text = fix_task_text(run_id, verdict, failed_test_files(names, existing))
        developer = next(
            (t for t in reversed(tasks) if t.profile != protocol.PROFILE_TESTER), None
        )
        fix = PlanTask(
            FIX_TITLE.format(job_id=run_id),
            text,
            developer.model if developer else tasks[-1].model,
            developer.profile if developer else protocol.DEFAULT_PROFILE,
        )
        idx = len(tasks)
        async with self._db.transaction() as conn:
            job = await insert_agent_job(
                conn,
                epic.client,
                epic.project,
                fix.model,
                fix.task,
                epic.branch,
                epic.priority,
                fix.profile,
                protocol.PURPOSE_DEV,
                extra_params={
                    protocol.PARAM_EPIC: epic.id,
                    protocol.PARAM_EPIC_INDEX: idx,
                    protocol.PARAM_EPIC_LOCKED: tester_locked_files([*tasks, fix], idx),
                    protocol.PARAM_EPIC_RED_TESTS: names,
                },
            )
            await insert_epic_task(conn, epic.id, idx, fix, job.id)
            await conn.execute(
                "UPDATE epics SET final_job_id = NULL, final_fix_rounds = final_fix_rounds + 1"
                " WHERE id = ?",
                (epic.id,),
            )

    async def _announce_done(self, epic_id: str) -> None:
        push = self._queue.events.chat_sender
        if push is None:
            return
        try:
            await push.on_epic_done(epic_id)
        except Exception:
            log.exception("Готовность эпика %s не дошла до чатов", epic_id)

    async def _merge(self, epic: Epic, task: EpicTask, job: Job) -> bool:
        source = protocol.AGENT_BRANCH_PREFIX + job.id
        try:
            sha = await repos.merge_branch(
                self._git_root,
                epic.project,
                epic.branch,
                source,
                f"epic {epic.id}: задача {task.idx} ({task.title}), задание {job.id}",
            )
        except HubError as exc:
            await self._wait(
                epic,
                job.id,
                f"Эпик {epic.id}, задача {task.idx}: слить {source} в {epic.branch} не "
                f"вышло ({exc}). Исправь ветку и верни задание в очередь или останови.",
            )
            return False
        await self._update_task(
            epic.id,
            task.idx,
            outcome=OUTCOME_DONE,
            commit_sha=sha,
            marked=utc_now().isoformat(),
        )
        await self._ensure_running(epic)
        return True

    async def _reaction_input(
        self,
        epic: Epic,
        task: EpicTask,
        tasks: Sequence[EpicTask],
        job: Job,
        architect: bool,
    ) -> ReactionInput:
        question_text = ""
        is_crane = False
        architect_saw_question = False
        architect_job_done = False
        tester_active = False
        if job.status == protocol.STATUS_WAITING_OWNER:
            msg = await self._queue.lookup.last_message(job.id, protocol.MSG_QUESTION)
            question_text = msg.payload.get(protocol.PAYLOAD_TEXT, "") if msg else ""
            is_crane = bool(msg and msg.payload.get(protocol.PAYLOAD_CRANE))
            architect_saw_question = bool(
                msg is not None and await self._architect_saw(epic.id, task.idx, msg)
            )
        elif job.status in TERMINAL_RETRY_STATUSES:
            if architect and task.architect_job_id is not None:
                arch_job = await self._queue.lookup.get_job(task.architect_job_id)
                architect_job_done = bool(arch_job and arch_job.status == protocol.STATUS_DONE)
            elif not task.outcome and task.architect_job_id is None and task.architect_answers > 0:
                tester_idx = _tester_idx(task, tasks)
                if tester_idx is not None:
                    tester_task = tasks[tester_idx]
                    tester_active = not tester_task.outcome and tester_task.job_id is not None
        return ReactionInput(
            epic_id=epic.id,
            epic_status=epic.status,
            epic_notes=epic.notes,
            task_idx=task.idx,
            task_title=task.title,
            task_outcome=task.outcome,
            task_failures=task.failures,
            task_architect_job_id=task.architect_job_id,
            task_architect_answers=task.architect_answers,
            job_id=job.id,
            job_status=job.status,
            job_client=job.client,
            architect=architect,
            question_text=question_text,
            is_crane=is_crane,
            architect_saw_question=architect_saw_question,
            architect_job_done=architect_job_done,
            tester_active=tester_active,
        )

    async def _apply_reaction(
        self,
        epic: Epic,
        task: EpicTask,
        tasks: Sequence[EpicTask],
        job: Job,
        action: ReactionAction,
    ) -> None:
        match action:
            case SpawnArchitect(text=text):
                await self._architect_job(epic, task, tasks, job, text)
            case WaitOwner(text=text):
                await self._wait(epic, job.id, text)
            case StopLiveArchitect(client=client, architect_job_id=arch_id):
                await self._stop_live_job(client, arch_id)
            case ResumeAfterTestFix():
                await self._resume_after_test_fix(epic, task, tasks, job)
            case AutoResumeFailed(text=text):
                await self._queue.post_from_client(
                    job.client,
                    job.id,
                    protocol.MSG_RESUME,
                    {protocol.PAYLOAD_TEXT: text},
                    observe=False,
                )
            case UpdateTask():
                await self._update_task(epic.id, task.idx, **_task_update_fields(action))
            case SetEpicStatus(status=status):
                await self._set_epic(epic.id, status)
            case EnsureEpicRunning():
                await self._ensure_running(epic)

    async def _react(
        self, epic: Epic, task: EpicTask, tasks, job: Job, architect: bool = True
    ) -> None:
        snapshot = await self._reaction_input(epic, task, tasks, job, architect)
        for action in decide(snapshot):
            await self._apply_reaction(epic, task, tasks, job, action)
