from __future__ import annotations

import sys

import pytest

from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import AgentLoop
from sa_home_devlab.agent.loop_state import AgentStatus, Crane
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import worker_argv
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE, TOOL_FINISH
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
SRC_FILES = tuple(f"src/{letter}.py" for letter in "abcdefghijklmnop")
DRAFT_LIMIT = 1
DRAFT_DENIAL = (
    f"Чтение не выполнено. В plans/ нет черновика, а чтений до черновика {DRAFT_LIMIT}.\n"
    "Лимит сбрасывается при записи файла в plans/. Следующий шаг: запиши файл в plans/."
)
OWN_DRAFT = "\n".join(f"строка {number}" for number in range(1, 6))
OWN_READS = tuple(f"read('plans/p.md', start={start})" for start in (1, 2, 3, 4, 5))


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    for name in SRC_FILES:
        (tmp_path / name).write_text(f"value_{name} = 1\n")
    (tmp_path / "plans").mkdir()
    tests = tmp_path / "tests" / "unit"
    tests.mkdir(parents=True)
    (tests / "test_a.py").write_text("def test_a():\n    assert True\n")
    return tmp_path


def make_loop(tmp_path, *calls):
    return make_loop_with_model(tmp_path, ScriptedChatModel(*calls))


def make_loop_with_model(tmp_path, model):
    spec = AgentSpec(
        test_argv=GREEN_TEST,
        diff_prefixes=("src/",),
        code_mode=True,
        write_prefixes=("plans/",),
        draft_after_reads=DRAFT_LIMIT,
        allow_no_changes=True,
    )
    sandbox = LocalSandbox(tmp_path)
    return AgentLoop(model, ToolBox(sandbox, spec), FinishGuard(sandbox, spec))


def execute(call_id, code):
    return tool_reply(TOOL_EXECUTE, call_id, code=code)


def finish(call_id="finish-1", summary="готово"):
    return tool_reply(TOOL_FINISH, call_id, summary=summary)


def denial_texts(model):
    return [
        message["content"]
        for message in model.seen[-1]
        if message.get("role") == "tool" and "Чтение не выполнено" in message["content"]
    ]


def hard_denials(model):
    return [text for text in denial_texts(model) if "чтений подряд" in text]


def split_at_tests(model):
    messages = model.seen[-1]
    tests_index = next(
        index
        for index, message in enumerate(messages)
        if message.get("role") == "tool" and message.get("tool_call_id") == "tests"
    )
    denials = [
        (index, message["content"])
        for index, message in enumerate(messages)
        if message.get("role") == "tool" and "Чтение не выполнено" in message["content"]
    ]
    return [text for index, text in denials if index < tests_index], [
        text for index, text in denials if index >= tests_index
    ]


async def test_six_consecutive_read_denials_hit_the_crane(project):
    codes = [
        "read('src/b.py')",
        "grep('value')",
        "ls()",
        "read_many(['src/c.py'])",
        "glob('src/d.py')",
        "read('src/e.py')",
    ]
    calls = [execute("warm-up", f"read('{SRC_FILES[0]}')")]
    calls += [execute(f"draft-{index}", code) for index, code in enumerate(codes)]
    calls.append(finish())
    model = ScriptedChatModel(*calls)
    result = await make_loop_with_model(project, model).run("правила", "задача")
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.REPEAT
    assert len(denial_texts(model)) == 5
    assert result.steps == len(codes) + 1
    assert "отказ" in result.reason
    assert "6" in result.reason


async def test_own_reads_between_denials_do_not_reset_the_count(project):
    calls = [execute("draft-write", f"write('plans/p.md', {OWN_DRAFT!r})")]
    calls += [execute(f"warm-up-{index}", f"read('{SRC_FILES[index]}')") for index in range(2)]
    for index in range(6):
        calls.append(execute(f"hard-{index}", f"read('{SRC_FILES[index + 2]}')"))
        if index < len(OWN_READS):
            calls.append(execute(f"own-{index}", OWN_READS[index]))
    calls.append(finish())
    model = ScriptedChatModel(*calls)
    result = await make_loop_with_model(project, model).run("правила", "задача")
    assert (project / "plans" / "p.md").read_text().strip() == OWN_DRAFT
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.REPEAT
    assert len(denial_texts(model)) == 5
    assert result.steps == len(calls) - 1
    assert "отказ" in result.reason
    assert "6" in result.reason


