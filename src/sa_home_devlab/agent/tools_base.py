from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sa_home_devlab.agent.script import TestCounts

TOOL_LIST_FILES = "list_files"
TOOL_READ_FILE = "read_file"
TOOL_GREP = "grep"
TOOL_EDIT_FILE = "edit_file"
TOOL_WRITE_FILE = "write_file"
TOOL_RUN_COMMAND = "run_command"
TOOL_RUN_TESTS = "run_tests"
TOOL_FINISH = "finish"
TOOL_ASK_OWNER = "ask_owner"
TOOL_ORDER_TEST = "order_test"
TOOL_STEP_DONE = "step_done"
TOOL_SEARCH = "search"
TOOL_EXECUTE = "execute"
READ_ONLY_TOOLS = frozenset({TOOL_LIST_FILES, TOOL_READ_FILE, TOOL_GREP, TOOL_SEARCH})
MUTATING_TOOLS = frozenset({TOOL_EDIT_FILE, TOOL_WRITE_FILE, TOOL_RUN_COMMAND})
StepGate = Callable[[dict[str, Any]], Awaitable[str]]
PLAIN_TOOLS = frozenset(
    {TOOL_LIST_FILES, TOOL_READ_FILE, TOOL_GREP, TOOL_EDIT_FILE, TOOL_WRITE_FILE}
    | {TOOL_RUN_COMMAND, TOOL_RUN_TESTS, TOOL_STEP_DONE, TOOL_ASK_OWNER, TOOL_FINISH}
)


class ToolError(Exception):
    pass


@dataclass(frozen=True)
class ControlRequest:
    tool: str
    args: dict[str, str]
    label: str


@dataclass(frozen=True)
class ToolOutcome:
    text: str
    mutating: bool = False
    green: bool | None = None
    control: ControlRequest | None = None
    denial: str | None = None
    tests: TestCounts | None = None


def argument(args: dict[str, Any], key: str, kind: type, default: Any = None) -> Any:
    value = args.get(key, default)
    if value is None and default is None and kind is not int:
        raise ToolError(f"не хватает аргумента {key}")
    if value is not None and not isinstance(value, kind):
        raise ToolError(f"аргумент {key}: ожидается {kind.__name__}")
    return value
