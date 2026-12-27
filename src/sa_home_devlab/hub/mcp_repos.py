from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub import repos
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.mcp_core import Context, check_ref_name
from sa_home_devlab.hub.mcp_limits import (
    BRANCHES_LIMIT_DEFAULT,
    BRANCHES_LIMIT_MAX,
    DIFF_CHARS_DEFAULT,
    DIFF_CHARS_MAX,
    FILE_LINES_DEFAULT,
)
from sa_home_devlab.hub.queue_jobs import BRANCH_TAIL_RE

BASE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


async def project_add(ctx: Context, name: str) -> Any:
    await ctx.store.add_project(name)
    name = name.strip()
    return {"name": name, "git_path": f"{protocol.HTTP_GIT_PREFIX}{name}{protocol.GIT_REPO_SUFFIX}"}


async def projects(ctx: Context) -> Any:
    return await ctx.store.queue.projects.projects()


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
