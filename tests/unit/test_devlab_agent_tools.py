import asyncio
import json
import sys
from pathlib import Path

import pytest


def test_parse_reply_invalid_payload_is_failed():
    from sa_home_devlab.agent.script import parse_reply

    for data in [b"plain text\n", b"{broken", b"[1]", b'{"output": 5}']:
        run = parse_reply(data)
        assert run.failed
        assert run.control is None
        assert run.output == data.decode().rstrip()


def test_parse_reply_valid_payload():
    from sa_home_devlab.agent.script import parse_reply

    payload = json.dumps({
        "output": "hello\n",
        "failed": False,
        "green": True,
        "control": None,
        "tests": None,
    }).encode()
    run = parse_reply(payload)
    assert not run.failed
    assert run.output == "hello"
    assert run.green is True
    assert run.control is None
    assert run.denial is None
    assert run.tests is None


def test_parse_reply_with_control():
    from sa_home_devlab.agent.script import parse_reply

    payload = json.dumps({
        "output": "",
        "failed": False,
        "green": None,
        "control": {"tool": "finish", "args": {"summary": "done"}},
        "tests": None,
    }).encode()
    run = parse_reply(payload)
    assert not run.failed
    assert run.control is not None
    assert run.control.tool == "finish"
    assert run.control.args == {"summary": "done"}


def test_parse_reply_with_denial():
    from sa_home_devlab.agent.script import parse_reply

    payload = json.dumps({
        "output": "ошибка",
        "failed": False,
        "green": None,
        "denial": "путь закрыт",
        "control": None,
        "tests": None,
    }).encode()
    run = parse_reply(payload)
    assert not run.failed
    assert run.denial == "путь закрыт"


def test_parse_reply_with_tests():
    from sa_home_devlab.agent.script import parse_reply

    payload = json.dumps({
        "output": "1 passed",
        "failed": False,
        "green": True,
        "control": None,
        "tests": ["tests/test_a.py", 0, 1],
    }).encode()
    run = parse_reply(payload)
    assert run.tests is not None
    assert run.tests.key == "tests/test_a.py"
    assert run.tests.failed == 0
    assert run.tests.passed == 1


def test_parse_reply_failed_script():
    from sa_home_devlab.agent.script import parse_reply

    payload = json.dumps({
        "output": "Traceback...",
        "failed": True,
        "green": None,
        "control": None,
        "tests": None,
    }).encode()
    run = parse_reply(payload)
    assert run.failed
    assert "Traceback" in run.output


def test_parse_reply_output_stripped():
    from sa_home_devlab.agent.script import parse_reply

    payload = json.dumps({
        "output": "  hello  \n\n",
        "failed": False,
        "green": None,
        "control": None,
        "tests": None,
    }).encode()
    run = parse_reply(payload)
    assert run.output == "  hello"


def test_script_api_functions_returns_set():
    from sa_home_devlab.agent.script import api_functions

    result = api_functions()
    assert isinstance(result, frozenset)
    assert "read" in result
    assert "write" in result
    assert "edit" in result
    assert "grep" in result


def test_script_api_stubs_filters_by_query():
    from sa_home_devlab.agent.script import SCRIPT_API, api_stubs

    all_stubs = api_stubs("")
    assert len(all_stubs.splitlines()) == len(SCRIPT_API)
    grep_stubs = api_stubs("grep")
    assert "grep" in grep_stubs


def test_script_worker_argv_returns_list():
    from sa_home_devlab.agent.script import worker_argv

    config = {
        "closed": [],
        "write_prefixes": [],
        "allowed": [],
        "test_argv": [],
        "command_timeout": 5,
        "test_timeout": 5,
        "budget": 100,
        "output_chars": 6000,
    }
    argv = worker_argv(config, python=sys.executable)
    assert isinstance(argv, list)
    assert argv[0] == sys.executable


