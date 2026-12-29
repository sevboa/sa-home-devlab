from __future__ import annotations

import pytest

from sa_home_devlab.hub.epic_final import FinalFix, failed_test_files, fix_task_text
from tests.unit.support import epic_env
from tests.unit.support.epic_env import (
    CLIENT,
    EXECUTOR,
    PROJECT,
    S,
    claim,
    claim_test_job,
    executor_finishes,
    final_run_ends,
    plan,
    submit,
)

store = epic_env.store

RED = [
    {S.FAILURE_NAME: "tests.unit.test_far::test_one", S.FAILURE_EXCERPT: "assert 1 == 2\n + подробно"},
    {S.FAILURE_NAME: "tests.unit.test_far::test_two", S.FAILURE_EXCERPT: "KeyError: 'x'"},
]


class RecordingSender:
    def __init__(self):
        self.texts = []

    async def send(self, chat_id, event_id, text):
        self.texts.append(text)
        return True


async def view_of(store, epic_id):
    return await store.epics.view(CLIENT, epic_id)


async def accepted_epic(store, tasks=None):
    view = await submit(store, tasks or plan(1))
    for number in range(len(view["tasks"])):
        await executor_finishes(store, (await claim(store)).id, name=f"done{number}.txt")
    return view["id"]


async def run_jobs(store):
    return [job for job in await store.queue.lookup.list_jobs() if job.kind == S.JOB_KIND_TEST]


async def waiting_messages(store):
    inbox = await store.queue.inbox.for_client(CLIENT)
    return [message for message in inbox if message.kind == S.MSG_EPIC_WAITING]


async def fix_and_accept(store, name):
    fix = await claim(store)
    await executor_finishes(store, fix.id, name=name)
    return fix


async def test_last_task_starts_one_full_run_on_epic_branch(store):
    epic_id = await accepted_epic(store, plan(2))
    [run] = await run_jobs(store)
    assert run.client == CLIENT
    assert run.params == {
        S.FIELD_REF: S.EPIC_BRANCH_PREFIX + epic_id,
        S.FIELD_CMD: "",
        S.FIELD_ARGS: [],
        S.PARAM_EPIC: epic_id,
    }
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_RUNNING
    assert now["finished"] is None
    assert now["current"] is None
    assert now["final_run"] == {
        "job_id": run.id,
        "job_status": S.STATUS_QUEUED,
        "fix_rounds": 0,
        "failures": [],
        "flaky": [],
    }
    [summary] = await store.epics.active_summaries()
    assert summary["current_title"] == "финальный прогон тестов"
    assert summary["current_job"] == run.id


async def test_no_final_run_before_last_task(store):
    view = await submit(store, plan(2))
    await executor_finishes(store, (await claim(store)).id)
    assert await run_jobs(store) == []
    assert (await view_of(store, view["id"]))["final_run"] is None


@pytest.mark.parametrize("flaky", [[], RED[:1]])
async def test_green_run_finishes_epic_and_keeps_flaky_names(store, flaky):
    epic_id = await accepted_epic(store)
    await final_run_ends(store, flaky=flaky)
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_DONE
    assert now["finished"]
    assert now["final_run"]["flaky"] == [failure[S.FAILURE_NAME] for failure in flaky]


async def test_watching_chat_hears_about_ready_epic_only_after_green_run(store):
    sender = RecordingSender()
    store.queue.events.attach_chat_sender(sender)
    view = await submit(store, plan(1))
    await store.watches.watch("chat", [view["id"]])
    await executor_finishes(store, (await claim(store)).id)
    ready = f"[devlab] {view['id']}: эпик готов"
    assert ready not in sender.texts
    run = await final_run_ends(store)
    assert ready in sender.texts
    assert f"[devlab] {run.id}: готово" in sender.texts


async def test_low_level_event_marks_green_run_not_last_task(store, monkeypatch):
    events = []

    async def record(_event, data):
        events.append((data["kind"], data["epic"], data["level"]))

    monkeypatch.setattr(store.queue.events, "_emitter", record)
    epic_id = await accepted_epic(store)
    await final_run_ends(store)
    assert events == [
        (S.MSG_DONE, epic_id, S.LEVEL_HIGH),
        (S.MSG_TEST_DONE, epic_id, S.LEVEL_LOW),
    ]


