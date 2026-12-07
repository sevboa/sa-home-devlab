from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.hub import repos
from sa_home_devlab.hub.epic_plan import (
    PlanTask,
    check_plan,
    later_test_files,
    neighbors_note,
    parse_red_tests,
    red_tests_note,
)
from sa_home_devlab.hub.epic_plan import (
    tester_locked_files as locked_files,
)
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_parts import (
    check_files_of,
    compose_task,
    part_reasons,
    title_of,
    title_reasons,
)
from sa_home_devlab.utils.process import run

S = protocol
CLIENT = "claude"
OTHER = "other"
EXECUTOR = "worker"
MODEL = "qwen"
PROJECT = "demo"
BASE = "base/start"
PARTS = {"goal": "g", "bounds": "b"}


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
    from sa_home_devlab.hub.repos import init_bare
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await init_bare(hub_store.git_root, PROJECT)
    await hub_store.queue.add_project(PROJECT)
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
    result = await run(["git", "--git-dir", repo_of(store), *argv])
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
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        "git", "--git-dir", repo_of(store), "hash-object", "-w", "--stdin",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(content.encode())
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


async def mktree(store, entries):
    import asyncio
    proc = await asyncio.create_subprocess_exec(
        "git", "--git-dir", repo_of(store), "mktree",
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(entries.encode())
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


async def executor_finishes(store, job_id, name="f.txt", parent=None, content="x"):
    job = await store.queue.get_job(job_id)
    parent = parent or await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, name, content)
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(job_id, S.MSG_DONE, {}, executor=EXECUTOR)
    return sha


async def claim(store):
    job = await store.queue.claim(EXECUTOR, [MODEL])
    assert job is not None
    return job


async def fail(store):
    job = await claim(store)
    await store.queue.post_from_executor(job.id, S.MSG_FAILED, {}, executor=EXECUTOR)
    return job


async def submit(store, tasks=None):
    return await store.epics.submit(CLIENT, PROJECT, BASE, plan() if tasks is None else tasks)


async def test_submit_creates_branch_and_only_first_job(store):
    view = await submit(store)
    branch = view["branch"]
    assert branch == S.EPIC_BRANCH_PREFIX + view["id"]
    assert await git(store, "rev-parse", S.HEADS_REF_PREFIX + branch) == await git(
        store, "rev-parse", S.HEADS_REF_PREFIX + BASE
    )
    jobs = await store.queue.list_jobs(CLIENT)
    assert len(jobs) == 1
    assert jobs[0].base_branch == branch
    assert jobs[0].params[S.PARAM_EPIC] == view["id"]
    assert jobs[0].params[S.PARAM_PATHS] == ["src/m0.py", "tests/unit/test_m0.py"]
    assert [t["job_id"] for t in view["tasks"]] == [jobs[0].id, None, None]
    assert view["current"] == 0


async def test_tasks_run_strictly_in_order_and_done_merges_into_epic_branch(store):
    view = await submit(store)
    epic_id = view["id"]
    heads = []
    for i in range(3):
        job = await claim(store)
        assert job.params[S.PARAM_EPIC_INDEX] == i
        assert await store.queue.claim(EXECUTOR, [MODEL]) is None
        heads.append(await executor_finishes(store, job.id, name=f"f{i}.txt"))
        now = await store.epics.view(CLIENT, epic_id)
        assert now["tasks"][i]["outcome"] == "done"
        assert now["tasks"][i]["commit"] == heads[-1]
        assert now["tasks"][i]["marked"]
        assert await git(store, "rev-parse", S.HEADS_REF_PREFIX + view["branch"]) == heads[-1]
    final = await store.epics.view(CLIENT, epic_id)
    assert final["status"] == S.EPIC_DONE
    assert final["current"] is None
    assert final["finished"]
    names = (
        await git(store, "ls-tree", "--name-only", S.HEADS_REF_PREFIX + view["branch"])
    ).split()
    assert names == ["a.txt", "f0.txt", "f1.txt", "f2.txt"]


