from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.agent.markup import task_paths
from sa_home_devlab.hub.epic_plan import open_returned_test
from tests.unit import test_devlab_epic_arch_answer as epic_support
from tests.unit.test_devlab_epic_arch_answer import store  # noqa: F401

OWN_TEST = "tests/unit/test_new.py"
OLD_TEST = "tests/unit/test_old.py"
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
    text, paths = open_returned_test(TASK, [OWN_TEST], remark)
    assert set(task_paths(text)) == expected
    assert set(paths) == expected


def test_task_without_an_allowed_list_keeps_its_text():
    text, paths = open_returned_test("Расширь тест.", [OWN_TEST], f"{OLD_TEST}\n{REASON}")
    assert text == "Расширь тест."
    assert paths == [OWN_TEST, OLD_TEST]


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
