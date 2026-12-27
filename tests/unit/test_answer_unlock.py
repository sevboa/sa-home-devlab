from __future__ import annotations

import pytest
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_WRITE_FILE, ToolError
from sa_home_devlab.hub.repos import init_bare
from sa_home_devlab.hub.store import HubStore

CLIENT = "claude"
EXECUTOR = "worker-node"
MODEL = "test-model"
PROJECT = "demo"
BASE = "base/start"
QUESTION = "какой тест-файл править для задачи A?"
NOTE = "правь ветку аккуратно"
TEST_A = "tests/unit/test_a.py"
TEST_B = "tests/unit/test_b.py"
LOCKED_FILES = (TEST_A, TEST_B)
S = protocol


def plan():
    return [
        {
            "title": "задача A",
            "goal": "# тело A",
            "bounds": "b",
            "model": MODEL,
            "paths": ["src/m0.py", TEST_A],
            "depends_on": [],
        },
        {
            "title": "задача B",
            "goal": "# тело B",
            "bounds": "b",
            "model": MODEL,
            "paths": ["src/m1.py", TEST_B],
            "depends_on": [0],
        },
    ]


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await init_bare(hub_store.git_root, PROJECT)
    await hub_store.queue.projects.add_project(PROJECT)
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


async def git_input(store, content):
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        "git",
        "--git-dir",
        repo_of(store),
        "hash-object",
        "-w",
        "--stdin",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(content.encode())
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


async def mktree(store, entries):
    import asyncio

    proc = await asyncio.create_subprocess_exec(
        "git",
        "--git-dir",
        repo_of(store),
        "mktree",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(entries.encode())
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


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


async def answer_job(store):
    await store.epics.submit(CLIENT, PROJECT, BASE, plan(), notes=NOTE)
    job = await store.queue.dispatch.claim(EXECUTOR, [MODEL])
    assert job is not None
    await store.queue.post_from_executor(
        job.id, S.MSG_QUESTION, {S.PAYLOAD_TEXT: QUESTION}, executor=EXECUTOR
    )
    architects = [
        j
        for j in await store.queue.lookup.list_jobs(CLIENT)
        if j.params.get(S.PARAM_PROFILE) == S.PROFILE_ARCHITECT_ANSWER
    ]
    assert len(architects) == 1
    return architects[0]


async def resume_answer(store, arch, payload):
    await store.queue.post_from_client(CLIENT, arch.id, S.MSG_RESUME, payload)
    return await store.queue.lookup.get_job(arch.id)


async def locked_after_resume(store, arch, payload):
    resumed = await resume_answer(store, arch, payload)
    return resumed.params[S.PARAM_EPIC_LOCKED]


async def test_answer_job_locks_epic_test_files_by_list(store):
    arch = await answer_job(store)
    assert set(arch.params[S.PARAM_EPIC_LOCKED]) == set(LOCKED_FILES)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({S.PAYLOAD_UNLOCK: [TEST_A]}, {TEST_B}),
        ({S.PAYLOAD_UNLOCK: [TEST_B]}, {TEST_A}),
        ({S.PAYLOAD_UNLOCK: ["tests/unit/test_z.py"]}, set(LOCKED_FILES)),
        ({}, set(LOCKED_FILES)),
        ({S.PAYLOAD_TEXT: "замечание"}, set(LOCKED_FILES)),
    ],
)
async def test_resume_answer_changes_locked_list(store, payload, expected):
    arch = await answer_job(store)
    assert set(await locked_after_resume(store, arch, payload)) == expected


async def answer_spec_after_unlock(tmp_path, store):
    arch = await answer_job(store)
    resumed = await resume_answer(store, arch, {S.PAYLOAD_UNLOCK: [TEST_A]})
    spec = AgentSpec(locked_paths=tuple(resumed.params[S.PARAM_EPIC_LOCKED]))
    (tmp_path / TEST_B).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / TEST_B).write_text("прежний тест\n")
    return ToolBox(LocalSandbox(tmp_path), spec)


async def test_write_file_to_unlocked_path_passes(store, tmp_path):
    box = await answer_spec_after_unlock(tmp_path, store)
    await box.call(TOOL_WRITE_FILE, {"path": TEST_A, "content": "новый тест\n"})
    assert (tmp_path / TEST_A).read_text() == "новый тест\n"


async def test_write_file_to_closed_path_refused_with_unlock_hint(store, tmp_path):
    box = await answer_spec_after_unlock(tmp_path, store)
    with pytest.raises(ToolError, match="в unlock"):
        await box.call(TOOL_WRITE_FILE, {"path": TEST_B, "content": "новый тест\n"})