async def test_all_failures_go_to_one_developer_task_then_run_repeats(store):
    tasks = plan(2)
    tasks[0]["profile"] = S.PROFILE_TESTER
    tasks[1]["profile"] = "executor-code"
    epic_id = await accepted_epic(store, tasks)
    run = await final_run_ends(store, exit_code=1, failures=RED)
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_RUNNING
    assert len(now["tasks"]) == 3
    assert now["current"] == 2
    assert run.id in now["tasks"][2]["title"]
    fix = await claim(store)
    assert fix.id == now["tasks"][2]["job_id"]
    assert fix.base_branch == S.EPIC_BRANCH_PREFIX + epic_id
    assert fix.params[S.PARAM_PROFILE] == "executor-code"
    assert fix.params[S.PARAM_EPIC_INDEX] == 2
    assert fix.params[S.PARAM_EPIC_LOCKED] == tasks[0]["paths"]
    assert "- tests.unit.test_far::test_one — assert 1 == 2\n" in fix.task
    assert "- tests.unit.test_far::test_two — KeyError: 'x'" in fix.task
    assert "подробно" not in fix.task
    assert await claim_test_job(store) is None
    await executor_finishes(store, fix.id, name="fix.txt")
    await final_run_ends(store)
    assert (await view_of(store, epic_id))["status"] == S.EPIC_DONE
    assert len(await run_jobs(store)) == 2


async def test_epic_waits_for_owner_after_two_fix_rounds_and_resume_runs_again(store):
    epic_id = await accepted_epic(store)
    for number in range(S.EPIC_MAX_FINAL_FIX_ROUNDS):
        await final_run_ends(store, exit_code=1, failures=RED)
        await fix_and_accept(store, f"fix{number}.txt")
    last_run = await final_run_ends(store, exit_code=1, failures=RED)
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert "tests.unit.test_far::test_one" in now["question"]
    assert len(now["tasks"]) == 3
    [message] = await waiting_messages(store)
    assert message.job_id == last_run.id
    assert message.payload == {S.PAYLOAD_TEXT: now["question"], S.PARAM_EPIC: epic_id}

    assert (await store.epics.resume(epic_id))["status"] == S.EPIC_RUNNING
    assert (await view_of(store, epic_id))["final_run"]["fix_rounds"] == 0
    await final_run_ends(store)
    assert (await view_of(store, epic_id))["status"] == S.EPIC_DONE


@pytest.mark.parametrize(
    ("report", "fragment"),
    [
        ({"exit_code": 124, "failures": RED, "tail": "[таймаут 600 с]"}, "[таймаут 600 с]"),
        ({"exit_code": 137, "tail": "Killed"}, "Killed"),
        ({"exit_code": 1, "tail": "нет модуля"}, "нет модуля"),
    ],
)
async def test_run_broken_not_by_tests_waits_for_owner(store, report, fragment):
    epic_id = await accepted_epic(store)
    await final_run_ends(store, **report)
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert "упал не из-за тестов" in now["question"]
    assert fragment in now["question"]
    assert len(now["tasks"]) == 1


async def test_failed_start_waits_for_owner_with_reason(store):
    epic_id = await accepted_epic(store)
    run = await claim_test_job(store)
    await store.queue.post_from_executor(
        run.id, S.MSG_FAILED, {S.PAYLOAD_TEXT: "не задана команда"}, executor=EXECUTOR
    )
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert "не состоялся: не задана команда" in now["question"]
    assert len(await waiting_messages(store)) == 1
    await store.epics.resume_all()
    assert len(await waiting_messages(store)) == 1


async def test_stopped_run_waits_and_its_own_resume_continues_epic(store):
    epic_id = await accepted_epic(store)
    [run] = await run_jobs(store)
    await store.queue.post_from_client(CLIENT, run.id, S.MSG_STOP)
    now = await view_of(store, epic_id)
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert "остановлен" in now["question"]
    await store.queue.post_from_client(CLIENT, run.id, S.MSG_RESUME)
    now = await view_of(store, epic_id)
    assert (now["status"], now["question"]) == (S.EPIC_RUNNING, "")
    assert (await final_run_ends(store)).id == run.id
    assert (await view_of(store, epic_id))["status"] == S.EPIC_DONE


