from __future__ import annotations

import asyncio

import pytest
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub.repos import init_bare
from sa_home_devlab.hub.store import HubStore

S = protocol
CLIENT = "claude"
EXECUTOR = "worker"
MODEL = "test-model"
PROJECT = "demo"
BASE = "base/start"


def plan(count=3):
    return [
        {
            "title": f"шаг {i}",
            "goal": f"# шаг {i}",
            "bounds": "b",
            "model": MODEL,
            "paths": [f"src/m{i}.py", f"tests/unit/test_m{i}.py"],
            "depends_on": [i - 1] if i else [],
        }
        for i in range(count)
    ]


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await init_bare(hub_store.git_root, PROJECT)
    await hub_store.queue.projects.add(PROJECT)
    await git(
        hub_store,
        "update-ref",
        S.HEADS_REF_PREFIX + BASE,
        await commit(hub_store, None, "a.txt", "base"),
    )
    yield hub_store
    await hub_store.close()


def repo_of(store):
    return str(store.git_root / f"{PROJECT}{S.GIT_REPO_SUFFIX}")


async def git(store, *argv):
    result = await run(["git", "--git-dir", repo_of(store), *argv], timeout=60.0)
    assert result.returncode == 0, result.stderr_text
    return result.stdout_text.strip()


async def commit(store, parent, name, content):
    blob = await git_input(store, content)
    base_tree = await git(store, "rev-parse", f"{parent}^{{tree}}") if parent else None
    lines = []
    if base_tree:
        listing = await git(store, "ls-tree", base_tree)
        lines = [line for line in listing.splitlines() if not line.endswith("\t" + name)]
    lines.append(f"100644 blob {blob}\t{name}")
    tree = await mktree(store, "\n".join(lines) + "\n")
    args = ["-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", name]
    if parent:
        args += ["-p", parent]
    return await git(store, *args)


async def git_input(store, content):
    proc = await asyncio.create_subprocess_exec(
        "git", "--git-dir", repo_of(store), "hash-object", "-w", "--stdin",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(content.encode())
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


async def mktree(store, entries):
    proc = await asyncio.create_subprocess_exec(
        "git", "--git-dir", repo_of(store), "mktree",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(entries.encode())
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


async def executor_finishes(store, job_id, name="f.txt", parent=None, content="x"):
    job = await store.queue.lookup.get_job(job_id)
    parent = parent or await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, name, content)
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(job_id, S.MSG_DONE, {}, executor=EXECUTOR)
    return sha


async def claim(store):
    job = await store.queue.dispatch.claim(EXECUTOR, [MODEL])
    assert job is not None
    return job


async def fail(store):
    job = await claim(store)
    await store.queue.post_from_executor(job.id, S.MSG_FAILED, {}, executor=EXECUTOR)
    return job


async def submit(store, tasks=None):
    return await store.epics.submit(CLIENT, PROJECT, BASE, plan() if tasks is None else tasks)


async def claim_test_job(store):
    return await store.queue.dispatch.claim(EXECUTOR, [], [S.JOB_KIND_TEST])


def run_report(exit_code=0, failures=(), flaky=(), tail=""):
    return {
        S.PAYLOAD_EXIT_CODE: exit_code,
        S.PAYLOAD_DURATION_S: 1.0,
        S.PAYLOAD_SUMMARY: {
            S.SUMMARY_PASSED: 5,
            S.SUMMARY_FAILED: len(failures),
            S.SUMMARY_ERRORS: 0,
            S.SUMMARY_SKIPPED: 0,
        },
        S.PAYLOAD_FAILURES: list(failures),
        S.PAYLOAD_FLAKY: list(flaky),
        S.PAYLOAD_TAIL: tail,
    }


async def final_run_ends(store, **report):
    job = await claim_test_job(store)
    assert job is not None
    await store.queue.post_from_executor(
        job.id, S.MSG_TEST_DONE, run_report(**report), executor=EXECUTOR
    )
    return job