async def test_second_task_starts_from_new_head(store):
    view = await submit(store)
    first = await claim(store)
    sha = await executor_finishes(store, first.id)
    second = await claim(store)
    assert second.base_branch == view["branch"]
    assert await git(store, "rev-parse", S.HEADS_REF_PREFIX + second.base_branch) == sha


async def test_diverged_agent_branch_gets_merge_commit(store):
    view = await submit(store, plan(1))
    job = await claim(store)
    base = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    side = await commit(store, base, "side.txt", "s")
    await git(store, "update-ref", S.HEADS_REF_PREFIX + view["branch"], side)
    await executor_finishes(store, job.id, name="mine.txt", parent=base)
    head = await git(store, "rev-parse", S.HEADS_REF_PREFIX + view["branch"])
    assert len((await git(store, "rev-list", "--parents", "-n1", head)).split()) == 3
    names = (await git(store, "ls-tree", "--name-only", head)).split()
    assert names == ["a.txt", "mine.txt", "side.txt"]


async def test_conflicting_merge_waits_for_owner(store):
    view = await submit(store, plan(2))
    job = await claim(store)
    base = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    await git(
        store,
        "update-ref",
        S.HEADS_REF_PREFIX + view["branch"],
        await commit(store, base, "a.txt", "left"),
    )
    await executor_finishes(store, job.id, name="a.txt", parent=base, content="right")
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert "слить" in now["question"]
    assert now["tasks"][1]["job_id"] is None


async def test_first_failure_retries_second_stops_epic(store):
    view = await submit(store)
    first = await fail(store)
    again = await store.queue.get_job(first.id)
    assert again.status == S.STATUS_QUEUED
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_RUNNING
    assert now["tasks"][0]["failures"] == 1
    await fail(store)
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert now["tasks"][0]["outcome"] == "failed"
    assert now["tasks"][0]["failures"] == 2
    assert now["tasks"][1]["job_id"] is None
    assert await store.queue.claim(EXECUTOR, [MODEL]) is None
    inbox = await store.queue.inbox(CLIENT)
    waiting = [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]
    assert len(waiting) == 1
    assert view["id"] in waiting[0].payload[S.PARAM_EPIC]
    assert waiting[0].payload[S.PAYLOAD_TEXT] == now["question"]
    assert f"Эпик {view['id']}, задача 0 (" in now["question"]


async def test_owner_resume_after_wait_continues_epic(store):
    view = await submit(store, plan(2))
    await fail(store)
    job = await fail(store)
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_RESUME, {})
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_RUNNING
    assert now["question"] == ""
    assert now["tasks"][0]["failures"] == 0
    claimed = await claim(store)
    assert claimed.id == job.id
    await executor_finishes(store, job.id)
    after = await store.epics.view(CLIENT, view["id"])
    assert after["tasks"][1]["job_id"] is not None


async def test_stopped_job_waits_for_owner(store):
    view = await submit(store)
    job = await claim(store)
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_STOP, {})
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert now["tasks"][0]["outcome"] == "stopped"
    assert now["tasks"][1]["job_id"] is None


async def test_resume_all_continues_from_last_mark_after_restart(store):
    view = await submit(store)
    first = await claim(store)
    store.queue.observers.clear()
    sha = await executor_finishes(store, first.id)
    mid = await store.epics.view(CLIENT, view["id"])
    assert mid["tasks"][0]["outcome"] == ""
    store.queue.observers.append(store.epics.sync)
    await store.epics.resume_all()
    now = await store.epics.view(CLIENT, view["id"])
    assert now["tasks"][0]["commit"] == sha
    assert now["tasks"][1]["job_id"] is not None
    await store.epics.resume_all()
    again = await store.epics.view(CLIENT, view["id"])
    assert again == now
    assert len(await store.queue.list_jobs(CLIENT)) == 2


