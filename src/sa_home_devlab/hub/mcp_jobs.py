from __future__ import annotations

import re
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any

from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub import job_activity, joblogs, poll_memory, repos
from sa_home_devlab.hub.epic_plan import PlanTask
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.mcp_advice import advice_first, created_view, held_view
from sa_home_devlab.hub.mcp_core import Context, check_ref_name
from sa_home_devlab.hub.mcp_inbox import send
from sa_home_devlab.hub.mcp_limits import LIST_DEFAULT_LIMIT, LIST_MAX_LIMIT
from sa_home_devlab.hub.mcp_texts import model_warnings
from sa_home_devlab.hub.mcp_views import job_view, live_fields, status_message
from sa_home_devlab.hub.task_advisor import AdviceOutcome, AdviceRequest
from sa_home_devlab.hub.task_parts import (
    CHECK_EXIT_HINT,
    CHECK_PROFILES,
    LONG_TASK_COUNTED,
    check_files_of,
    compose_task,
    part_reasons,
    title_reasons,
)
from sa_home_devlab.hub.tool_texts import Phrases


def check_task_length(task: str) -> None:
    if len(task) > protocol.TASK_LONG_CHARS:
        raise HubError(
            "task_too_long", length=len(task), limit=protocol.TASK_LONG_CHARS, counted=LONG_TASK_COUNTED
        )


async def models(ctx: Context) -> Any:
    return await ctx.store.models()


async def _nothing_to_review(
    ctx: Context, project: str, base_branch: str, compare_ref: str
) -> bool:
    root = ctx.store.git_root
    if not base_branch or not await repos.branch_exists(root, project, base_branch):
        return False
    return await repos.is_ancestor(
        root,
        project,
        protocol.HEADS_REF_PREFIX + base_branch,
        protocol.HEADS_REF_PREFIX + compare_ref,
    )


async def submit(
    ctx: Context,
    project: str,
    model: str,
    goal: str,
    bounds: str,
    example: str = "",
    sources: str = "",
    base_branch: str = "",
    priority: int = 0,
    profile: str = protocol.DEFAULT_PROFILE,
    purpose: str = protocol.PURPOSE_DEV,
    depends_on: list[str] | None = None,
    fallback: str = "",
    title: str = "",
    compare_ref: str = "",
    advice_id: str = "",
    advice_reply: str = "",
) -> Any:
    parts = {
        protocol.TASK_GOAL: goal,
        protocol.TASK_EXAMPLE: example,
        protocol.TASK_SOURCES: sources,
        protocol.TASK_BOUNDS: bounds,
    }
    reasons = [*title_reasons(title), *part_reasons(parts)]
    if reasons:
        raise HubError("submit_rejected", tool=protocol.TOOL_SUBMIT, reasons=Phrases(reasons, "; "))
    task = compose_task(parts, title)
    if purpose != protocol.PURPOSE_BENCH:
        check_task_length(task)
    if not base_branch and len(depends_on or []) != 1:
        raise HubError("base_required", project=project)
    if (
        base_branch
        and await ctx.store.queue.projects.has(project)
        and not await repos.branch_exists(ctx.store.git_root, project, base_branch)
    ):
        raise HubError(
            "base_missing",
            project=project,
            branch=base_branch,
            git_path=f"{protocol.HTTP_GIT_PREFIX}{project}{protocol.GIT_REPO_SUFFIX}",
        )
    compare_ref = compare_ref.strip()
    if compare_ref:
        if ".." in compare_ref:
            raise HubError("ref_name_invalid", field="compare_ref", ref=compare_ref)
        check_ref_name(compare_ref, "compare_ref")
        if await ctx.store.queue.projects.has(project) and not await repos.branch_exists(
            ctx.store.git_root, project, compare_ref
        ):
            raise HubError("ref_missing", field="compare_ref", ref=compare_ref)
        if await _nothing_to_review(ctx, project, base_branch, compare_ref):
            raise HubError("review_diff_empty", base=base_branch, compare=compare_ref)
    deps = depends_on or []
    files = check_files_of(bounds) if profile in CHECK_PROFILES else []
    for file in files:
        base = base_branch or protocol.AGENT_BRANCH_PREFIX + deps[0]
        name = PurePosixPath(file).name
        listing = []
        if await repos.branch_exists(ctx.store.git_root, project, base):
            listing = await repos.tests_listing(ctx.store.git_root, project, base)
        ready = file in listing or name in {PurePosixPath(p).name for p in listing}
        if not ready:
            for dep in deps:
                job = await ctx.store.queue.lookup.get_job(dep)
                if job.params.get(protocol.PARAM_PROFILE, protocol.DEFAULT_PROFILE) != (
                    protocol.PROFILE_TESTER
                ):
                    continue
                if file in job.task or name in job.task:
                    ready = True
                    break
        if not ready:
            raise HubError("check_file_missing", file=file, base=base, hint=CHECK_EXIT_HINT)
    outcome = AdviceOutcome()
    if purpose != protocol.PURPOSE_BENCH:
        request = AdviceRequest(
            ctx.client,
            project,
            base_branch or protocol.AGENT_BRANCH_PREFIX + deps[0],
            title,
            [PlanTask(title, task, model, profile)],
        )
        outcome = await advice_first(ctx, request, advice_id, advice_reply)
        if outcome.advices:
            return held_view(ctx, outcome)
    job = await ctx.store.queue.submit(
        ctx.client,
        project,
        model,
        task,
        priority=priority,
        base_branch=base_branch or None,
        profile=profile,
        purpose=purpose,
        depends_on=depends_on or (),
        fallback=fallback,
        session=ctx.session,
        compare_ref=compare_ref,
    )
    return {
        "job": job_view(job, with_task=False),
        **await created_view(
            ctx, outcome, advice_id, advice_reply, job.id, await model_warnings(ctx, model)
        ),
    }


