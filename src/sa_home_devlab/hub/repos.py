from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import stat
import sys
from pathlib import Path

from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.refpolicy import ZERO_SHA
from sa_home_devlab.hub.tests_layout import in_tests_dir

log = logging.getLogger(__name__)

GIT_TIMEOUT_S = 60.0
FSCK_TIMEOUT_S = 900.0
HOOK_NAME = "pre-receive"
HOOK_MODULE = "sa_home_devlab.hub.refpolicy"
DEFAULT_BRANCH = "master"
TAGS_REF_PREFIX = "refs/tags/"
MAIN_BRANCHES = ("main", "master")
COMMITTER = "devlab-hub"
COMMITTER_EMAIL = "devlab-hub@localhost"
REPO_CONFIG = {
    "http.receivepack": "true",
    "receive.denyDeletes": "false",
    "receive.denyNonFastForwards": "false",
    "core.fsync": "objects,derived-metadata,reference",
}


def repo_path(git_root: Path, name: str) -> Path:
    return git_root / f"{name}{protocol.GIT_REPO_SUFFIX}"


def hook_script(python: str = sys.executable) -> str:
    return f"#!/bin/sh\nexec {shlex.quote(python)} -m {HOOK_MODULE}\n"


def install_hook(repo: Path, python: str = sys.executable) -> None:
    hook = repo / "hooks" / HOOK_NAME
    hook.write_text(hook_script(python))
    hook.chmod(hook.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def refresh_hooks(git_root: Path, python: str = sys.executable) -> list[str]:
    expected = hook_script(python)
    refreshed = []
    for repo in sorted(git_root.glob(f"*{protocol.GIT_REPO_SUFFIX}")):
        hook = repo / "hooks" / HOOK_NAME
        if not hook.exists() or hook.read_text() != expected:
            install_hook(repo, python)
            refreshed.append(repo.name)
    return refreshed


def _bare_repos(git_root: Path) -> list[Path]:
    if not git_root.is_dir():
        return []
    return [repo for repo in sorted(git_root.glob(f"*{protocol.GIT_REPO_SUFFIX}")) if repo.is_dir()]


async def ensure_repo_config(git_root: Path) -> list[str]:
    updated: list[str] = []
    for repo in await asyncio.to_thread(_bare_repos, git_root):
        changed = False
        for key, expected in REPO_CONFIG.items():
            current = await run(["git", "-C", str(repo), "config", "--get", key], timeout=GIT_TIMEOUT_S)
            if current.returncode != 0 or current.stdout_text.strip() != expected:
                await _git("-C", str(repo), "config", key, expected)
                changed = True
        if changed:
            updated.append(repo.name)
    return updated


def _low_priority_prefix() -> list[str]:
    prefix: list[str] = []
    ionice = shutil.which("ionice")
    if ionice is not None:
        prefix.extend([ionice, "-c3"])
    nice = shutil.which("nice")
    if nice is not None:
        prefix.extend([nice, "-n", "19"])
    return prefix


async def fsck_all(git_root: Path, *, timeout_s: float = FSCK_TIMEOUT_S) -> dict[str, str]:
    broken: dict[str, str] = {}
    prefix = _low_priority_prefix()
    for repo in await asyncio.to_thread(_bare_repos, git_root):
        try:
            result = await run(
                [*prefix, "git", "--git-dir", str(repo), "fsck", "--connectivity-only"],
                timeout=timeout_s,
            )
        except TimeoutError:
            log.warning("git fsck для %s превысил таймаут %.0f с — пропущен", repo.name, timeout_s)
            continue
        if result.returncode != 0:
            detail = (result.stderr_text or result.stdout_text).strip() or f"код {result.returncode}"
            broken[repo.name] = detail
    return broken


async def _git(*argv: str) -> None:
    result = await run(["git", *argv], timeout=GIT_TIMEOUT_S)
    if result.returncode != 0:
        raise HubError("git_failed", command=argv[0], detail=result.stderr_text or result.returncode)


async def init_bare(git_root: Path, name: str) -> Path:
    repo = repo_path(git_root, name)
    if repo.exists():
        raise HubError("repository_exists", name=repo.name)
    await asyncio.to_thread(git_root.mkdir, parents=True, exist_ok=True)
    await _git("init", "--bare", f"--initial-branch={DEFAULT_BRANCH}", str(repo))
    for key, value in REPO_CONFIG.items():
        await _git("-C", str(repo), "config", key, value)
    tree = await _out(
        [*_git_dir(git_root, name), "write-tree"],
        "write-tree",
    )
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": COMMITTER,
        "GIT_AUTHOR_EMAIL": COMMITTER_EMAIL,
        "GIT_COMMITTER_NAME": COMMITTER,
        "GIT_COMMITTER_EMAIL": COMMITTER_EMAIL,
    }
    sha = await _out(
        [*_git_dir(git_root, name), "commit-tree", tree, "-m", "init"],
        "commit-tree",
        env,
    )
    await _out(
        [*_git_dir(git_root, name), "update-ref", _ref(DEFAULT_BRANCH), sha, ZERO_SHA],
        "update-ref",
    )
    install_hook(repo)
    return repo