async def test_stop_stops_current_job_and_blocks_progress(store):
    view = await submit(store)
    job = await claim(store)
    result = await store.epics.stop(view["id"])
    assert result == {"id": view["id"], "status": S.EPIC_STOPPED}
    assert (await store.queue.get_job(job.id)).status == S.STATUS_STOPPED
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_STOPPED
    assert now["tasks"][1]["job_id"] is None
    await store.epics.resume_all()
    assert (await store.epics.view(CLIENT, view["id"]))["status"] == S.EPIC_STOPPED
    assert await store.epics.active_summaries() == []


async def test_resume_returns_stopped_job_to_queue_and_epic_runs(store):
    view = await submit(store, plan(2))
    job = await claim(store)
    await store.epics.stop(view["id"])
    result = await store.epics.resume(view["id"])
    assert result["status"] == S.EPIC_RUNNING
    assert (await store.queue.get_job(job.id)).status == S.STATUS_QUEUED
    claimed = await claim(store)
    assert claimed.id == job.id
    await executor_finishes(store, job.id)
    after = await store.epics.view(CLIENT, view["id"])
    assert after["tasks"][1]["job_id"] is not None


async def test_resume_after_wait_resets_failures_and_requeues(store):
    view = await submit(store, plan(2))
    await fail(store)
    job = await fail(store)
    assert (await store.epics.view(CLIENT, view["id"]))["status"] == S.EPIC_WAITING_OWNER
    await store.epics.resume(view["id"])
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_RUNNING
    assert now["tasks"][0]["failures"] == 0
    assert (await store.queue.get_job(job.id)).status == S.STATUS_QUEUED


async def test_finished_epic_cannot_be_resumed_or_stopped(store):
    view = await submit(store, plan(1))
    job = await claim(store)
    await executor_finishes(store, job.id)
    for action in (store.epics.resume, store.epics.stop):
        with pytest.raises(HubError, match="завершён"):
            await action(view["id"])


async def test_rerun_of_done_task_merges_new_result_into_epic_branch(store):
    view = await submit(store, plan(1))
    job = await claim(store)
    first = await executor_finishes(store, job.id, name="one.txt")
    assert (await store.epics.view(CLIENT, view["id"]))["status"] == S.EPIC_DONE
    await store.queue.post_from_client(CLIENT, job.id, S.MSG_RESUME, {}, observe=False)
    again = await claim(store)
    assert again.id == job.id
    second = await executor_finishes(store, job.id, name="two.txt", parent=first)
    head = await git(store, "rev-parse", S.HEADS_REF_PREFIX + view["branch"])
    assert head == second
    now = await store.epics.view(CLIENT, view["id"])
    assert now["status"] == S.EPIC_DONE
    assert now["tasks"][0]["commit"] == second


async def test_active_summaries_and_task_totals(store):
    view = await submit(store, plan(3))
    job = await claim(store)
    await executor_finishes(store, job.id)
    [summary] = await store.epics.active_summaries()
    assert summary["id"] == view["id"]
    assert summary["title"] == "шаг 0"
    assert (summary["done"], summary["total"]) == (1, 3)
    assert summary["current_title"] == "шаг 1"
    assert summary["status"] == S.EPIC_RUNNING
    assert await store.epics.task_totals([view["id"], "zzzzzz"]) == {view["id"]: 3}
    assert await store.epics.task_totals([]) == {}


async def test_owner_jobs_carry_epics_and_epic_total(store):
    view = await submit(store, plan(2))
    await claim(store)
    from sa_home_devlab.hub.service import HubService

    class FakeNodes:
        async def addresses(self):
            return {}

    service = HubService(store, FakeNodes())
    reply = await service.run_command(S.ACTION_OWNER_JOBS, {})
    assert [e["id"] for e in reply[S.FIELD_EPICS]] == [view["id"]]
    assert reply[S.FIELD_JOBS][0][S.FIELD_EPIC_TOTAL] == 2


