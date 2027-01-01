from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.agent.markup import task_paths
from sa_home_devlab.hub.epic_plan import parse_red_tests, returned_test_task
from sa_home_devlab.hub.task_parts import goal_of
from tests.unit import test_devlab_epic_arch_answer as epic_support
from tests.unit.test_devlab_epic_arch_answer import store  # noqa: F401

OWN_TEST = "tests/unit/test_new.py"
OLD_TEST = "tests/unit/test_old.py"
CORRECTED = "test_corrected.py"
UNTOUCHED = "test_untouched.py"
TASK = f"Расширь тест.\n\n**Only these may change:** `{OWN_TEST}`."
REASON = "test_ls: решения, строка 7; три записи -> три записи"


@pytest.mark.parametrize(
    ("remark", "expected"),
    [
        (f"{OLD_TEST}\n{REASON}", {OWN_TEST, OLD_TEST}),
        (f"{OWN_TEST}\n{REASON}", {OWN_TEST}),
        (REASON, {OWN_TEST}),
        (f"src/app.py\n{REASON}", {OWN_TEST}),
    ],
)
def test_only_a_returned_test_file_joins_the_allowed_paths(remark, expected):
    text, paths = returned_test_task(TASK, [OWN_TEST], remark)
    assert set(task_paths(text)) == expected
    assert set(paths) == expected


def test_remark_becomes_the_goal_and_replaces_the_previous_remark():
    first_task = f"## Цель\nРасширь тест.\n\n## Границы\n**Only this may change:** `{OWN_TEST}`."
    once, paths = returned_test_task(first_task, [OWN_TEST], f"{OWN_TEST}\nпервое замечание")
    twice, _ = returned_test_task(once, paths, f"{OLD_TEST}\n{REASON}")
    assert REASON in goal_of(twice)
    assert "Расширь тест." not in goal_of(twice)
    assert "первое замечание" not in twice
    assert twice.count("Расширь тест.") == 1
    assert set(task_paths(twice)) == {OWN_TEST, OLD_TEST}


async def test_tester_may_change_an_old_test_the_judge_returned(store):  # noqa: F811
    tasks = epic_support.plan()
    tasks[0] |= {
        "profile": protocol.PROFILE_TESTER,
        "paths": [OWN_TEST],
        "bounds": f"**Only these may change:** `{OWN_TEST}`.",
    }
    tasks[1]["paths"] = ["src/m1.py"]
    view = await epic_support.submit(store, tasks, notes=epic_support.NOTE)
    tester = await epic_support.claim(store)
    await epic_support.executor_finishes(store, tester.id, name="f0.txt")
    developer = await epic_support.claim(store)
    await epic_support.ask_question(store, developer.id, epic_support.QUESTION)

    await epic_support.answer_architect(store, f"{protocol.ANSWER_BAD_TEST} {OLD_TEST}\n{REASON}")

    view = await store.epics.view(epic_support.CLIENT, view["id"])
    returned = await store.queue.lookup.get_job(view["tasks"][0]["job_id"])
    assert returned.id != tester.id
    assert set(task_paths(returned.task)) == {OWN_TEST, OLD_TEST}
    assert REASON in returned.task


async def finish_tester(hub_store, job_id, red_tests, name):
    job = await hub_store.queue.lookup.get_job(job_id)
    parent = await epic_support.git(
        hub_store, "rev-parse", protocol.HEADS_REF_PREFIX + job.base_branch
    )
    sha = await epic_support.commit(hub_store, parent, name, "x")
    branch = protocol.HEADS_REF_PREFIX + protocol.AGENT_BRANCH_PREFIX + job_id
    await epic_support.git(hub_store, "update-ref", branch, sha)
    items = [protocol.RED_TESTS_ITEM + test for test in red_tests]
    summary = "\n".join([protocol.RED_TESTS_MARKER, *items])
    await hub_store.queue.post_from_executor(
        job_id,
        protocol.MSG_DONE,
        {protocol.PAYLOAD_SUMMARY: summary},
        executor=epic_support.EXECUTOR,
    )


async def test_developer_resumes_with_corrected_and_untouched_red_tests(store):  # noqa: F811
    tasks = epic_support.plan()
    tasks[0] |= {"profile": protocol.PROFILE_TESTER, "paths": [CORRECTED, UNTOUCHED]}
    tasks[1]["paths"] = ["src/m1.py"]
    await epic_support.submit(store, tasks, notes=epic_support.NOTE)
    tester = await epic_support.claim(store)
    await finish_tester(store, tester.id, [f"{CORRECTED}::test_before", f"{UNTOUCHED}::test_kept"], "f0.txt")
    developer = await epic_support.claim(store)
    await epic_support.ask_question(store, developer.id, epic_support.QUESTION)
    await epic_support.answer_architect(store, f"{protocol.ANSWER_BAD_TEST} {CORRECTED}\n{REASON}")
    returned = await epic_support.claim(store)
    await finish_tester(store, returned.id, [f"{CORRECTED}::test_after"], CORRECTED)

    resumed = await epic_support.claim(store)

    assert resumed.id == developer.id
    red = [f"{UNTOUCHED}::test_kept", f"{CORRECTED}::test_after"]
    remarks = resumed.params[protocol.PARAM_REMARKS]
    assert parse_red_tests(f"{protocol.RED_TESTS_MARKER}\n{remarks[remarks.index(protocol.RED_TESTS_ITEM):]}") == red
    assert resumed.params[protocol.PARAM_EPIC_RED_TESTS] == red