async def test_outcome(ctx: Context, job: Any) -> Any:
    if job.status == protocol.STATUS_DONE:
        message = await ctx.store.queue.lookup.last_message(job.id, protocol.MSG_TEST_DONE)
    elif job.status in protocol.TERMINAL_STATUSES:
        message = await ctx.store.queue.lookup.last_message(job.id, job.status)
    else:
        message = None
    return message.payload if message else None


async def test(
    ctx: Context,
    project: str,
    ref: str = "",
    cmd: str = "",
    args: list[str] | None = None,
    wait: int = 0,
    depends_on: list[str] | None = None,
    fix_model: str = "",
) -> Any:
    if not 0 <= wait <= protocol.TEST_WAIT_MAX_S:
        raise HubError("wait_range", limit=protocol.TEST_WAIT_MAX_S)
    if (
        not depends_on
        and await ctx.store.queue.projects.has(project)
        and not await repos.ref_exists(ctx.store.git_root, project, ref)
    ):
        raise HubError(
            "test_ref_missing",
            ref=ref,
            git_path=f"{protocol.HTTP_GIT_PREFIX}{project}{protocol.GIT_REPO_SUFFIX}",
            snapshot=f"{protocol.TEST_BRANCH_PREFIX}{ctx.client}/<n>",
        )
    job = await ctx.store.queue.submit_test(
        ctx.client, project, ref, cmd, args, depends_on=depends_on or (), fix_model=fix_model
    )
    if wait:
        job = await ctx.store.queue.events.wait_terminal(job.id, wait)
    return {"job": job_view(job, with_task=False), "result": await test_outcome(ctx, job)}