async def test_owner_epic_post_resume_and_stop(store):
    view = await submit(store)
    await claim(store)
    from sa_home_devlab.hub.service import HubService

    class FakeNodes:
        async def addresses(self):
            return {}

    service = HubService(store, FakeNodes())
    stopped = await service.run_command(
        S.ACTION_OWNER_EPIC_POST, {"id": view["id"], "kind": S.MSG_STOP}
    )
    assert stopped["status"] == S.EPIC_STOPPED
    resumed = await service.run_command(
        S.ACTION_OWNER_EPIC_POST, {"id": view["id"], "kind": S.MSG_RESUME}
    )
    assert resumed["status"] == S.EPIC_RUNNING
    with pytest.raises(HubError):
        await service.run_command(
            S.ACTION_OWNER_EPIC_POST, {"id": view["id"], "kind": S.MSG_ANSWER}
        )
    with pytest.raises(HubError):
        await service.run_command(S.ACTION_OWNER_EPIC_POST, {"id": "zzzzzz", "kind": S.MSG_STOP})


async def test_mcp_epic_tools_respect_owner_and_status_shows_live(store):
    from sa_home_devlab.hub import mcp_tools

    view = await submit(store)
    job = await claim(store)
    await store.queue.note_live(
        {job.id: {S.FIELD_CONTEXT_TOKENS: 46000, S.FIELD_CONTEXT_LIMIT: 118000, S.FIELD_FOLDS: 2}}
    )
    status = await mcp_tools.status(mcp_tools.Context(store, CLIENT), job.id)
    assert status[S.FIELD_CONTEXT_TOKENS] == 46000
    assert status[S.FIELD_FOLDS] == 2
    with pytest.raises(HubError, match="нет"):
        await mcp_tools.epic_stop(mcp_tools.Context(store, OTHER), view["id"])
    result = await mcp_tools.epic_stop(mcp_tools.Context(store, CLIENT), view["id"])
    assert result["status"] == S.EPIC_STOPPED
    result = await mcp_tools.epic_resume(mcp_tools.Context(store, CLIENT), view["id"])
    assert result["status"] == S.EPIC_RUNNING


async def test_epic_is_visible_only_to_its_client(store):
    view = await submit(store)
    with pytest.raises(HubError, match="нет"):
        await store.epics.view(OTHER, view["id"])
    with pytest.raises(HubError, match="нет"):
        await store.epics.view(CLIENT, "zzzzzz")


async def test_bad_plan_is_refused_with_reasons_and_creates_nothing(store):
    bad = plan(2)
    bad[0]["paths"] = []
    bad[1]["depends_on"] = [1]
    with pytest.raises(HubError) as info:
        await submit(store, bad)
    assert "paths пуст" in str(info.value)
    assert "цикл" in str(info.value)
    assert await store.queue.list_jobs(CLIENT) == []


async def test_existing_test_basename_in_base_is_refused(store):
    base = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    tests_tree = await mktree(store, f"100644 blob {await git_input(store, 'x')}\ttest_m0.py\n")
    root = await mktree(
        store,
        f"100644 blob {await git_input(store, 'x')}\ta.txt\n040000 tree {tests_tree}\ttests\n",
    )
    sha = await git(
        store,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@t",
        "commit-tree",
        root,
        "-p",
        base,
        "-m",
        "t",
    )
    await git(store, "update-ref", S.HEADS_REF_PREFIX + BASE, sha)
    with pytest.raises(HubError, match="уже есть в базе"):
        await submit(store, plan(1))