def test_script_request_payload_encodes_code():
    from sa_home_devlab.agent.script import request_payload

    payload = request_payload("print(1)")
    data = json.loads(payload)
    assert data["code"] == "print(1)"


def test_sandbox_path_error_is_exception():
    from sa_home_devlab.agent.sandbox import SandboxPathError

    assert issubclass(SandboxPathError, Exception)


def test_sandbox_exec_result_ok():
    from sa_home_devlab.agent.sandbox import ExecResult

    result = ExecResult(0, "ok\n")
    assert result.ok
    assert result.exit_code == 0
    assert result.output == "ok\n"
    assert not result.timed_out


def test_sandbox_exec_result_timeout():
    from sa_home_devlab.agent.sandbox import ExecResult

    result = ExecResult(-1, "slow\n", timed_out=True)
    assert not result.ok
    assert result.timed_out


def test_sandbox_exec_result_summary():
    from sa_home_devlab.agent.sandbox import ExecResult

    result = ExecResult(0, "hello\n")
    text = result.summary(1000)
    assert "[код 0]" in text
    assert "hello" in text


def test_sandbox_exec_result_summary_timeout():
    from sa_home_devlab.agent.sandbox import ExecResult

    result = ExecResult(-1, "slow\n", timed_out=True)
    text = result.summary(1000, 5.0)
    assert "таймаут" in text


