import pytest

from sa_home_devlab.agent.markup import task_paths
from sa_home_devlab.agent.task_paths import draft_path
from sa_home_devlab.hub.task_parts import check_files_of

ALLOWED_MARKS = [
    "**Менять можно только**",
    "**Менять можно только:**",
    "**Only these may change:**",
    "**Only these may change**",
]
CHECK_MARKS = ["Проверка", "Check"]


@pytest.mark.parametrize("mark", ALLOWED_MARKS)
def test_allowed_paths_follow_the_mark(mark):
    assert task_paths(f"Keep it. {mark} `src/a.py`, `docs/b.md`") == ("src/a.py", "docs/b.md")


@pytest.mark.parametrize("mark", ALLOWED_MARKS)
def test_mark_inside_backticks_is_not_a_mark(mark):
    assert task_paths(f"write `{mark}` before `src/a.py`") == ()


@pytest.mark.parametrize("mark", ALLOWED_MARKS)
def test_draft_path_is_the_allowed_path(mark):
    assert draft_path(f"## Границы\n{mark} `plans/a.md`, `src/a.py`\n", ("src/",)) == "src/a.py"


@pytest.mark.parametrize("phrase", ["Менять можно только", "Only these may change"])
@pytest.mark.parametrize("colon", ["", ":"])
def test_draft_path_follows_the_mark_as_a_heading(phrase, colon):
    task = f"## {phrase}{colon}\nplans/a.md\n\n## Образец\nsrc/a.py\n"
    assert draft_path(task, ("plans/", "src/")) == "plans/a.md"


@pytest.mark.parametrize("mark", CHECK_MARKS)
@pytest.mark.parametrize(
    ("listed", "files"),
    [
        ("tests/unit/test_a.py", ["tests/unit/test_a.py"]),
        ("tests/unit/test_a.py, tests/unit/test_b.py", ["tests/unit/test_a.py", "tests/unit/test_b.py"]),
        ("tests/unit/test_a.py. Do not change src/b.py", ["tests/unit/test_a.py"]),
        ("tests/unit/test_a.py passes, src/b.py stays", ["tests/unit/test_a.py"]),
        ("", []),
    ],
)
def test_check_files_follow_the_mark(mark, listed, files):
    assert check_files_of(f"One new file.\n{mark}: {listed}") == files