@pytest.mark.parametrize(
    ("tasks", "fragment"),
    [
        ([], "без задач"),
        (["x"], "ожидался объект"),
        ([{**PARTS, "title": "t", "model": "m", "paths": ["a"], "bogus": 1}], "неизвестные"),
        ([{"title": "t", "task": "x", "model": "m", "paths": ["a"]}], "task больше не"),
        ([{"title": "t", "goal": "", "bounds": "b", "model": "m", "paths": ["a"]}], "поле goal"),
        ([{"title": "t", "goal": "g", "model": "m", "paths": ["a"]}], "поле bounds"),
        ([{**PARTS, "title": "t", "example": 1, "model": "m", "paths": ["a"]}], "example — строка"),
        ([{**PARTS, "title": "", "model": "m", "paths": ["a"]}], "нужны title"),
        ([{**PARTS, "title": "t", "model": "m", "paths": "a"}], "список строк"),
        (
            [{**PARTS, "title": "t", "model": "m", "paths": ["a"], "depends_on": ["0"]}],
            "индексов",
        ),
    ],
)
async def test_malformed_tasks_are_refused(store, tasks, fragment):
    with pytest.raises(HubError, match=fragment):
        await submit(store, tasks)


async def test_unknown_base_branch_is_refused(store):
    with pytest.raises(HubError, match="нет ветки"):
        await store.epics.submit(CLIENT, PROJECT, "base/nope", plan(1))
    with pytest.raises(HubError, match="базовая ветка"):
        await store.epics.submit(CLIENT, PROJECT, "master", plan(1))


async def test_jobs_get_later_test_files_to_skip_and_tester_files_locked(store):
    tasks = plan()
    tasks[0]["profile"] = S.PROFILE_TESTER
    tasks[2]["profile"] = S.PROFILE_TESTER
    view = await submit(store, tasks)
    seen = []
    for i in range(3):
        job = await claim(store)
        seen.append(
            (job.params[S.PARAM_EPIC_SKIP_TESTS], job.params[S.PARAM_EPIC_LOCKED])
        )
        await executor_finishes(store, job.id, name=f"f{i}.txt")
    assert seen == [
        (["tests/unit/test_m1.py", "tests/unit/test_m2.py"], []),
        (["tests/unit/test_m2.py"], ["src/m0.py", "tests/unit/test_m0.py"]),
        ([], []),
    ]
    assert view["tasks"][0]["profile"] == S.PROFILE_TESTER


async def test_pairs_tester_dev_already_served_tester_not_skipped(store):
    tasks = plan(4)
    tasks[0]["profile"] = S.PROFILE_TESTER
    tasks[2]["profile"] = S.PROFILE_TESTER
    tasks[2]["depends_on"] = []
    await submit(store, tasks)
    seen = []
    for i in range(4):
        job = await claim(store)
        seen.append((job.params[S.PARAM_EPIC_SKIP_TESTS], job.params[S.PARAM_EPIC_LOCKED]))
        await executor_finishes(store, job.id, name=f"f{i}.txt")
    assert seen == [
        (["tests/unit/test_m1.py", "tests/unit/test_m2.py", "tests/unit/test_m3.py"], []),
        (
            ["tests/unit/test_m2.py", "tests/unit/test_m3.py"],
            ["src/m0.py", "tests/unit/test_m0.py"],
        ),
        (["tests/unit/test_m3.py"], []),
        ([], ["src/m0.py", "tests/unit/test_m0.py", "src/m2.py", "tests/unit/test_m2.py"]),
    ]


async def test_job_outside_epic_has_no_skip_or_locked(store):
    job = await store.queue.submit(CLIENT, PROJECT, MODEL, "задача", base_branch=BASE)
    assert S.PARAM_EPIC_SKIP_TESTS not in job.params
    assert S.PARAM_EPIC_LOCKED not in job.params


