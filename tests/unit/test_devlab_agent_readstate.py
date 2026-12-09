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


def test_repeatlog_check_unchanged_note_on_each_consecutive_repeat():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    result1 = log.check("src/a.py", "abc123", 1, 50, 2)
    assert "unchanged since call 1" in result1
    result2 = log.check("src/a.py", "abc123", 1, 50, 3)
    assert "unchanged since call 1" in result2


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


def test_repeatlog_sync_method_exists():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    assert hasattr(log, "sync")


def test_repeatlog_sync_removes_calls_not_in_live_context():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.check("src/a.py", "abc123", 51, 100, 2)
    log.sync([2])
    result = log.check("src/a.py", "abc123", 1, 50, 3)
    assert result == ""
    result2 = log.check("src/a.py", "abc123", 51, 100, 4)
    assert "unchanged since call 2" in result2


def test_repeatlog_sync_keeps_all_when_all_present():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.check("src/a.py", "abc123", 51, 100, 2)
    log.sync([1, 2])
    result = log.check("src/a.py", "abc123", 1, 50, 3)
    assert "unchanged since call 1" in result


def test_repeatlog_sync_empty_removes_all():
    from sa_home_devlab.agent.readstate import RepeatLog
    log = RepeatLog()
    log.check("src/a.py", "abc123", 1, 50, 1)
    log.sync([])
    result = log.check("src/a.py", "abc123", 1, 50, 2)
    assert result == ""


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


def test_toolbox_has_sync_reads_method():
    from sa_home_devlab.agent.tools import ToolBox
    assert hasattr(ToolBox, "sync_reads")


def test_read_tool_end_line_less_than_start_line_raises_tool_error(tmp_path):
    from sa_home_devlab.agent.sandbox import Sandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox, ToolError

    target = tmp_path / "src" / "a.py"
    target.parent.mkdir(parents=True)
    target.write_text("line1\nline2\nline3\n")

    sandbox = Sandbox(tmp_path)
    spec = AgentSpec()
    tools = ToolBox(sandbox, spec)

    import asyncio
    with pytest.raises(ToolError, match="end_line.*start_line"):
        asyncio.run(tools.call("read_file", {"path": "src/a.py", "start_line": 3, "end_line": 1}))


def test_task_paths_module_exists():
    from sa_home_devlab.agent.task_paths import task_paths
    assert callable(task_paths)
