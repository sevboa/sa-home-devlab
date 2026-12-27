from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import cache
from pathlib import Path, PurePosixPath
from typing import Any

from sa_home_devlab import protocol, task_template
from sa_home_devlab.hub import joblogs, repos
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_jobs import BRANCH_TAIL_RE
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_parts import (
    CHECK_EXIT_HINT,
    CHECK_PROFILES,
    LEGACY_TASK_HINT,
    LONG_TASK_COUNTED,
    check_files_of,
    compose_task,
    part_reasons,
    title_of,
    title_reasons,
)
from sa_home_devlab.hub.tool_texts import DEFAULT_TOOLS_LANG, Phrase, Phrases, ToolTexts, load_catalog
from sa_home_devlab.wire import wire_job

RESOURCES_DIR = Path(__file__).parent / "resources"
MARKDOWN_MIME = "text/markdown"
JSON_TYPES: dict[str, type] = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
ARRAY_OF_STRINGS = {"type": "string"}
BASE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


@dataclass(frozen=True)
class Context:
    store: HubStore
    client: str
    session: str = ""
    tools: tuple[str, ...] = ()
    content_dir: Path | None = None
    role: str = protocol.ROLE_CLIENT
    all_jobs: bool = False
    upstreams: dict[str, str] = field(default_factory=dict)
    tools_lang: str = DEFAULT_TOOLS_LANG

    def job_owner(self) -> str | None:
        return None if self.all_jobs else self.client


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    required: bool = False
    items: dict[str, Any] | None = None


Handler = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    params: tuple[Param, ...]
    handler: Handler
    retired: dict[str, Phrase] = field(default_factory=dict)

    def description(self, texts: ToolTexts) -> str:
        return texts.render(texts.tool(self.name)["description"])

    def schema(self, texts: ToolTexts) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        for param in self.params:
            spec: dict[str, Any] = {
                "type": param.type,
                "description": texts.param(self.name, param.name),
            }
            if param.type == "array":
                spec["items"] = self.items_schema(param, texts)
            properties[param.name] = spec
        return {
            "type": "object",
            "properties": properties,
            "required": [p.name for p in self.params if p.required],
        }

    def items_schema(self, param: Param, texts: ToolTexts) -> dict[str, Any]:
        items: dict[str, Any] = dict(param.items or ARRAY_OF_STRINGS)
        if items["type"] != "object":
            return items
        items["properties"] = {
            name: {**spec, "description": texts.item(self.name, param.name, name)}
            if spec["type"] != "array"
            else spec
            for name, spec in items["properties"].items()
        }
        return items

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        known = {param.name: param for param in self.params}
        for name in arguments:
            if name in self.retired:
                raise HubError("retired_param", tool=self.name, hint=self.retired[name])
            if name not in known:
                raise HubError("unknown_param", tool=self.name, param=name, known=", ".join(known))
        for param in self.params:
            if param.required and param.name not in arguments:
                raise HubError("missing_param", tool=self.name, param=param.name)
        for name, value in arguments.items():
            param = known[name]
            expected = JSON_TYPES[param.type]
            bad = not isinstance(value, expected) or (param.type != "boolean" and isinstance(value, bool))
            if param.type == "array":
                item_type = JSON_TYPES[(param.items or ARRAY_OF_STRINGS)["type"]]
                bad = not isinstance(value, list) or not all(isinstance(v, item_type) for v in value)
            if bad:
                raise HubError("param_type", tool=self.name, param=name, type=param.type)
        return arguments


def job_view(job: Any, with_task: bool = True) -> dict[str, Any]:
    data = wire_job(job)
    data[protocol.FIELD_ACTIVE_S] = job.active_s()
    data[protocol.FIELD_TITLE] = title_of(job.task)
    if not with_task:
        del data["task"]
    return data