async def test_log(ctx: Context, id: str, file: str = protocol.LOG_FILE_OUTPUT) -> Any:
    job = await ctx.store.queue.lookup.get_job(id, ctx.job_owner())
    allowed = protocol.AGENT_LOG_FILES if job.kind == protocol.JOB_KIND_AGENT else protocol.TEST_LOG_FILES
    if file not in allowed:
        raise HubError("log_file_not_for_job", job_id=id, job_kind=job.kind, allowed=", ".join(allowed))
    tail = joblogs.read_tail(ctx.store.logs_root, id, file, protocol.LOG_TAIL_MAX_BYTES)
    if tail is None:
        raise HubError("log_file_absent", job_id=id, job_status=job.status, file=file)
    text, size = tail
    view = {
        "id": id,
        "file": file,
        "bytes": size,
        "truncated": size > protocol.LOG_TAIL_MAX_BYTES,
        "text": text,
    }
    if job.kind == protocol.JOB_KIND_TEST:
        view[protocol.FIELD_REF] = job.params[protocol.FIELD_REF]
    return view


TEMPLATE_FIELD_RE = re.compile(r"\{\s*(\w+)\s*\}")


def filled_prompt(template: str, fields: dict[str, str]) -> str:
    missing = [name for name in TEMPLATE_FIELD_RE.findall(template) if name not in fields]
    if missing:
        raise HubError("ask_field_missing", field=missing[0])
    return TEMPLATE_FIELD_RE.sub(lambda match: str(fields[match.group(1)]), template)


async def ask_answer(ctx: Context, job: Any) -> str | None:
    if job.status != protocol.STATUS_DONE:
        return None
    message = await ctx.store.queue.lookup.last_message(job.id, protocol.MSG_DONE)
    return message.payload.get(protocol.PAYLOAD_TEXT) if message else None


async def ask(
    ctx: Context,
    project: str = "",
    template: str = "",
    fields: dict[str, str] | None = None,
    model: str = "",
    wait: int = 0,
    id: str = "",
) -> Any:
    if id:
        job = await ctx.store.queue.lookup.get_job(id, ctx.job_owner())
        return {"job": job_view(job, with_task=False), "answer": await ask_answer(ctx, job)}
    if not 0 <= wait <= protocol.ASK_WAIT_MAX_S:
        raise HubError("wait_range", limit=protocol.ASK_WAIT_MAX_S)
    prompt = filled_prompt(template, fields or {})
    catalog = await ctx.store.models()
    chosen = model.strip()
    if any(
        entry[protocol.MODEL_NAME] == chosen
        and entry.get(protocol.MODEL_KIND) == protocol.MODEL_KIND_EXTERNAL
        for entry in catalog
    ):
        raise HubError("ask_model_external", model=chosen)
    names = {
        entry[protocol.MODEL_NAME]
        for entry in catalog
        if entry.get(protocol.MODEL_KIND) != protocol.MODEL_KIND_EXTERNAL
    }
    if names and chosen not in names:
        raise HubError("ask_model_missing", model=chosen)
    job = await ctx.store.queue.submit_ask(ctx.client, project, model, prompt, session=ctx.session)
    if wait:
        job = await ctx.store.queue.events.wait_terminal(job.id, wait)
    return {"job": job_view(job, with_task=False), "answer": await ask_answer(ctx, job)}


def list_row(job: Any) -> dict[str, Any]:
    data = job_view(job, with_task=False)
    params = data.pop("params")
    data[protocol.PARAM_PROFILE] = params.get(protocol.PARAM_PROFILE, protocol.DEFAULT_PROFILE)
    return data


async def list_jobs(
    ctx: Context,
    statuses: list[str] | None = None,
    client: str | None = None,
    limit: int = LIST_DEFAULT_LIMIT,
    offset: int = 0,
) -> Any:
    if statuses is not None:
        unknown = [s for s in statuses if s not in protocol.STATUSES]
        if unknown:
            raise HubError("statuses_unknown", unknown=unknown, known=", ".join(protocol.STATUSES))
    if not 1 <= limit <= LIST_MAX_LIMIT:
        raise HubError("limit_range", limit_max=LIST_MAX_LIMIT)
    if offset < 0:
        raise HubError("offset_negative")
    sees_everyone = ctx.all_jobs or ctx.role != protocol.ROLE_CLIENT
    effective_client = client if sees_everyone else ctx.client
    jobs, total = await ctx.store.queue.lookup.page_jobs(effective_client, statuses, offset, limit)
    return {
        "total": total,
        protocol.FIELD_OFFSET: offset,
        protocol.FIELD_LIMIT: limit,
        "jobs": [list_row(job) | await status_message(ctx, job, LIST_REASON_CHARS) for job in jobs],
    }


