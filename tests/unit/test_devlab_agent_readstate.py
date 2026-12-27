import asyncio

import pytest


def test_readstate_module_imports():
    from sa_home_devlab.agent.readstate import STYLE_CB_V5, UNCHANGED_NOTE
    assert STYLE_CB_V5 == "cb_v5"
    assert "unchanged since call" in UNCHANGED_NOTE


def test_repeatlog_check_returns_empty_for_new_file():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    result = log.check("src/a.py", "abc123", 1, 50, 1)
    assert result == ""


def test_repeatlog_check_detects_repeat_same_span():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    result = log.check("src/a.py", "abc123", 1, 50, 2)
    assert "unchanged since call 1" in result
    assert "src/a.py" in result


def test_repeatlog_check_no_repeat_when_digest_changes():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    result = log.check("src/a.py", "xyz789", 1, 50, 2)
    assert result == ""


def test_repeatlog_check_no_repeat_for_disjoint_range():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    result = log.check("src/a.py", "abc123", 51, 100, 2)
    assert result == ""


def test_repeatlog_check_same_start_different_end_is_repeat():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    result = log.check("src/a.py", "abc123", 1, 30, 2)
    assert "unchanged since call 1" in result


def test_repeatlog_check_notes_consecutive_repeat_once():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    result1 = log.check("src/a.py", "abc123", 1, 50, 2)
    assert "unchanged since call 1" in result1
    assert log.check("src/a.py", "abc123", 1, 50, 3) == ""


def test_repeatlog_check_covering_span_detection():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 30, 1)
    log.check("src/a.py", "abc123", 25, 60, 2)
    result = log.check("src/a.py", "abc123", 10, 55, 3)
    assert "unchanged since call" in result


def test_repeatlog_forget_call_removes_span():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.check("src/a.py", "abc123", 51, 100, 2)
    log.forget_call(1)
    result = log.check("src/a.py", "abc123", 1, 50, 3)
    assert result == ""
    result2 = log.check("src/a.py", "abc123", 51, 100, 4)
    assert "unchanged since call 2" in result2


def test_repeatlog_reset_clears_all():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.reset()
    result = log.check("src/a.py", "abc123", 1, 50, 2)
    assert result == ""


def test_repeatlog_forget_and_reset_methods_exist():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    assert hasattr(log, "forget_call")
    assert hasattr(log, "reset")
    assert not hasattr(log, "sync")


def test_repeatlog_forget_call_keeps_other_calls():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.check("src/a.py", "abc123", 51, 100, 2)
    log.forget_call(1)
    assert log.check("src/a.py", "abc123", 1, 50, 3) == ""
    assert "unchanged since call 2" in log.check("src/a.py", "abc123", 51, 100, 4)


def test_repeatlog_check_reports_newest_covering_call():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.check("src/a.py", "abc123", 51, 100, 2)
    assert "unchanged since call 2" in log.check("src/a.py", "abc123", 1, 100, 3)


def test_repeatlog_reset_removes_spans_of_all_files():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.check("src/b.py", "def456", 1, 50, 1)
    log.reset()
    assert log.check("src/a.py", "abc123", 1, 50, 2) == ""
    assert log.check("src/b.py", "def456", 1, 50, 2) == ""


def test_unchanged_note_constant_format():
    from sa_home_devlab.agent.readstate import UNCHANGED_NOTE
    formatted = UNCHANGED_NOTE.format(path="src/a.py", call=5)
    assert "src/a.py" in formatted
    assert "unchanged since call 5" in formatted


def test_spec_has_free_reads_field():
    from sa_home_devlab.agent.spec import AgentSpec
    spec = AgentSpec()
    assert hasattr(spec, "free_reads")


def test_spec_has_draft_path_field():
    from sa_home_devlab.agent.spec import AgentSpec
    spec = AgentSpec()
    assert hasattr(spec, "draft_path")


def test_toolbox_has_reset_reads_method():
    from sa_home_devlab.agent.tools import ToolBox
    assert hasattr(ToolBox, "reset_reads")
    assert not hasattr(ToolBox, "sync_reads")


def test_read_tool_rejects_start_line_beyond_file(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox
    from sa_home_devlab.agent.tools_base import ToolError

    target = tmp_path / "src" / "a.py"
    target.parent.mkdir(parents=True)
    target.write_text("line1\nline2\nline3\n")

    tools = ToolBox(LocalSandbox(tmp_path), AgentSpec())

    with pytest.raises(ToolError, match="только 3 строк"):
        asyncio.run(tools.call("read_file", {"path": "src/a.py", "start_line": 9}))


def test_task_paths_returns_backticked_paths_after_mark():
    from sa_home_devlab.agent.markup import task_paths

    task = "**Менять можно только** `src/a.py`, `tests/test_a.py:12`.\nСвободно читай всё."
    assert task_paths(task) == ("src/a.py", "tests/test_a.py")