def live_fields(job: Any, live: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {protocol.PAYLOAD_TOKENS: max(job.tokens, live.get(protocol.PAYLOAD_TOKENS, 0))}
    for key in protocol.LIVE_VIEW_FIELDS:
        if key in live:
            fields[key] = live[key]
    if job.status == protocol.STATUS_RUNNING and live.get(protocol.FIELD_PHASE):
        fields[protocol.FIELD_PHASE] = live[protocol.FIELD_PHASE]
    if not live.get(protocol.FIELD_USAGE_KNOWN, True) and not fields[protocol.PAYLOAD_TOKENS]:
        fields[protocol.FIELD_USAGE_KNOWN] = False
    return fields


async def model_warnings(ctx: Context, model: str) -> list[str]:
    names = {entry[protocol.MODEL_NAME] for entry in await ctx.store.models()}
    if model.strip() in names:
        return []
    return [error_text(ctx, "model_not_in_catalog", model=model.strip())]


def check_task_length(task: str) -> None:
    if len(task) > protocol.TASK_LONG_CHARS:
        raise HubError(
            "task_too_long", length=len(task), limit=protocol.TASK_LONG_CHARS, counted=LONG_TASK_COUNTED
        )


async def models(ctx: Context) -> Any:
    return await ctx.store.models()


async def project_add(ctx: Context, name: str) -> Any:
    await ctx.store.add_project(name)
    name = name.strip()
    return {"name": name, "git_path": f"{protocol.HTTP_GIT_PREFIX}{name}{protocol.GIT_REPO_SUFFIX}"}


async def projects(ctx: Context) -> Any:
    return await ctx.store.queue.projects.projects()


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
        and await ctx.store.queue.projects.has_project(project)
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
        if await ctx.store.queue.projects.has_project(project) and not await repos.branch_exists(
            ctx.store.git_root, project, compare_ref
        ):
            raise HubError("ref_missing", field="compare_ref", ref=compare_ref)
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
        "warnings": [*await model_warnings(ctx, model)],
    }


async def epic_submit(
    ctx: Context,
    project: str,
    base_branch: str,
    tasks: list[dict[str, Any]],
    notes: str = "",
    replaces: str = "",
    priority: int = 0,
) -> Any:
    carried = ""
    carried_red: list[str] | None = None
    if replaces:
        carried = (await ctx.store.epics.view(ctx.client, replaces))[protocol.FIELD_NOTES]
        carried_red = await ctx.store.epics.collect_carried_red(replaces)
    view = await ctx.store.epics.submit(
        ctx.client,
        project,
        base_branch,
        tasks,
        notes=notes or carried,
        priority=priority,
        carried_red=carried_red,
    )
    if replaces:
        await ctx.store.epics.delete(replaces)
    models = sorted({t["model"] for t in tasks if isinstance(t.get("model"), str)})
    warnings = [w for name in models for w in await model_warnings(ctx, name)]
    return {"epic": view, "warnings": warnings}


async def epic(ctx: Context, id: str) -> Any:
    return await ctx.store.epics.view(ctx.job_owner(), id)


async def epic_resume(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.job_owner(), id)
    return await ctx.store.epics.resume(id)


async def epic_stop(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.job_owner(), id)
    return await ctx.store.epics.stop(id)


async def epic_delete(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.job_owner(), id)
    return await ctx.store.epics.delete(id)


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
        and await ctx.store.queue.projects.has_project(project)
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
    names = {entry[protocol.MODEL_NAME] for entry in await ctx.store.models()}
    if names and model.strip() not in names:
        raise HubError("ask_model_missing", model=model.strip())
    job = await ctx.store.queue.submit_ask(ctx.client, project, model, prompt, session=ctx.session)
    if wait:
        job = await ctx.store.queue.events.wait_terminal(job.id, wait)
    return {"job": job_view(job, with_task=False), "answer": await ask_answer(ctx, job)}


LIST_DEFAULT_LIMIT = 20
LIST_MAX_LIMIT = 50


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