def test_sandbox_read_write_bytes(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox

    sandbox = LocalSandbox(tmp_path)
    asyncio.run(sandbox.write_bytes("src/a.py", b"hello\n"))
    assert asyncio.run(sandbox.read_bytes("src/a.py")) == b"hello\n"
    assert asyncio.run(sandbox.read_bytes("src/missing.py")) is None


def test_toolbox_forbidden_path_raises(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox
    from sa_home_devlab.agent.tools_base import ToolError

    sandbox = LocalSandbox(tmp_path)
    box = ToolBox(sandbox, AgentSpec(forbidden_paths=("tests/",)))
    with pytest.raises(ToolError):
        asyncio.run(box.call("write_file", {"path": "tests/a.py", "content": "x\n"}))


def test_toolbox_secret_path_raises(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox
    from sa_home_devlab.agent.tools_base import ToolError

    (tmp_path / ".env").write_text("TOKEN=secret\n")
    sandbox = LocalSandbox(tmp_path)
    box = ToolBox(sandbox, AgentSpec(secret_paths=(".env",)))
    with pytest.raises(ToolError):
        asyncio.run(box.call("write_file", {"path": ".env", "content": "TOKEN=other\n"}))


def test_sandbox_list_files(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox

    sandbox = LocalSandbox(tmp_path)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x\n")
    (tmp_path / "src" / "b.py").write_text("y\n")
    files = asyncio.run(sandbox.list_files())
    assert "src/a.py" in files
    assert "src/b.py" in files


def test_sandbox_write_bytes_creates_missing_parents(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox

    sandbox = LocalSandbox(tmp_path)
    asyncio.run(sandbox.write_bytes("src/deep/a.py", b"x = 1\n"))
    assert (tmp_path / "src" / "deep" / "a.py").read_text() == "x = 1\n"


def test_sandbox_exec_runs_command(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox

    sandbox = LocalSandbox(tmp_path)
    result = asyncio.run(sandbox.exec([sys.executable, "-c", "print(42)"], 10))
    assert result.ok
    assert "42" in result.output


def test_toolbox_tool_constants():
    from sa_home_devlab.agent.tools_base import (
        TOOL_ASK_OWNER,
        TOOL_EDIT_FILE,
        TOOL_EXECUTE,
        TOOL_FINISH,
        TOOL_GREP,
        TOOL_LIST_FILES,
        TOOL_READ_FILE,
        TOOL_RUN_COMMAND,
        TOOL_RUN_TESTS,
        TOOL_SEARCH,
        TOOL_STEP_DONE,
        TOOL_WRITE_FILE,
    )

    assert TOOL_LIST_FILES == "list_files"
    assert TOOL_READ_FILE == "read_file"
    assert TOOL_GREP == "grep"
    assert TOOL_EDIT_FILE == "edit_file"
    assert TOOL_WRITE_FILE == "write_file"
    assert TOOL_RUN_COMMAND == "run_command"
    assert TOOL_RUN_TESTS == "run_tests"
    assert TOOL_FINISH == "finish"
    assert TOOL_ASK_OWNER == "ask_owner"
    assert TOOL_STEP_DONE == "step_done"
    assert TOOL_SEARCH == "search"
    assert TOOL_EXECUTE == "execute"


def test_toolbox_call_unknown_tool_raises():
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox
    from sa_home_devlab.agent.tools_base import ToolError

    sandbox = LocalSandbox(Path("."))
    spec = AgentSpec()
    box = ToolBox(sandbox, spec)
    with pytest.raises(ToolError):
        asyncio.run(box.call("nonexistent_tool", {}))


def test_toolbox_knows_tool_by_name():
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    sandbox = LocalSandbox(Path("."))
    spec = AgentSpec()
    box = ToolBox(sandbox, spec)
    assert box.knows("read_file")
    assert not box.knows("nonexistent_tool")


def test_toolbox_definitions_plain_mode():
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    sandbox = LocalSandbox(Path("."))
    spec = AgentSpec()
    box = ToolBox(sandbox, spec)
    names = [d["function"]["name"] for d in box.definitions]
    assert "list_files" in names
    assert "read_file" in names
    assert "grep" in names
    assert "edit_file" in names
    assert "write_file" in names
    assert "run_command" in names
    assert "run_tests" in names
    assert "finish" in names
    assert "ask_owner" in names
    assert "step_done" in names


def test_toolbox_definitions_code_mode():
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    sandbox = LocalSandbox(Path("."))
    spec = AgentSpec(code_mode=True)
    box = ToolBox(sandbox, spec)
    names = [d["function"]["name"] for d in box.definitions]
    assert "search" in names
    assert "execute" in names


def test_toolbox_call_read_file(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("line1\nline2\n")
    sandbox = LocalSandbox(tmp_path)
    spec = AgentSpec()
    box = ToolBox(sandbox, spec)
    outcome = asyncio.run(box.call("read_file", {"path": "src/a.py"}))
    assert "line1" in outcome.text
    assert "line2" in outcome.text


def test_toolbox_call_list_files(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x\n")
    sandbox = LocalSandbox(tmp_path)
    spec = AgentSpec()
    box = ToolBox(sandbox, spec)
    outcome = asyncio.run(box.call("list_files", {}))
    assert "src/a.py" in outcome.text


def test_toolbox_call_write_file(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    sandbox = LocalSandbox(tmp_path)
    spec = AgentSpec(write_prefixes=("src/",))
    box = ToolBox(sandbox, spec)
    outcome = asyncio.run(box.call("write_file", {"path": "src/new.py", "content": "x = 1\n"}))
    assert "записан" in outcome.text
    assert (tmp_path / "src" / "new.py").read_text() == "x = 1\n"


def test_toolbox_call_edit_file(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("old = 1\n")
    sandbox = LocalSandbox(tmp_path)
    spec = AgentSpec(write_prefixes=("src/",))
    box = ToolBox(sandbox, spec)
    outcome = asyncio.run(box.call("edit_file", {"path": "src/a.py", "old": "old", "new": "new"}))
    assert "правка" in outcome.text
    assert (tmp_path / "src" / "a.py").read_text() == "new = 1\n"


def test_toolbox_call_grep(tmp_path):
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("hello world\n")
    sandbox = LocalSandbox(tmp_path)
    spec = AgentSpec()
    box = ToolBox(sandbox, spec)
    outcome = asyncio.run(box.call("grep", {"pattern": "hello"}))
    assert "src/a.py" in outcome.text
    assert "hello world" in outcome.text
