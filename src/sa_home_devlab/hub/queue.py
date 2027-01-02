from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Collection
from pathlib import Path
from typing import Any

from sa_home_node.db import Database
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_dispatch import QueueDispatch, requeue
from sa_home_devlab.hub.queue_events import QueueEvents
from sa_home_devlab.hub.queue_inbox import QueueInbox
from sa_home_devlab.hub.queue_jobs import (
    BRANCH_TAIL_RE,
    check_deps,
    insert_agent_job,
    insert_job,
    maybe_fix_job,
    maybe_retest,
    valid_base_branch,
)
from sa_home_devlab.hub.queue_lookup import QueueLookup
from sa_home_devlab.hub.queue_observe import QueueObservation
from sa_home_devlab.hub.queue_projects import PROJECT_NAME_RE, QueueProjects
from sa_home_devlab.hub.queue_reviews import QueueReviews
from sa_home_devlab.hub.queue_rows import load_job, notify_dependents, post_message
from sa_home_devlab.hub.queue_transactions import QueueTransactions
from sa_home_devlab.hub.transitions import check_transition, transition_job
from sa_home_devlab.wire import Job, Message


def _spend(payload: dict[str, Any]) -> tuple[int, float]:
    tokens = payload.get(protocol.PAYLOAD_TOKENS, 0)
    cost = payload.get(protocol.PAYLOAD_COST_USD, 0)
    if any(isinstance(n, bool) or not isinstance(n, int | float) or n < 0 for n in (tokens, cost)):
        raise HubError("spend_not_number")
    return int(tokens), float(cost)


def _test_result(payload: dict[str, Any]) -> None:
    exit_code = payload.get(protocol.PAYLOAD_EXIT_CODE)
    duration = payload.get(protocol.PAYLOAD_DURATION_S)
    summary = payload.get(protocol.PAYLOAD_SUMMARY)
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        raise HubError("test_done_exit_code")
    if isinstance(duration, bool) or not isinstance(duration, int | float) or duration < 0:
        raise HubError("test_done_duration")
    if not isinstance(summary, dict) or any(
        isinstance(summary.get(key), bool)
        or not isinstance(summary.get(key), int)
        or summary[key] < 0
        for key in protocol.SUMMARY_KEYS
    ):
        raise HubError("test_done_summary", keys=protocol.SUMMARY_KEYS)
    failures = payload.get(protocol.PAYLOAD_FAILURES, [])
    if not isinstance(failures, list) or not all(isinstance(f, dict) for f in failures):
        raise HubError("test_done_failures")
    flaky = payload.get(protocol.PAYLOAD_FLAKY, [])
    if not isinstance(flaky, list) or not all(isinstance(f, dict) for f in flaky):
        raise HubError("test_done_flaky")
    if not isinstance(payload.get(protocol.PAYLOAD_TAIL, ""), str):
        raise HubError("test_done_tail")