async def status(ctx: Context, id: str) -> Any:
    job = await ctx.store.queue.lookup.get_job(id, ctx.job_owner())
    view = job_view(job)
    lives = await ctx.store.queue.observation.live_views([job.id])
    view.update(live_fields(job, lives.get(job.id, {})))
    if job.kind == protocol.JOB_KIND_TEST:
        view["result"] = await test_outcome(ctx, job)
    view.update(await status_message(ctx, job))
    return ctx.store.poll_memory.mark(
        ctx.client, protocol.TOOL_STATUS, {protocol.FIELD_ID: id}, view, protocol.PROGRESS_COUNTER_FIELDS
    )


INBOX_DEFAULT_LIMIT = 20
INBOX_MAX_LIMIT = 100
INBOX_TEXT_CHARS = 1500
INBOX_FAILURES_SHOWN = 10
INBOX_KINDS: tuple[str, ...] = (
    protocol.MSG_QUESTION,
    protocol.MSG_DONE,
    protocol.MSG_FAILED,
    protocol.MSG_STOPPED,
    protocol.MSG_TEST_DONE,
    protocol.MSG_STALLED,
    protocol.MSG_DEPENDENCY_FAILED,
    protocol.MSG_FIX_EXHAUSTED,
    protocol.MSG_EPIC_WAITING,
)
JOB_STATUS_MESSAGE: dict[str, tuple[str, str]] = {
    protocol.STATUS_WAITING_OWNER: (protocol.MSG_QUESTION, "question"),
    protocol.STATUS_FAILED: (protocol.MSG_FAILED, "reason"),
}
LIST_REASON_CHARS = 300