async def finish_tester(store, job_id, tests):
    items = "".join(f"\n- {test}" for test in tests)
    summary = "готово\n\n" + S.RED_TESTS_MARKER + items
    job = await store.queue.get_job(job_id)
    parent = await git(store, "rev-parse", S.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, f"{job_id}.txt", "x")
    await git(store, "update-ref", S.HEADS_REF_PREFIX + S.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(
        job_id, S.MSG_DONE, {S.PAYLOAD_SUMMARY: summary}, executor=EXECUTOR
    )


async def test_developer_after_tester_gets_red_tests_of_tester(store):
    tasks = plan(2)
    tasks[0]["profile"] = S.PROFILE_TESTER
    await submit(store, tasks)
    first = await claim(store)
    assert first.params[S.PARAM_EPIC_RED_TESTS] == []
    await finish_tester(
        store, first.id, ["tests/unit/test_m0.py::test_a", "tests/unit/test_m0.py::test_b"]
    )
    second = await claim(store)
    expected = ["tests/unit/test_m0.py::test_a", "tests/unit/test_m0.py::test_b"]
    assert second.params[S.PARAM_EPIC_RED_TESTS] == expected
    assert "tests/unit/test_m0.py::test_b" in second.task


async def test_developer_gets_red_tests_only_of_testers_it_depends_on(store):
    tasks = plan(3)
    tasks[0]["profile"] = S.PROFILE_TESTER
    tasks[1]["profile"] = S.PROFILE_TESTER
    tasks[1]["depends_on"] = []
    tasks[2]["depends_on"] = [1]
    await submit(store, tasks)
    for test in ("tests/unit/test_m0.py::test_a", "tests/unit/test_m1.py::test_b"):
        tester = await claim(store)
        await finish_tester(store, tester.id, [test])
    developer = await claim(store)
    assert developer.params[S.PARAM_EPIC_RED_TESTS] == ["tests/unit/test_m1.py::test_b"]
    assert "test_m0.py" not in developer.task


async def test_delete_stops_live_job_and_removes_epic_and_branch(store):
    from sa_home_devlab.hub import mcp_tools, repos

    view = await submit(store)
    job = await claim(store)
    with pytest.raises(HubError, match="нет"):
        await mcp_tools.epic_delete(mcp_tools.Context(store, OTHER), view["id"])
    result = await mcp_tools.epic_delete(mcp_tools.Context(store, CLIENT), view["id"])
    assert result == {S.FIELD_ID: view["id"], S.FIELD_STATUS: S.EPIC_DELETED}
    assert (await store.queue.get_job(job.id)).status == S.STATUS_STOPPED
    assert not await repos.branch_exists(store.git_root, PROJECT, view["branch"])
    with pytest.raises(HubError, match="нет"):
        await store.epics.view(CLIENT, view["id"])
    await store.queue.post_from_executor(job.id, S.MSG_STOPPED, {}, executor=EXECUTOR)
    assert await store.queue.claim(EXECUTOR, [MODEL]) is None


async def test_submit_with_replaces_deletes_old_epic_only_after_new_one_is_accepted(store):
    from sa_home_devlab.hub import mcp_tools

    old = await submit(store)
    ctx = mcp_tools.Context(store, CLIENT)
    with pytest.raises(HubError, match="план отклонён"):
        await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(1) * 2, replaces=old["id"])
    assert (await store.epics.view(CLIENT, old["id"]))["id"] == old["id"]
    new = (await mcp_tools.epic_submit(ctx, PROJECT, BASE, plan(2), replaces=old["id"]))["epic"]
    assert new["id"] != old["id"]
    with pytest.raises(HubError, match="нет"):
        await store.epics.view(CLIENT, old["id"])
    assert not await repos.branch_exists(store.git_root, PROJECT, old["branch"])


def test_plan_task_dataclass():
    task = PlanTask(title="t", task="body", model="m", paths=("a.py", "b.py"), depends_on=(0, 1))
    assert task.title == "t"
    assert task.task == "body"
    assert task.model == "m"
    assert task.profile == protocol.DEFAULT_PROFILE
    assert task.paths == ("a.py", "b.py")
    assert task.depends_on == (0, 1)


def test_plan_task_defaults():
    task = PlanTask(title="t", task="body", model="m")
    assert task.profile == protocol.DEFAULT_PROFILE
    assert task.paths == ()
    assert task.depends_on == ()


def test_check_plan_empty():
    assert check_plan([]) == []


def test_check_plan_valid():
    tasks = [
        PlanTask(title="a", task="x" * 100, model="m", paths=("src/a.py",)),
        PlanTask(title="b", task="y" * 100, model="m", paths=("src/b.py",), depends_on=(0,)),
    ]
    assert check_plan(tasks) == []


