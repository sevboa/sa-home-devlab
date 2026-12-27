from __future__ import annotations

import re
import shlex
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import Any

from sa_home_devlab.agent.sandbox import Sandbox, safe_relative
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools_base import ToolError, ToolOutcome, argument

XDIST_VALUE_FLAGS = frozenset({"-n", "--numprocesses"})
XDIST_INLINE = re.compile(r"^(-n.+|--numprocesses=.+)$")


def changed_test_files(digests: Mapping[str, str]) -> list[str]:
    return sorted(
        path
        for path, digest in digests.items()
        if digest and is_test_file(PurePosixPath(path).name)
    )


def is_test_file(name: str) -> bool:
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def without_xdist(argv: list[str]) -> list[str]:
    kept: list[str] = []
    skip_value = False
    for arg in argv:
        if skip_value:
            skip_value = False
        elif arg in XDIST_VALUE_FLAGS:
            skip_value = True
        elif not XDIST_INLINE.match(arg):
            kept.append(arg)
    return kept


class CommandTools:
    def __init__(self, sandbox: Sandbox, spec: AgentSpec) -> None:
        self._sandbox = sandbox
        self._spec = spec

    async def run_command(self, args: dict[str, Any]) -> str:
        try:
            argv = shlex.split(argument(args, "command", str))
        except ValueError as exc:
            raise ToolError(f"команда не разобрана: {exc}") from exc
        if not any(argv[: len(allowed)] == allowed for allowed in self.allowed()):
            raise ToolError(
                f"команда не разрешена; разрешены: {', '.join(self._spec.allowed_commands)}"
            )
        result = await self._sandbox.exec(argv, self._spec.command_timeout_s)
        return result.summary(self._spec.output_chars, self._spec.command_timeout_s)

    def allowed(self) -> list[list[str]]:
        return [shlex.split(entry) for entry in self._spec.allowed_commands if entry.strip()]

    async def run_tests(self, args: dict[str, Any]) -> ToolOutcome:
        if not self._spec.test_argv:
            raise ToolError("команда тестов не задана")
        tokens = argument(args, "paths", str, "").split()
        if not tokens:
            raise ToolError("paths обязателен: укажи свои тесты, весь набор проверит finish")
        if any(t.startswith("-") for t in tokens):
            raise ToolError("paths — только пути тестов, без флагов pytest")
        paths = [safe_relative(t) for t in tokens]
        argv = without_xdist([*self._spec.test_argv, *paths])
        timeout_s = self._spec.narrow_test_timeout_s
        result = await self._sandbox.exec(argv, timeout_s)
        text = result.summary(self._spec.output_chars, timeout_s)
        return ToolOutcome(text, green=result.ok)