async def test_five_read_denials_then_finish_finishes_as_usual(project):
    codes = [
        "read('src/b.py')",
        "grep('value')",
        "ls()",
        "read_many(['src/c.py'])",
        "glob('src/d.py')",
    ]
    calls = [execute("warm-up", f"read('{SRC_FILES[0]}')")]
    calls += [execute(f"draft-{index}", code) for index, code in enumerate(codes)]
    calls.append(finish())
    result = await make_loop(project, *calls).run("правила", "задача")
    assert result.status is AgentStatus.FINISHED
    assert result.summary == "готово"
    assert result.steps == len(calls)


async def test_write_between_read_denials_resets_the_count(project):
    codes = [
        "read('src/b.py')",
        "grep('value')",
        "ls()",
        "read_many(['src/c.py'])",
        "glob('src/d.py')",
    ]
    calls = [execute("warm-up", f"read('{SRC_FILES[0]}')")]
    calls += [execute(f"draft-{index}", code) for index, code in enumerate(codes)]
    calls.append(execute("draft-write", f"write('plans/p.md', {OWN_DRAFT!r})"))
    calls += [execute(f"after-read-{index}", f"read('{SRC_FILES[5 + index]}')") for index in range(2)]
    calls += [execute(f"hard-{index}", f"read('{SRC_FILES[7 + index]}')") for index in range(5)]
    calls.append(finish())
    model = ScriptedChatModel(*calls)
    result = await make_loop_with_model(project, model).run("правила", "задача")
    assert len(denial_texts(model)) == 10
    assert len(hard_denials(model)) == 5
    assert (project / "plans" / "p.md").read_text().strip() == OWN_DRAFT
    assert result.status is AgentStatus.FINISHED
    assert result.summary == "готово"
    assert result.steps == len(calls)


async def test_run_tests_between_read_denials_resets_the_count(project):
    calls = [
        execute("draft-write", f"write('plans/p.md', {OWN_DRAFT!r})"),
        execute("warm-up", f"read('{SRC_FILES[0]}')"),
        execute("warm-up-2", f"read('{SRC_FILES[1]}')"),
    ]
    codes = [
        f"read('{SRC_FILES[2]}')",
        "grep('value')",
        "ls()",
        f"read_many(['{SRC_FILES[3]}'])",
        f"glob('{SRC_FILES[4]}')",
    ]
    calls += [execute(f"hard-{index}", code) for index, code in enumerate(codes)]
    calls.append(execute("tests", "print(run_tests(['tests/unit/test_a.py']).ok)"))
    calls += [execute(f"after-read-{index}", f"read('{SRC_FILES[5 + index]}')") for index in range(2)]
    calls += [execute(f"hard-again-{index}", f"read('{SRC_FILES[7 + index]}')") for index in range(5)]
    calls.append(finish())
    model = ScriptedChatModel(*calls)
    result = await make_loop_with_model(project, model).run("правила", "задача")
    assert len(denial_texts(model)) == 10
    assert len(hard_denials(model)) == 10
    before_tests, after_tests = split_at_tests(model)
    assert len(before_tests) == 5
    assert len(after_tests) == 5
    assert (project / "plans" / "p.md").read_text().strip() == OWN_DRAFT
    assert result.status is AgentStatus.FINISHED
    assert result.summary == "готово"
    assert result.steps == len(calls)


async def test_model_sees_the_whole_denial_text_until_the_crane(project):
    codes = [
        f"read('{SRC_FILES[1]}')",
        "grep('value')",
        "ls()",
        f"read_many(['{SRC_FILES[2]}'])",
        f"glob('{SRC_FILES[3]}')",
    ]
    calls = [execute("warm-up", f"read('{SRC_FILES[0]}')")]
    calls += [execute(f"draft-{index}", code) for index, code in enumerate(codes)]
    calls.append(finish())
    model = ScriptedChatModel(*calls)
    result = await make_loop_with_model(project, model).run("правила", "задача")
    assert result.status is AgentStatus.FINISHED
    seen_denials = denial_texts(model)
    assert len(seen_denials) == 5
    assert all(text.startswith(DRAFT_DENIAL) for text in seen_denials)
