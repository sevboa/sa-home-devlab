from __future__ import annotations

import sys
from pathlib import Path

import pytest

from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_RUN_COMMAND, TOOL_RUN_TESTS, ToolError
from tests.unit.test_devlab_agent import toolbox


async def test_command_timeout_reported(tmp_path):
    spec = AgentSpec(allowed_commands=("sleep",), command_timeout_s=0.2)
    box = ToolBox(LocalSandbox(tmp_path), spec)
    outcome = await box.call(TOOL_RUN_COMMAND, {"command": "sleep 5"})
    assert outcome.text.startswith("[таймаут 0.2 с]")


ECHO_ARGV = (sys.executable, "-c", "import sys; print('ARGS', sys.argv[1:])")


async def test_run_tests_paths_narrow_the_run(tmp_path):
    box = toolbox(tmp_path, test_argv=ECHO_ARGV)
    narrow = await box.call(TOOL_RUN_TESTS, {"paths": "tests/unit/a.py  tests/b.py"})
    assert "ARGS ['tests/unit/a.py', 'tests/b.py']" in narrow.text
    assert narrow.green is True


@pytest.mark.parametrize(
    "xdist",
    [
        ("-n", "auto"),
        ("-n=auto",),
        ("-nauto",),
        ("-n4",),
        ("--numprocesses", "4"),
        ("--numprocesses=4",),
    ],
)
async def test_run_tests_narrow_strips_xdist(tmp_path, xdist):
    box = toolbox(
        tmp_path,
        test_argv=("echo", "pytest", "-q", *xdist, "-x"),
        test_timeout_s=3600.0,
        narrow_test_timeout_s=120.0,
    )
    narrow = await box.call(TOOL_RUN_TESTS, {"paths": "tests/unit/a.py"})
    assert "pytest -q -x tests/unit/a.py" in narrow.text


class ExecSpySandbox(LocalSandbox):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.exec_calls = 0

    async def exec(self, argv, timeout_s):
        self.exec_calls += 1
        return await super().exec(argv, timeout_s)


@pytest.mark.parametrize("args", [{}, {"paths": "  "}])
async def test_run_tests_without_paths_rejected(tmp_path, args):
    sandbox = ExecSpySandbox(tmp_path)
    box = ToolBox(
        sandbox,
        AgentSpec(
            test_argv=ECHO_ARGV,
            test_timeout_s=3600.0,
            narrow_test_timeout_s=120.0,
        ),
    )
    with pytest.raises(ToolError, match="paths обязателен"):
        await box.call(TOOL_RUN_TESTS, args)
    assert sandbox.exec_calls == 0


async def test_run_tests_paths_outside_root_rejected(tmp_path):
    box = toolbox(tmp_path, test_argv=ECHO_ARGV)
    with pytest.raises(ToolError):
        await box.call(TOOL_RUN_TESTS, {"paths": "../x.py"})


async def test_run_tests_paths_reject_flags(tmp_path):
    box = toolbox(tmp_path, test_argv=ECHO_ARGV)
    with pytest.raises(ToolError, match="без флагов"):
        await box.call(TOOL_RUN_TESTS, {"paths": "tests/a.py --co"})