async def branch_exists(git_root: Path, project: str, branch: str) -> bool:
    repo = repo_path(git_root, project)
    if not repo.is_dir():
        return False
    ref = protocol.HEADS_REF_PREFIX + branch
    result = await run(
        ["git", "--git-dir", str(repo), "rev-parse", "--verify", "--quiet", ref],
        timeout=GIT_TIMEOUT_S,
    )
    return result.returncode == 0


async def ref_exists(git_root: Path, project: str, ref: str) -> bool:
    repo = repo_path(git_root, project)
    if not repo.is_dir() or ref.startswith("-"):
        return False
    result = await run(
        ["git", "--git-dir", str(repo), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        timeout=GIT_TIMEOUT_S,
    )
    return result.returncode == 0


def _git_dir(git_root: Path, project: str) -> list[str]:
    return ["git", "--git-dir", str(repo_path(git_root, project))]


def _ref(branch: str) -> str:
    return f"{protocol.HEADS_REF_PREFIX}{branch}"


async def _out(argv: list[str], what: str, env: dict[str, str] | None = None) -> str:
    result = await run(argv, timeout=GIT_TIMEOUT_S, env=env)
    if result.returncode != 0:
        raise HubError("git_failed", command=what, detail=result.stderr_text or result.stdout_text.strip())
    return result.stdout_text.strip()


async def _out_raw(argv: list[str], what: str) -> str:
    result = await run(argv, timeout=GIT_TIMEOUT_S)
    if result.returncode != 0:
        raise HubError("git_failed", command=what, detail=result.stderr_text.strip() or result.returncode)
    return result.stdout_text


async def rev(git_root: Path, project: str, branch: str) -> str:
    return await _out(
        [*_git_dir(git_root, project), "rev-parse", "--verify", _ref(branch)],
        "rev-parse",
    )


async def create_branch(git_root: Path, project: str, branch: str, start: str) -> str:
    sha = await rev(git_root, project, start)
    await _out(
        [*_git_dir(git_root, project), "update-ref", _ref(branch), sha, ZERO_SHA],
        "update-ref",
    )
    return sha


async def set_branch(git_root: Path, project: str, branch: str, sha: str) -> str:
    old = ""
    if await branch_exists(git_root, project, branch):
        old = await rev(git_root, project, branch)
    await _out([*_git_dir(git_root, project), "update-ref", _ref(branch), sha], "update-ref")
    return old


async def list_branches(git_root: Path, project: str) -> list[dict[str, str]]:
    repo = repo_path(git_root, project)
    if not repo.is_dir():
        return []
    out = await _out(
        [
            *_git_dir(git_root, project),
            "for-each-ref",
            "--sort=-committerdate",
            "--format=%(refname:short)%09%(committerdate:short)%09%(objectname:short)%09%(subject)",
            protocol.HEADS_REF_PREFIX,
        ],
        "for-each-ref",
    )
    branches = []
    for line in out.splitlines():
        name, date, sha, subject = (line.split("\t", 3) + ["", "", ""])[:4]
        branches.append({"branch": name, "date": date, "sha": sha, "subject": subject})
    return branches


def _version_key(name: str) -> tuple[tuple[int, ...], str]:
    return tuple(int(number) for number in re.findall(r"\d+", name)), name


async def upstream_refs(url: str) -> list[str]:
    out = await _out(["git", "ls-remote", "--heads", "--tags", url], "ls-remote")
    heads, tags = [], []
    for line in out.splitlines():
        ref = line.split("\t", 1)[-1]
        if ref.endswith("^{}"):
            continue
        if ref.startswith(protocol.HEADS_REF_PREFIX):
            heads.append(ref[len(protocol.HEADS_REF_PREFIX) :])
        elif ref.startswith(TAGS_REF_PREFIX):
            tags.append(ref[len(TAGS_REF_PREFIX) :])
    main_heads = [head for head in MAIN_BRANCHES if head in heads]
    other_heads = sorted(head for head in heads if head not in MAIN_BRANCHES)
    return main_heads + sorted(tags, key=_version_key, reverse=True) + other_heads


async def show_file(git_root: Path, project: str, ref: str, path: str) -> str:
    return await _out_raw(
        [*_git_dir(git_root, project), "show", f"{ref}:{path}"],
        f"show {ref}:{path}",
    )


async def diff(git_root: Path, project: str, base: str, ref: str, paths: list[str]) -> tuple[str, str]:
    span = f"{base}...{ref}"
    tail = ["--", *paths] if paths else []
    stat = await _out_raw([*_git_dir(git_root, project), "diff", "--stat", span, *tail], "diff")
    patch = await _out_raw([*_git_dir(git_root, project), "diff", span, *tail], "diff")
    return stat, patch


async def changed_files(git_root: Path, project: str, commit: str) -> list[str]:
    out = await _out(
        [*_git_dir(git_root, project), "diff", "--name-only", f"{commit}^1", commit],
        "diff",
    )
    return out.splitlines()


async def fetch_upstream(git_root: Path, project: str, url: str, ref: str) -> str:
    await _out(
        [*_git_dir(git_root, project), "fetch", "--no-tags", "--quiet", url, ref],
        "fetch",
    )
    return await _out(
        [*_git_dir(git_root, project), "rev-parse", "--verify", "FETCH_HEAD^{commit}"],
        "rev-parse",
    )


async def delete_branch(git_root: Path, project: str, branch: str) -> None:
    await run(
        [*_git_dir(git_root, project), "update-ref", "-d", _ref(branch)],
        timeout=GIT_TIMEOUT_S,
    )


async def tests_listing(git_root: Path, project: str, branch: str) -> list[str]:
    out = await _out(
        [*_git_dir(git_root, project), "ls-tree", "-r", "--name-only", _ref(branch)],
        "ls-tree",
    )
    return [path for path in out.splitlines() if in_tests_dir(path)]


async def is_ancestor(git_root: Path, project: str, older: str, newer: str) -> bool:
    result = await run(
        [*_git_dir(git_root, project), "merge-base", "--is-ancestor", older, newer],
        timeout=GIT_TIMEOUT_S,
    )
    return result.returncode == 0


async def merge_branch(
    git_root: Path, project: str, target: str, source: str, message: str
) -> str:
    old = await rev(git_root, project, target)
    new = await rev(git_root, project, source)
    if old == new or await is_ancestor(git_root, project, new, old):
        return old
    if not await is_ancestor(git_root, project, old, new):
        tree_run = await run(
            [*_git_dir(git_root, project), "merge-tree", "--write-tree", old, new],
            timeout=GIT_TIMEOUT_S,
        )
        if tree_run.returncode != 0:
            raise HubError("merge_conflict", source=source, target=target)
        tree = tree_run.stdout_text.splitlines()[0]
        env = {
            **os.environ,
            "GIT_AUTHOR_NAME": COMMITTER,
            "GIT_AUTHOR_EMAIL": COMMITTER_EMAIL,
            "GIT_COMMITTER_NAME": COMMITTER,
            "GIT_COMMITTER_EMAIL": COMMITTER_EMAIL,
        }
        new = await _out(
            [
                *_git_dir(git_root, project),
                "commit-tree",
                tree,
                "-p",
                old,
                "-p",
                new,
                "-m",
                message,
            ],
            "commit-tree",
            env,
        )
    await _out(
        [*_git_dir(git_root, project), "update-ref", _ref(target), new, old],
        "update-ref",
    )
    return new


async def list_wip_branches(git_root: Path, project: str) -> list[str]:
    repo = repo_path(git_root, project)
    if not repo.is_dir():
        return []
    result = await run(
        [
            "git",
            "--git-dir",
            str(repo),
            "for-each-ref",
            "--format=%(refname:short)",
            f"{protocol.HEADS_REF_PREFIX}{protocol.WIP_BRANCH_PREFIX}",
        ],
        timeout=GIT_TIMEOUT_S,
    )
    if result.returncode != 0:
        return []
    branches = []
    for line in result.stdout_text.splitlines():
        branch = line.strip()
        if branch.startswith(protocol.WIP_BRANCH_PREFIX):
            branches.append(branch[len(protocol.WIP_BRANCH_PREFIX) :])
    return branches