def shortened(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


def inbox_payload(payload: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, value in payload.items():
        if key == protocol.PAYLOAD_TAIL:
            continue
        if isinstance(value, str):
            value = shortened(value, INBOX_TEXT_CHARS)
        elif key == "failures" and isinstance(value, list):
            value = value[:INBOX_FAILURES_SHOWN]
        compact[key] = value
    return compact


def inbox_row(message: Any) -> dict[str, Any]:
    return {
        protocol.FIELD_SEQ: message.seq,
        "job_id": message.job_id,
        "kind": message.kind,
        "created": message.created,
        "read": message.read,
        "payload": inbox_payload(message.payload),
    }


def utc_moment(field_name: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        raise HubError("bad_date", field=field_name, value=value) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


async def inbox(
    ctx: Context,
    job_id: str | None = None,
    unread: bool = True,
    since: int = 0,
    after: str | None = None,
    before: str | None = None,
    kinds: list[str] | None = None,
    limit: int = INBOX_DEFAULT_LIMIT,
) -> Any:
    if since < 0 or not 1 <= limit <= INBOX_MAX_LIMIT:
        raise HubError("inbox_range", limit_max=INBOX_MAX_LIMIT)
    created_after = utc_moment("after", after)
    created_before = utc_moment("before", before)
    owner = ctx.client
    if job_id:
        job = await ctx.store.queue.lookup.get_job(job_id, ctx.job_owner())
        owner = job.client
    messages = await ctx.store.queue.inbox.client_messages(
        owner,
        kinds or INBOX_KINDS,
        job_id=job_id or None,
        unread_only=unread,
        since=since,
        created_after=created_after,
        created_before=created_before,
        limit=limit,
    )
    if unread:
        await ctx.store.queue.inbox.mark_read([m.seq for m in messages])
    reply = {
        protocol.FIELD_MESSAGES: [inbox_row(m) for m in messages],
        protocol.FIELD_CURSOR: messages[-1].seq if messages else since,
    }
    arguments = {
        "job_id": job_id,
        "unread": unread,
        "since": since,
        "after": after,
        "before": before,
        "kinds": kinds,
        "limit": limit,
    }
    return ctx.store.poll_memory.mark(ctx.client, protocol.TOOL_INBOX, arguments, reply)


async def status_message(ctx: Context, job: Any, chars: int | None = None) -> dict[str, str]:
    wanted = JOB_STATUS_MESSAGE.get(job.status)
    if wanted is None:
        return {}
    kind, field_name = wanted
    message = await ctx.store.queue.lookup.last_message(job.id, kind)
    text = message.payload.get(protocol.PAYLOAD_TEXT) if message else None
    if not text:
        return {}
    return {field_name: shortened(text, chars) if chars else text}


async def ack(ctx: Context, upto: int) -> Any:
    return {"acked": await ctx.store.queue.inbox.ack(ctx.client, upto)}


async def send(ctx: Context, kind: str, job_id: str, payload: dict[str, Any]) -> Any:
    message = await ctx.store.queue.post_from_client(ctx.job_owner(), job_id, kind, payload)
    job = await ctx.store.queue.lookup.get_job(job_id, ctx.job_owner())
    return {protocol.FIELD_SEQ: message.seq, "status": job.status}


async def answer(ctx: Context, id: str, text: str) -> Any:
    if not text.strip():
        raise HubError("answer_empty")
    return await send(ctx, protocol.MSG_ANSWER, id, {protocol.PAYLOAD_TEXT: text})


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
    return await ctx.store.queue.review_log.add_review(ctx.client, id, verdict, issues or [], fix_commit, tests)


async def reviews(ctx: Context, model: str = "", since: str = "") -> Any:
    return {"reviews": await ctx.store.queue.review_log.reviews(model, since)}


BRANCHES_LIMIT_DEFAULT = 30
BRANCHES_LIMIT_MAX = 100
HIDDEN_BRANCH_PREFIXES = (
    protocol.WIP_BRANCH_PREFIX,
    protocol.TEST_BRANCH_PREFIX,
    protocol.ARCHIVE_BRANCH_PREFIX,
)


async def require_project(ctx: Context, project: str) -> None:
    if not await ctx.store.queue.projects.has_project(project):
        raise HubError("project_missing", project=project)


def branches_limit(limit: int) -> int:
    if limit < 1 or limit > BRANCHES_LIMIT_MAX:
        raise HubError("limit_range", limit_max=BRANCHES_LIMIT_MAX)
    return limit


async def branches(ctx: Context, project: str, prefix: str = "", limit: int = BRANCHES_LIMIT_DEFAULT) -> Any:
    await require_project(ctx, project)
    limit = branches_limit(limit)
    hub = [
        branch
        for branch in await repos.list_branches(ctx.store.git_root, project)
        if branch["branch"].startswith(prefix)
        and (prefix or not branch["branch"].startswith(HIDDEN_BRANCH_PREFIXES))
    ]
    result: dict[str, Any] = {"hub_total": len(hub), "hub": hub[:limit]}
    url = ctx.upstreams.get(project)
    if url:
        upstream = [ref for ref in await repos.upstream_refs(url) if ref.startswith(prefix)]
        result["upstream_total"] = len(upstream)
        result["upstream"] = upstream[:limit]
    else:
        result["upstream"] = None
    return result


async def base(ctx: Context, project: str, name: str, from_ref: str) -> Any:
    await require_project(ctx, project)
    if not BASE_NAME_RE.fullmatch(name):
        raise HubError("base_name")
    if from_ref.startswith("-") or not BRANCH_TAIL_RE.fullmatch(from_ref):
        raise HubError("ref_name_invalid", field="from_ref", ref=from_ref)
    branch = protocol.BASE_BRANCH_PREFIX + name
    if await repos.branch_exists(ctx.store.git_root, project, from_ref):
        sha = await repos.rev(ctx.store.git_root, project, from_ref)
        source = "hub"
    elif url := ctx.upstreams.get(project):
        try:
            sha = await repos.fetch_upstream(ctx.store.git_root, project, url, from_ref)
        except HubError as exc:
            raise HubError("from_ref_missing", ref=from_ref) from exc
        source = "upstream"
    else:
        raise HubError("from_ref_no_upstream", ref=from_ref, project=project)
    previous = await repos.set_branch(ctx.store.git_root, project, branch, sha)
    return {"base_branch": branch, "sha": sha, "source": source, "previous_sha": previous}


FILE_LINES_DEFAULT = 400
DIFF_CHARS_DEFAULT = 30000
DIFF_CHARS_MAX = 60000


def check_ref_name(ref: str, what: str) -> None:
    if ref.startswith("-") or not BRANCH_TAIL_RE.fullmatch(ref):
        raise HubError("ref_name_invalid", field=what, ref=ref)


async def require_ref(ctx: Context, project: str, ref: str, what: str) -> None:
    check_ref_name(ref, what)
    if not await repos.ref_exists(ctx.store.git_root, project, ref):
        raise HubError("ref_missing", field=what, ref=ref)


async def read_file(
    ctx: Context,
    project: str,
    ref: str,
    path: str,
    start_line: int = 1,
    max_lines: int = FILE_LINES_DEFAULT,
) -> Any:
    await require_project(ctx, project)
    await require_ref(ctx, project, ref, "ref")
    if path.startswith(("-", "/")) or ".." in PurePosixPath(path).parts:
        raise HubError("path_not_relative", path=path)
    if start_line < 1 or max_lines < 1:
        raise HubError("lines_range")
    lines = (await repos.show_file(ctx.store.git_root, project, ref, path)).splitlines()
    chunk = lines[start_line - 1 : start_line - 1 + max_lines]
    return {
        "ref": ref,
        "path": path,
        "total_lines": len(lines),
        "start_line": start_line,
        "text": "\n".join(chunk),
    }


async def show_diff(
    ctx: Context,
    project: str,
    ref: str,
    base: str,
    paths: list[str] | None = None,
    max_chars: int = DIFF_CHARS_DEFAULT,
) -> Any:
    await require_project(ctx, project)
    await require_ref(ctx, project, ref, "ref")
    await require_ref(ctx, project, base, "base")
    if max_chars < 1 or max_chars > DIFF_CHARS_MAX:
        raise HubError("diff_chars_range", limit=DIFF_CHARS_MAX)
    for path in paths or []:
        if path.startswith("-"):
            raise HubError("diff_path_invalid", path=path)
    stat, patch = await repos.diff(ctx.store.git_root, project, base, ref, paths or [])
    return {
        "ref": ref,
        "base": base,
        "stat": stat,
        "patch": patch[:max_chars],
        "truncated": len(patch) > max_chars,
    }


def check_watch_ids(ids: list[str]) -> None:
    if not ids:
        raise HubError("watch_ids_empty")


async def watch(ctx: Context, chat_id: str, ids: list[str]) -> Any:
    check_watch_ids(ids)
    await ctx.store.watches.watch(chat_id, ids)
    return {protocol.FIELD_WATCHING: await ctx.store.watching(chat_id)}


async def unwatch(ctx: Context, chat_id: str, ids: list[str]) -> Any:
    check_watch_ids(ids)
    await ctx.store.watches.unwatch(chat_id, ids)
    return {protocol.FIELD_WATCHING: await ctx.store.watching(chat_id)}


async def guide(ctx: Context) -> str:
    guide_file = f"{protocol.TOOL_GUIDE}.{ctx.tools_lang}.md"
    if ctx.content_dir is not None and (path := ctx.content_dir / guide_file).is_file():
        return path.read_text(encoding="utf-8")
    return task_template.architect_section()


ID = Param("id", "string", required=True)
TASK_PART_PARAMS = tuple(
    Param(name, "string", required=name in protocol.TASK_REQUIRED_PARTS) for name in protocol.TASK_PARTS
)
EPIC_TASK_ITEM: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        **{name: {"type": "string"} for name in protocol.TASK_PARTS},
        "model": {"type": "string"},
        "profile": {"type": "string"},
        "paths": {"type": "array", "items": {"type": "string"}},
        "depends_on": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["title", *protocol.TASK_REQUIRED_PARTS, "model", "paths"],
}

TOOLS: tuple[Tool, ...] = (
    Tool(
        protocol.TOOL_MODELS,
        (),
        models,
    ),
    Tool(
        protocol.TOOL_PROJECT_ADD,
        (Param("name", "string", required=True),),
        project_add,
    ),
    Tool(protocol.TOOL_PROJECTS, (), projects),
    Tool(
        protocol.TOOL_SUBMIT,
        (
            Param("project", "string", required=True),
            Param("model", "string", required=True),
            Param(protocol.FIELD_TITLE, "string"),
            *TASK_PART_PARAMS,
            Param("base_branch", "string"),
            Param("priority", "integer"),
            Param("profile", "string"),
            Param("purpose", "string"),
            Param("depends_on", "array"),
            Param("fallback", "string"),
            Param("compare_ref", "string"),
        ),
        submit,
        retired={protocol.FIELD_TASK: LEGACY_TASK_HINT},
    ),
    Tool(
        protocol.TOOL_EPIC_SUBMIT,
        (
            Param("project", "string", required=True),
            Param("base_branch", "string", required=True),
            Param(
                "tasks",
                "array",
                required=True,
                items=EPIC_TASK_ITEM,
            ),
            Param("replaces", "string"),
            Param("notes", "string"),
            Param("priority", "integer"),
        ),
        epic_submit,
    ),
    Tool(
        protocol.TOOL_EPIC,
        (Param("id", "string", required=True),),
        epic,
    ),
    Tool(
        protocol.TOOL_EPIC_RESUME,
        (Param("id", "string", required=True),),
        epic_resume,
    ),
    Tool(
        protocol.TOOL_EPIC_STOP,
        (Param("id", "string", required=True),),
        epic_stop,
    ),
    Tool(
        protocol.TOOL_EPIC_DELETE,
        (Param("id", "string", required=True),),
        epic_delete,
    ),
    Tool(
        protocol.TOOL_TEST,
        (
            Param("project", "string", required=True),
            Param("ref", "string"),
            Param("cmd", "string"),
            Param("args", "array"),
            Param("wait", "integer"),
            Param("depends_on", "array"),
            Param("fix_model", "string"),
        ),
        test,
    ),
    Tool(
        protocol.TOOL_TEST_LOG,
        (
            ID,
            Param("file", "string"),
        ),
        test_log,
    ),
    Tool(
        protocol.TOOL_ASK,
        (
            Param("project", "string"),
            Param("template", "string"),
            Param("fields", "object"),
            Param("model", "string"),
            Param("wait", "integer"),
            Param("id", "string"),
        ),
        ask,
    ),
    Tool(
        protocol.TOOL_LIST,
        (
            Param("statuses", "array"),
            Param("client", "string"),
            Param("limit", "integer"),
            Param("offset", "integer"),
        ),
        list_jobs,
    ),
    Tool(
        protocol.TOOL_STATUS,
        (ID,),
        status,
    ),
    Tool(
        protocol.TOOL_INBOX,
        (
            Param("job_id", "string"),
            Param("unread", "boolean"),
            Param("since", "integer"),
            Param("after", "string"),
            Param("before", "string"),
            Param("kinds", "array", items={"type": "string"}),
            Param("limit", "integer"),
        ),
        inbox,
    ),
    Tool(
        protocol.TOOL_ACK,
        (Param("upto", "integer", required=True),),
        ack,
    ),
    Tool(
        protocol.TOOL_ANSWER,
        (ID, Param("text", "string", required=True)),
        answer,
    ),
    Tool(
        protocol.TOOL_RESUME,
        (
            ID,
            Param("text", "string"),
            Param("model", "string"),
            Param("unlock", "array", items={"type": "string"}),
        ),
        resume,
    ),
    Tool(
        protocol.TOOL_STOP,
        (ID,),
        stop,
    ),
    Tool(
        protocol.TOOL_RELEASE,
        (ID,),
        release,
    ),
    Tool(
        protocol.TOOL_REVIEW,
        (
            ID,
            Param("verdict", "string", required=True),
            Param(
                "issues",
                "array",
                items={
                    "type": "object",
                    "properties": {
                        protocol.FIELD_TAG: {"type": "string"},
                        protocol.FIELD_NOTE: {"type": "string"},
                    },
                    "required": [protocol.FIELD_TAG, protocol.FIELD_NOTE],
                },
            ),
            Param("fix_commit", "string"),
            Param("tests", "string"),
        ),
        review,
    ),
    Tool(
        protocol.TOOL_REVIEWS,
        (
            Param("model", "string"),
            Param("since", "string"),
        ),
        reviews,
    ),
    Tool(
        protocol.TOOL_BRANCHES,
        (
            Param("project", "string", required=True),
            Param("prefix", "string"),
            Param("limit", "integer"),
        ),
        branches,
    ),
    Tool(
        protocol.TOOL_BASE,
        (
            Param("project", "string", required=True),
            Param("name", "string", required=True),
            Param("from_ref", "string", required=True),
        ),
        base,
    ),
    Tool(
        protocol.TOOL_FILE,
        (
            Param("project", "string", required=True),
            Param("ref", "string", required=True),
            Param("path", "string", required=True),
            Param("start_line", "integer"),
            Param("max_lines", "integer"),
        ),
        read_file,
    ),
    Tool(
        protocol.TOOL_DIFF,
        (
            Param("project", "string", required=True),
            Param("ref", "string", required=True),
            Param("base", "string", required=True),
            Param("paths", "array"),
            Param("max_chars", "integer"),
        ),
        show_diff,
    ),
    Tool(
        protocol.TOOL_WATCH,
        (
            Param("chat_id", "string", required=True),
            Param("ids", "array", required=True),
        ),
        watch,
    ),
    Tool(
        protocol.TOOL_UNWATCH,
        (
            Param("chat_id", "string", required=True),
            Param("ids", "array", required=True),
        ),
        unwatch,
    ),
)

GUIDE_TOOL = Tool(
    protocol.TOOL_GUIDE,
    (),
    guide,
)

TOOLS_BY_NAME = {tool.name: tool for tool in (*TOOLS, GUIDE_TOOL)}


def visible_tools(granted: tuple[str, ...] = ()) -> tuple[Tool, ...]:
    if not granted:
        return TOOLS
    return tuple(tool for tool in TOOLS_BY_NAME.values() if tool.name in set(granted))


TEXT_VALUES: dict[str, object] = {
    "test_wait_max": protocol.TEST_WAIT_MAX_S,
    "ask_wait_max": protocol.ASK_WAIT_MAX_S,
    "list_default": LIST_DEFAULT_LIMIT,
    "list_max": LIST_MAX_LIMIT,
    "inbox_default": INBOX_DEFAULT_LIMIT,
    "inbox_max": INBOX_MAX_LIMIT,
    "inbox_kinds": ", ".join(INBOX_KINDS),
    "branches_default": BRANCHES_LIMIT_DEFAULT,
    "branches_max": BRANCHES_LIMIT_MAX,
    "file_lines": FILE_LINES_DEFAULT,
    "diff_chars_default": DIFF_CHARS_DEFAULT,
    "diff_chars_max": DIFF_CHARS_MAX,
}


@cache
def tool_texts(lang: str) -> ToolTexts:
    return ToolTexts(load_catalog(lang), TEXT_VALUES)


def error_text(ctx: Context, key: str, **values: object) -> str:
    return tool_texts(ctx.tools_lang).error(key, **values)


RESOURCE_URIS: tuple[str, ...] = (protocol.RESOURCE_TASK_TEMPLATE, protocol.RESOURCE_USAGE)


def read_resource(uri: str, texts: ToolTexts) -> str:
    return (RESOURCES_DIR / texts.resource(uri)["file"]).read_text(encoding="utf-8")