def test_check_plan_empty_paths():
    tasks = [PlanTask(title="a", task="x", model="m", paths=())]
    reasons = check_plan(tasks)
    assert any("paths пуст" in r for r in reasons)


def test_check_plan_cycle():
    tasks = [
        PlanTask(title="a", task="x", model="m", paths=("a.py",), depends_on=(1,)),
        PlanTask(title="b", task="y", model="m", paths=("b.py",), depends_on=(0,)),
    ]
    reasons = check_plan(tasks)
    assert any("цикл" in r for r in reasons)


def test_check_plan_forward_ref():
    tasks = [
        PlanTask(title="a", task="x", model="m", paths=("a.py",), depends_on=(1,)),
        PlanTask(title="b", task="y", model="m", paths=("b.py",)),
    ]
    reasons = check_plan(tasks)
    assert any("вперёд" in r for r in reasons)


def test_check_plan_missing_dep():
    tasks = [PlanTask(title="a", task="x", model="m", paths=("a.py",), depends_on=(5,))]
    reasons = check_plan(tasks)
    assert any("нет в плане" in r for r in reasons)


def test_check_plan_too_long():
    tasks = [PlanTask(title="a", task="x" * 2000, model="m", paths=("a.py",))]
    reasons = check_plan(tasks)
    assert any("знаков" in r for r in reasons)


def test_later_test_files_basic():
    tasks = [
        PlanTask(title="a", task="x", model="m", paths=("src/a.py", "tests/unit/test_a.py")),
        PlanTask(title="b", task="y", model="m", paths=("src/b.py", "tests/unit/test_b.py")),
        PlanTask(title="c", task="z", model="m", paths=("src/c.py", "tests/unit/test_c.py")),
    ]
    result = later_test_files(tasks, 0)
    assert "tests/unit/test_b.py" in result
    assert "tests/unit/test_c.py" in result
    assert "tests/unit/test_a.py" not in result


def test_later_test_files_with_tester():
    tasks = [
        PlanTask(title="a", task="x", model="m", paths=("src/a.py",), profile=protocol.PROFILE_TESTER),
        PlanTask(title="b", task="y", model="m", paths=("src/b.py",)),
    ]
    result = later_test_files(tasks, 1)
    assert result == []


def test_tester_locked_files_basic():
    tasks = [
        PlanTask(title="a", task="x", model="m", paths=("src/a.py",), profile=protocol.PROFILE_TESTER),
        PlanTask(title="b", task="y", model="m", paths=("src/b.py",)),
    ]
    result = locked_files(tasks, 1)
    assert result == ["src/a.py"]


def test_tester_locked_files_tester_task():
    tasks = [
        PlanTask(title="a", task="x", model="m", paths=("src/a.py",), profile=protocol.PROFILE_TESTER),
    ]
    result = locked_files(tasks, 0)
    assert result == []


def test_parse_red_tests_with_marker():
    text = "готово\n\n" + protocol.RED_TESTS_MARKER + "\n- tests/unit/test_a.py::test_x\n- tests/unit/test_b.py::test_y"
    result = parse_red_tests(text)
    assert result == ["tests/unit/test_a.py::test_x", "tests/unit/test_b.py::test_y"]


def test_parse_red_tests_without_marker():
    assert parse_red_tests("обычный текст") == []


def test_red_tests_note_empty():
    assert red_tests_note([]) == ""


def test_red_tests_note_with_tests():
    tests = ["tests/unit/test_a.py::test_x"]
    note = red_tests_note(tests)
    assert "test_a.py" in note
    assert protocol.RED_TESTS_ITEM in note


def test_neighbors_note_single():
    tasks = [PlanTask(title="a", task="x", model="m", paths=("a.py",))]
    assert neighbors_note(tasks, 0) == ""