@pytest.mark.parametrize("claimed", [False, True])
async def test_hub_restart_does_not_start_second_run(store, claimed):
    epic_id = await accepted_epic(store)
    if claimed:
        await claim_test_job(store)
    before = await view_of(store, epic_id)
    await store.epics.resume_all()
    assert await view_of(store, epic_id) == before
    assert len(await run_jobs(store)) == 1


@pytest.mark.parametrize(
    ("report", "status", "tasks"),
    [({}, S.EPIC_DONE, 1), ({"exit_code": 1, "failures": RED}, S.EPIC_RUNNING, 2)],
)
async def test_result_missed_by_epic_is_read_after_restart(store, report, status, tasks):
    epic_id = await accepted_epic(store)
    store.queue.events.observers.clear()
    await final_run_ends(store, **report)
    for _ in range(2):
        await store.epics.resume_all()
    now = await view_of(store, epic_id)
    assert (now["status"], len(now["tasks"])) == (status, tasks)
    assert len(await run_jobs(store)) == 1


@pytest.mark.parametrize("action", ["stop", "delete"])
@pytest.mark.parametrize("claimed", [False, True])
async def test_stop_and_delete_stop_the_run(store, action, claimed):
    epic_id = await accepted_epic(store)
    if claimed:
        await claim_test_job(store)
    await getattr(store.epics, action)(epic_id)
    [run] = await run_jobs(store)
    assert run.status == S.STATUS_STOPPED
    assert await waiting_messages(store) == []


async def test_stopped_epic_starts_new_run_on_resume_and_ignores_the_old_one(store):
    epic_id = await accepted_epic(store)
    old = await claim_test_job(store)
    await store.epics.stop(epic_id)
    await store.epics.resume(epic_id)
    now = await view_of(store, epic_id)
    assert now["final_run"]["job_id"] != old.id
    await store.queue.post_from_executor(old.id, S.MSG_STOPPED, {}, executor=EXECUTOR)
    assert await view_of(store, epic_id) == now


async def test_new_result_of_accepted_task_replaces_running_final_run(store):
    view = await submit(store, plan(1))
    task = await claim(store)
    first = await executor_finishes(store, task.id, name="one.txt")
    old = await claim_test_job(store)
    await store.queue.post_from_client(CLIENT, task.id, S.MSG_RESUME)
    await claim(store)
    await executor_finishes(store, task.id, name="two.txt", parent=first)
    assert (await store.queue.lookup.get_job(old.id)).status == S.STATUS_STOPPED
    now = await view_of(store, view["id"])
    assert now["status"] == S.EPIC_RUNNING
    assert now["final_run"]["job_id"] != old.id
    assert now["final_run"]["job_status"] == S.STATUS_QUEUED


async def test_epic_finished_before_final_runs_existed_is_left_alone(store):
    epic_id = await accepted_epic(store)
    [run] = await run_jobs(store)
    await store.epics._update_epic(epic_id, status=S.EPIC_DONE, final_job_id=None)
    before = await view_of(store, epic_id)
    await store.epics.resume_all()
    await store.epics.sync(before["tasks"][0]["job_id"])
    assert await view_of(store, epic_id) == before
    assert [job.id for job in await run_jobs(store)] == [run.id]


@pytest.mark.parametrize(
    "name",
    [
        "tests.unit.test_far::test_one",
        "tests.unit.test_far.TestCase::test_one",
        "tests/unit/test_far.py::test_one",
        "tests.unit.test_far",
    ],
)
def test_fix_task_names_failed_test_files(name):
    existing = ["tests/unit/test_far.py", "tests/unit/test_far_away.py", "tests/unit/support/x.py"]
    files = failed_test_files([name], existing)
    assert files == ["tests/unit/test_far.py"]
    text = fix_task_text("abc234", FinalFix([{S.FAILURE_NAME: name, S.FAILURE_EXCERPT: ""}], 1), files)
    assert f"- {name}\n" in text
    assert "Проверка: tests/unit/test_far.py" in text


def test_fix_task_tells_when_executor_cut_the_list():
    text = fix_task_text("abc234", FinalFix(RED, 70), [])
    assert "Всего упало 70, здесь первые 2" in text
    assert "Проверка:" not in text


async def test_plain_test_job_belongs_to_no_epic(store):
    job = await store.queue.submit_test(CLIENT, PROJECT, "base/start")
    assert await store.watches.epic_of_job(job.id) == ""