class HubQueue:
    def __init__(
        self,
        db: Database,
        logs_root: Path,
        git_root: Path,
        bench_windows: Collection[str] = (),
        *,
        emitter: Callable[[str, dict[str, Any]], Awaitable[None]] | None = None,
    ) -> None:
        self.transactions = QueueTransactions(db)
        self.events = QueueEvents(db, emitter)
        self.dispatch = QueueDispatch(self.transactions, bench_windows)
        self.projects = QueueProjects(self.transactions)
        self.observation = QueueObservation(
            self.transactions, self.events, self.projects, logs_root, git_root
        )
        self.inbox = QueueInbox(self.transactions, self.events)
        self.reviews = QueueReviews(self.transactions, self.events)
        self.lookup = QueueLookup(db)

    async def submit(
        self,
        client: str,
        project: str,
        model: str,
        task: str,
        priority: int = 0,
        base_branch: str | None = None,
        profile: str = protocol.DEFAULT_PROFILE,
        purpose: str = protocol.PURPOSE_DEV,
        depends_on: Collection[str] = (),
        fallback: str = "",
        session: str = "",
        compare_ref: str = "",
    ) -> Job:
        if not model.strip() or not task.strip():
            raise HubError("job_model_task_required")
        if isinstance(priority, bool) or not isinstance(priority, int):
            raise HubError("priority_integer")
        if base_branch is not None and not valid_base_branch(base_branch):
            raise HubError(
                "base_branch_invalid",
                base_prefix=protocol.BASE_BRANCH_PREFIX,
                agent_prefix=protocol.AGENT_BRANCH_PREFIX,
            )
        profile = profile.strip()
        if not PROJECT_NAME_RE.match(profile):
            raise HubError("profile_invalid")
        if purpose not in protocol.PURPOSES:
            raise HubError("purpose_invalid", known=", ".join(protocol.PURPOSES))
        deps = list(dict.fromkeys(depends_on))
        if base_branch is None:
            if len(deps) == 1:
                base_branch = protocol.AGENT_BRANCH_PREFIX + deps[0]
            elif len(deps) > 1:
                raise HubError("dependencies_need_base_branch")
        fallback = fallback.strip()
        if fallback and fallback == model.strip():
            raise HubError("fallback_same_as_model")
        compare_ref = compare_ref.strip()
        if compare_ref and (
            compare_ref.startswith("-")
            or ".." in compare_ref
            or not BRANCH_TAIL_RE.fullmatch(compare_ref)
        ):
            raise HubError("ref_name_invalid", field="compare_ref", ref=compare_ref)
        async with self.transactions.transaction() as conn:
            cur = await conn.execute("SELECT 1 FROM projects WHERE name = ?", (project,))
            if not await cur.fetchone():
                raise HubError("project_unknown", project=project)
            await check_deps(conn, client, deps)
            extra: dict[str, Any] = {}
            if session:
                extra[protocol.PARAM_SESSION] = session
            if compare_ref:
                extra[protocol.PARAM_COMPARE_REF] = compare_ref
            return await insert_agent_job(
                conn,
                client,
                project,
                model.strip(),
                task,
                base_branch,
                priority,
                profile,
                purpose,
                deps,
                fallback,
                extra_params=extra,
            )

    async def submit_test(
        self,
        client: str,
        project: str,
        ref: str,
        cmd: str = "",
        args: list[str] | None = None,
        depends_on: Collection[str] = (),
        fix_model: str = "",
        fix_round: int = 0,
    ) -> Job:
        args = args or []
        deps = list(dict.fromkeys(depends_on))
        if not ref.strip() and len(deps) == 1:
            ref = protocol.AGENT_BRANCH_PREFIX + deps[0]
        if not ref.strip() or ref.startswith("-") or any(c.isspace() for c in ref):
            raise HubError("test_ref_invalid")
        fix_model = fix_model.strip()
        if fix_model and not valid_base_branch(ref):
            raise HubError("fix_model_ref_invalid")
        params = {
            protocol.FIELD_REF: ref,
            protocol.FIELD_CMD: cmd.strip(),
            protocol.FIELD_ARGS: args,
        }
        if fix_model:
            params[protocol.PARAM_FIX_MODEL] = fix_model
        if fix_round > 0:
            params[protocol.PARAM_FIX_ROUND] = fix_round
        async with self.transactions.transaction() as conn:
            cur = await conn.execute("SELECT 1 FROM projects WHERE name = ?", (project,))
            if not await cur.fetchone():
                raise HubError("project_unknown", project=project)
            await check_deps(conn, client, deps)
            if deps:
                params[protocol.PARAM_DEPENDS_ON] = deps
            return await insert_job(
                conn,
                kind=protocol.JOB_KIND_TEST,
                client=client,
                project=project,
                model="",
                task="",
                params=params,
            )

    async def submit_ask(
        self,
        client: str,
        project: str,
        model: str,
        prompt: str,
        session: str = "",
        request_params: dict[str, Any] | None = None,
    ) -> Job:
        if not model.strip() or not prompt.strip():
            raise HubError("job_model_task_required")
        params: dict[str, Any] = {}
        if session:
            params[protocol.PARAM_SESSION] = session
        if request_params:
            params[protocol.PARAM_REQUEST] = request_params
        async with self.transactions.transaction() as conn:
            cur = await conn.execute("SELECT 1 FROM projects WHERE name = ?", (project,))
            if not await cur.fetchone():
                raise HubError("project_unknown", project=project)
            return await insert_job(
                conn,
                kind=protocol.JOB_KIND_ASK,
                client=client,
                project=project,
                model=model.strip(),
                task=prompt,
                params=params,
            )

    async def post_from_executor(
        self,
        job_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        executor: str | None = None,
    ) -> Message:
        payload = payload or {}
        if kind not in protocol.EXECUTOR_MESSAGES:
            raise HubError(
                "message_not_from_executor", kind=kind, known=", ".join(protocol.EXECUTOR_MESSAGES)
            )
        tokens, cost = _spend(payload)
        if kind == protocol.MSG_TEST_DONE:
            _test_result(payload)
        async with self.transactions.transaction() as conn:
            job = await load_job(conn, job_id)
            if executor is not None and job.executor != executor:
                raise HubError("job_not_led_by_executor", job_id=job_id, executor=executor)
            is_test = job.kind == protocol.JOB_KIND_TEST
            if (kind == protocol.MSG_TEST_DONE and not is_test) or (
                kind == protocol.MSG_QUESTION and is_test
            ):
                raise HubError("message_not_allowed", job_id=job_id, job_kind=job.kind, kind=kind)
            if kind == protocol.MSG_REQUEUE:
                if job.status != protocol.STATUS_RUNNING:
                    raise HubError(
                        "message_not_allowed_in_status",
                        job_id=job_id,
                        job_kind=job.kind,
                        job_status=job.status,
                        kind=kind,
                    )
                kind, payload = await requeue(conn, job, payload)
            elif not (
                (
                    kind == protocol.MSG_STOPPED
                    and job.status in (protocol.STATUS_STOPPED, protocol.STATUS_QUEUED)
                )
                or (kind == protocol.MSG_QUESTION and job.status == protocol.STATUS_WAITING_OWNER)
            ):
                target = protocol.MESSAGE_TARGET_STATUS[kind]
                if target is None:
                    if job.status != protocol.STATUS_RUNNING:
                        raise HubError(
                            "message_impossible_in_status",
                            job_id=job_id,
                            kind=kind,
                            job_status=job.status,
                        )
                else:
                    await transition_job(conn, job, target, now=utc_now())
                    if target in (protocol.STATUS_FAILED, protocol.STATUS_STOPPED):
                        await notify_dependents(conn, job, target)
            if kind == protocol.MSG_TEST_DONE:
                await maybe_fix_job(conn, job, payload)
            if kind == protocol.MSG_DONE:
                await maybe_retest(conn, job)
            await conn.execute(
                "UPDATE jobs SET tokens = tokens + ?, cost_usd = cost_usd + ? WHERE id = ?",
                (tokens, cost, job_id),
            )
            message = await post_message(conn, job_id, protocol.DIRECTION_TO_CLIENT, kind, payload)
        self.events.wake_waiters(job_id)
        await self.events.observe(job_id)
        await self.events.emit_job(
            job, kind, payload.get(protocol.PAYLOAD_TEXT, "")
        )
        await self.events.push_watch(
            job_id,
            protocol.MESSAGE_TARGET_STATUS.get(kind) or "",
            payload.get(protocol.PAYLOAD_TEXT, ""),
        )
        return message

    async def post_from_client(
        self,
        client: str | None,
        job_id: str,
        kind: str,
        payload: dict[str, Any] | None = None,
        observe: bool = True,
    ) -> Message:
        payload = payload or {}
        if kind not in protocol.CLIENT_MESSAGES:
            raise HubError(
                "message_not_from_client", kind=kind, known=", ".join(protocol.CLIENT_MESSAGES)
            )
        async with self.transactions.transaction() as conn:
            job = await load_job(conn, job_id)
            if client is not None and job.client != client:
                raise HubError("job_foreign", job_id=job_id)
            if kind == protocol.MSG_ANSWER:
                await transition_job(conn, job, protocol.STATUS_RUNNING, now=utc_now())
            elif kind == protocol.MSG_RESUME:
                if job.status != protocol.STATUS_QUEUED:
                    check_transition(job, protocol.STATUS_QUEUED)
                model = payload.get(protocol.PAYLOAD_MODEL)
                if model is not None and (not isinstance(model, str) or not model.strip()):
                    raise HubError("model_non_empty")
                unlock = payload.get(protocol.PAYLOAD_UNLOCK) or []
                if not isinstance(unlock, list) or not all(
                    isinstance(p, str) and p.strip() for p in unlock
                ):
                    raise HubError("unlock_paths")
                if job.status != protocol.STATUS_QUEUED:
                    await transition_job(conn, job, protocol.STATUS_QUEUED, now=utc_now())
                text = payload.get(protocol.PAYLOAD_TEXT)
                remarks = text.strip() if isinstance(text, str) else ""
                params = {
                    k: v
                    for k, v in job.params.items()
                    if k not in (protocol.PARAM_REMARKS, protocol.PARAM_ATTEMPTS)
                }
                if remarks:
                    params[protocol.PARAM_REMARKS] = remarks
                opened = {p.strip() for p in unlock}
                locked = params.get(protocol.PARAM_EPIC_LOCKED)
                if opened and locked:
                    params[protocol.PARAM_EPIC_LOCKED] = [p for p in locked if p not in opened]
                await conn.execute(
                    "UPDATE jobs SET params = ? WHERE id = ?",
                    (json.dumps(params, ensure_ascii=False), job_id),
                )
                if model is not None:
                    await conn.execute(
                        "UPDATE jobs SET model = ? WHERE id = ?", (model.strip(), job_id)
                    )
            elif kind == protocol.MSG_STOP:
                await transition_job(conn, job, protocol.STATUS_STOPPED, now=utc_now())
                await notify_dependents(conn, job, protocol.STATUS_STOPPED)
                if job.status == protocol.STATUS_QUEUED:
                    await post_message(
                        conn, job_id, protocol.DIRECTION_TO_CLIENT, protocol.MSG_STOPPED, {}
                    )
                    await self.events.emit_job(job, protocol.MSG_STOPPED)
            elif job.status != protocol.STATUS_WAITING_OWNER:
                raise HubError("release_status", job_status=job.status)
            message = await post_message(
                conn, job_id, protocol.DIRECTION_TO_EXECUTOR, kind, payload
            )
        self.events.wake_waiters(job_id)
        if observe:
            await self.events.observe(job_id)
        if kind == protocol.MSG_STOP:
            await self.events.push_watch(job_id, protocol.STATUS_STOPPED, "")
        return message