async def status(ctx: Context, id: str, peek: bool = False) -> Any:
    job = await ctx.store.queue.lookup.get_job(id, ctx.job_owner())
    view = job_view(job)
    live = (await ctx.store.queue.observation.live_views([job.id])).get(job.id, {})
    view.update(live_fields(job, live))
    if job.kind == protocol.JOB_KIND_TEST:
        view["result"] = await test_outcome(ctx, job)
    view.update(await status_message(ctx, job))
    volatile_fields = protocol.PROGRESS_COUNTER_FIELDS
    if job.kind == protocol.JOB_KIND_AGENT and job.status == protocol.STATUS_RUNNING:
        view.update(await running_activity(ctx, job, live))
    if peek:
        return view
    unchanged = ctx.store.poll_memory.mark(
        ctx.client, protocol.TOOL_STATUS, {protocol.FIELD_ID: id}, view, volatile_fields
    )
    if not unchanged.get(protocol.FIELD_UNCHANGED):
        return unchanged
    if protocol.FIELD_ACTIVITY in view:
        unchanged[protocol.FIELD_NOTE] = poll_memory.running_note(
            view[protocol.FIELD_ACTIVITY], view[protocol.FIELD_IDLE_S]
        )
    return unchanged


async def running_activity(
    ctx: Context, job: Any, live: dict[str, Any]
) -> dict[str, Any]:
    observation = ctx.store.queue.observation
    news = await observation.news_times(job.id)
    live_changed_at = await observation.live_changed_at(job.id)
    now = utc_now()
    started = datetime.fromisoformat(job.started) if job.started else None
    last_news = job_activity.last_news_at(started, news["news"], news["progress_changed"])
    idle_s = job_activity.idle_seconds(last_news, now)
    activity = job_activity.running_agent_activity(
        started,
        last_news,
        news["stalled"],
        live.get(protocol.FIELD_PHASE),
        live_changed_at,
        idle_s,
        now,
    )
    return {protocol.FIELD_ACTIVITY: activity, protocol.FIELD_IDLE_S: idle_s}


LIST_REASON_CHARS = 300


async def resume(
    ctx: Context,
    id: str,
    text: str = "",
    model: str | None = None,
    unlock: list[str] | None = None,
) -> Any:
    payload: dict[str, Any] = {}
    if unlock:
        payload[protocol.PAYLOAD_UNLOCK] = unlock
    if text.strip():
        payload[protocol.PAYLOAD_TEXT] = text
    if model is not None:
        payload[protocol.PAYLOAD_MODEL] = model
    result = await send(ctx, protocol.MSG_RESUME, id, payload)
    result["warnings"] = await model_warnings(ctx, model) if model else []
    return result


async def stop(ctx: Context, id: str) -> Any:
    return await send(ctx, protocol.MSG_STOP, id, {})


async def release(ctx: Context, id: str) -> Any:
    return await send(ctx, protocol.MSG_RELEASE, id, {})


async def review(
    ctx: Context,
    id: str,
    verdict: str,
    issues: list[dict[str, str]] | None = None,
    fix_commit: str = "",
    tests: str = "",
) -> Any:
    return await ctx.store.queue.reviews.add(ctx.client, id, verdict, issues or [], fix_commit, tests)


async def reviews(ctx: Context, model: str = "", since: str = "") -> Any:
    return {"reviews": await ctx.store.queue.reviews.select(model, since)}