def test_neighbors_note_multiple():
    tasks = [
        PlanTask(title="a", task="## Цель\nпервая", model="m", paths=("a.py",)),
        PlanTask(title="b", task="## Цель\nвторая", model="m", paths=("b.py",)),
    ]
    note = neighbors_note(tasks, 0)
    assert "задача 1" in note
    assert "вторая" in note


def test_compose_task_basic():
    item = {"goal": "цель", "bounds": "границы"}
    result = compose_task(item, title="заголовок")
    assert "заголовок" in result
    assert "цель" in result
    assert "границы" in result


def test_compose_task_without_title():
    item = {"goal": "цель", "bounds": "границы"}
    result = compose_task(item)
    assert not result.startswith("# ")
    assert "цель" in result


def test_part_reasons_valid():
    item = {"goal": "цель", "bounds": "границы"}
    assert part_reasons(item) == []


def test_part_reasons_missing_goal():
    item = {"bounds": "границы"}
    reasons = part_reasons(item)
    assert any("goal" in r for r in reasons)


def test_part_reasons_legacy_task():
    item = {"task": "старый", "goal": "цель", "bounds": "границы"}
    reasons = part_reasons(item)
    assert any("task больше не" in r for r in reasons)


def test_title_of_with_prefix():
    assert title_of("# заголовок\nтело") == "заголовок"


def test_title_of_without_prefix():
    assert title_of("обычный текст") == ""


def test_title_reasons_valid():
    assert title_reasons("заголовок") == []


def test_title_reasons_non_string():
    reasons = title_reasons(123)
    assert any("строка" in r for r in reasons)


def test_title_reasons_multiline():
    reasons = title_reasons("первая\nвторая")
    assert any("одна строка" in r for r in reasons)


def test_check_files_of_basic():
    bounds = "**Менять можно только** `src/a.py`\nПроверка: tests/unit/test_a.py"
    result = check_files_of(bounds)
    assert result == ["tests/unit/test_a.py"]


def test_check_files_of_multiple():
    bounds = "Проверка: tests/unit/test_a.py, tests/unit/test_b.py"
    result = check_files_of(bounds)
    assert result == ["tests/unit/test_a.py", "tests/unit/test_b.py"]


def test_check_files_of_none():
    assert check_files_of("нет проверки") == []


async def test_architect_job_created_on_first_failure(store):
    view = await submit(store, plan(2))
    await fail(store)
    now = await store.epics.view(CLIENT, view["id"])
    task = now["tasks"][0]
    assert task["architect_job_id"] is not None
    arch_job = await store.queue.get_job(task["architect_job_id"])
    assert arch_job.params[S.PARAM_EPIC] == view["id"]
    assert arch_job.params[S.PARAM_EPIC_INDEX] == 0


async def test_architect_answers_incremented_on_answer(store):
    view = await submit(store, plan(2))
    await fail(store)
    now = await store.epics.view(CLIENT, view["id"])
    task = now["tasks"][0]
    arch_job_id = task["architect_job_id"]
    await executor_finishes(store, arch_job_id, name="arch.txt")
    now = await store.epics.view(CLIENT, view["id"])
    task = now["tasks"][0]
    assert task["architect_answers"] == 1


async def test_architect_max_answers_stops_retrying(store):
    view = await submit(store, plan(2))
    for _ in range(S.EPIC_MAX_ARCHITECT_ANSWERS):
        await fail(store)
        now = await store.epics.view(CLIENT, view["id"])
        task = now["tasks"][0]
        if task["architect_job_id"]:
            await executor_finishes(store, task["architect_job_id"], name="arch.txt")
    now = await store.epics.view(CLIENT, view["id"])
    task = now["tasks"][0]
    assert task["architect_answers"] == S.EPIC_MAX_ARCHITECT_ANSWERS
    assert task["architect_job_id"] is None


async def test_check_files_of_task_signature():
    result = check_files_of("Проверка: tests/unit/test_a.py")
    assert result == ["tests/unit/test_a.py"]
