from __future__ import annotations

import ast
import hashlib
import json
from collections.abc import Collection
from dataclasses import replace
from typing import Any

from sa_home_devlab.agent.markup import STYLE_CB_V4, Markup
from sa_home_devlab.agent.notes import AgentNotes
from sa_home_devlab.agent.prompt_en import EN
from sa_home_devlab.agent.readstate import STYLE_CB_V5, RepeatLog
from sa_home_devlab.agent.remote import REMOTE_R2
from sa_home_devlab.agent.sandbox import Sandbox, SandboxPathError, safe_relative
from sa_home_devlab.agent.script import ASK_OWNER_DENIED, ASK_OWNER_PROFILE_DENIED, api_functions
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools_base import (
    MUTATING_TOOLS,
    PLAIN_TOOLS,
    TOOL_EDIT_FILE,
    TOOL_EXECUTE,
    TOOL_GREP,
    TOOL_LIST_FILES,
    TOOL_ORDER_TEST,
    TOOL_READ_FILE,
    TOOL_RUN_COMMAND,
    TOOL_RUN_TESTS,
    TOOL_SEARCH,
    TOOL_WRITE_FILE,
    ControlRequest,
    StepGate,
    ToolError,
    ToolOutcome,
    argument,
)
from sa_home_devlab.agent.tools_exec import CommandTools
from sa_home_devlab.agent.tools_fs import FileTools
from sa_home_devlab.agent.tools_schemas import (
    EXECUTE_DEFINITION,
    EXECUTE_DEFINITION_CB_V5,
    EXECUTE_DEFINITION_CB_V5_NO_ASK,
    EXECUTE_DEFINITION_CB_V5_RED,
    EXECUTE_DEFINITION_EN,
    EXECUTE_DEFINITION_EN_NO_ASK,
    EXECUTE_DEFINITION_NO_ASK,
    EXECUTE_DEFINITION_R2,
    EXECUTE_DEFINITION_R2_EN,
    EXECUTE_DEFINITION_R2_EN_NO_ASK,
    EXECUTE_DEFINITION_R2_NO_ASK,
    SEARCH_DEFINITION,
    SEARCH_DEFINITION_EN,
    TOOL_DEFINITIONS,
    TOOL_DEFINITIONS_NO_ASK,
)
from sa_home_devlab.agent.tools_script import ScriptRunner

SCRIPT_ONLY_TEXT = (
    f"в режиме скрипта этого инструмента нет: код выполняет {TOOL_EXECUTE}, "
    f"функции API перечисляет {TOOL_SEARCH}"
)
UNKNOWN_TOOL_TEXT = "инструмента {name!r} нет; есть: {names}"
UNKNOWN_TOOL_EXAMPLE = f"; код идёт строкой Python в аргументе code инструмента {TOOL_EXECUTE}"
READ_MIN_LINES = 200
READ_MAX_LINES_CAP = 2000
READ_TOKENS_PER_LINE = 60
ORDER_TEST_ORDERED = "заказ теста {path} принят: задание закрыто, хаб перезапустит проверяющее его задание"
SCRIPT_EXECUTE_NOTE = (
    "[note] {name} — это записано как имя инструмента; строка исполнена как код инструмента "
    "execute. В следующий раз вызывай инструмент execute: в аргументе code строка Python, "
    "в одном коде можно несколько функций"
)


def read_max_lines(window_tokens: int) -> int:
    return max(READ_MIN_LINES, min(READ_MAX_LINES_CAP, window_tokens // READ_TOKENS_PER_LINE))


class ToolBox:
    def __init__(
        self,
        sandbox: Sandbox,
        spec: AgentSpec,
        read_lines: int = READ_MIN_LINES,
        notes: AgentNotes | None = None,
        window_tokens: int = 0,
    ) -> None:
        self._notes = notes
        self._sandbox = sandbox
        self._spec = spec
        self._remote_r2 = spec.code_mode and spec.remote_style == REMOTE_R2
        cb_v4 = spec.code_mode and spec.prompt_style == STYLE_CB_V4 and not self._remote_r2
        self._markup = Markup() if cb_v4 else None
        cb_v5 = spec.code_mode and spec.prompt_style == STYLE_CB_V5 and not self._remote_r2
        self._repeats = RepeatLog() if cb_v5 else None
        self._files = FileTools(sandbox, spec, read_lines)
        self._commands = CommandTools(sandbox, spec)
        self._script = ScriptRunner(
            sandbox,
            spec,
            notes,
            self._markup,
            self._repeats,
            self._commands,
            window_tokens,
            self._remote_r2,
        )
        self._script_names = api_functions(
            claude_read=self._repeats is not None,
            compact=self._remote_r2,
            allow_ask_owner=spec.ask_owner_enabled,
        )
        self._handlers = {
            TOOL_LIST_FILES: self._files.list_files,
            TOOL_READ_FILE: self._files.read_file,
            TOOL_GREP: self._files.grep,
            TOOL_EDIT_FILE: self._files.edit_file,
            TOOL_WRITE_FILE: self._files.write_file,
            TOOL_RUN_COMMAND: self._commands.run_command,
            TOOL_RUN_TESTS: self._commands.run_tests,
            TOOL_ORDER_TEST: self._order_test,
        }
        if spec.code_mode:
            self._handlers = {TOOL_SEARCH: self._script.search, TOOL_EXECUTE: self._script.execute}

    def notes_text(self) -> str:
        if self._repeats is not None:
            return self._notes.block_text() if self._notes is not None else ""
        own = self._notes.text() if self._notes is not None else ""
        return self._markup.block(own) if self._markup is not None else own

    async def open_segment(self, task: str) -> None:
        if self._markup is not None:
            await self._markup.open_segment(self._sandbox, task)

    def close_steps(self, closed: Collection[int]) -> None:
        if self._markup is not None:
            self._markup.close_steps(closed)

    def reset_reads(self) -> None:
        if self._repeats is not None:
            self._repeats.reset()

    @property
    def code_mode(self) -> bool:
        return self._spec.code_mode

    @property
    def ask_owner_enabled(self) -> bool:
        return self._spec.ask_owner_enabled

    @property
    def ask_owner_denied_text(self) -> str:
        return ASK_OWNER_DENIED if self._spec.expect_red else ASK_OWNER_PROFILE_DENIED

    @property
    def definitions(self) -> list[dict[str, Any]]:
        if self._remote_r2:
            if self._spec.prompt_lang == EN:
                execute = (
                    EXECUTE_DEFINITION_R2_EN
                    if self._spec.ask_owner_enabled
                    else EXECUTE_DEFINITION_R2_EN_NO_ASK
                )
                return [SEARCH_DEFINITION_EN, execute]
            execute = (
                EXECUTE_DEFINITION_R2
                if self._spec.ask_owner_enabled
                else EXECUTE_DEFINITION_R2_NO_ASK
            )
            return [SEARCH_DEFINITION, execute]
        if self._repeats is not None:
            if self._spec.expect_red:
                return [SEARCH_DEFINITION_EN, EXECUTE_DEFINITION_CB_V5_RED]
            if not self._spec.ask_owner_enabled:
                return [SEARCH_DEFINITION_EN, EXECUTE_DEFINITION_CB_V5_NO_ASK]
            return [SEARCH_DEFINITION_EN, EXECUTE_DEFINITION_CB_V5]
        if self._spec.code_mode:
            if self._spec.prompt_lang == EN:
                execute = (
                    EXECUTE_DEFINITION_EN
                    if self._spec.ask_owner_enabled
                    else EXECUTE_DEFINITION_EN_NO_ASK
                )
                return [SEARCH_DEFINITION_EN, execute]
            execute = (
                EXECUTE_DEFINITION
                if self._spec.ask_owner_enabled
                else EXECUTE_DEFINITION_NO_ASK
            )
            return [SEARCH_DEFINITION, execute]
        return TOOL_DEFINITIONS if self._spec.ask_owner_enabled else TOOL_DEFINITIONS_NO_ASK

    def knows(self, name: str) -> bool:
        if self._spec.code_mode and (name in self._script_names or name in PLAIN_TOOLS):
            return True
        if self._spec.code_mode and (
            self._execute_expression(name) is not None or self._call_expression(name) is not None
        ):
            return True
        return name in self._handlers

    def script_code(self, name: str, args: dict[str, Any]) -> str | None:
        if name == TOOL_EXECUTE:
            code = args.get("code")
            return code if isinstance(code, str) else None
        if self._spec.code_mode and not args:
            return self._execute_expression(name) or self._call_expression(name)
        return None

    def _execute_expression(self, name: str) -> str | None:
        if "(" not in name:
            return None
        try:
            tree = ast.parse(name.strip(), mode="eval")
        except (SyntaxError, ValueError):
            return None
        call = tree.body
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id == TOOL_EXECUTE
        ):
            return None
        values = [*call.args, *(keyword.value for keyword in call.keywords)]
        if len(values) != 1 or any(keyword.arg != "code" for keyword in call.keywords):
            return None
        value = values[0]
        if isinstance(value, ast.Constant) and isinstance(value.value, str):
            return value.value
        return None

    def _call_expression(self, name: str) -> str | None:
        if "(" not in name:
            return None
        try:
            tree = ast.parse(name.strip(), mode="eval")
        except (SyntaxError, ValueError):
            return None
        call = tree.body
        if not (
            isinstance(call, ast.Call)
            and isinstance(call.func, ast.Name)
            and call.func.id in self._script_names
        ):
            return None
        return name.strip()

    def unknown_text(self, name: str) -> str:
        names = ", ".join(definition["function"]["name"] for definition in self.definitions)
        text = UNKNOWN_TOOL_TEXT.format(name=name, names=names)
        return text + UNKNOWN_TOOL_EXAMPLE if self._spec.code_mode else text

    async def tree_fingerprint(self) -> str:
        changed = await self._sandbox.changed_digests()
        return hashlib.sha256(json.dumps(changed, sort_keys=True).encode()).hexdigest()

    async def call(
        self, name: str, args: dict[str, Any], step_gate: StepGate | None = None
    ) -> ToolOutcome:
        self._script.step_gate = step_gate
        if self._spec.code_mode and name in self._script_names:
            return await self._script.as_script(name, args)
        if self._spec.code_mode and not args:
            code = self._execute_expression(name)
            if code is not None:
                outcome = await self._script.execute({"code": code})
                note = SCRIPT_EXECUTE_NOTE.format(name=name.strip())
                return replace(outcome, text=f"{note}\n{outcome.text}")
        expression = self._call_expression(name) if self._spec.code_mode and not args else None
        if expression is not None:
            return await self._script.as_script_expression(expression)
        if self._spec.code_mode and name in PLAIN_TOOLS:
            raise ToolError(SCRIPT_ONLY_TEXT)
        handler = self._handlers.get(name)
        if handler is None:
            raise ToolError(self.unknown_text(name))
        try:
            result = await handler(args)
        except SandboxPathError as exc:
            raise ToolError(str(exc)) from exc
        if isinstance(result, ToolOutcome):
            return result
        return ToolOutcome(result, mutating=name in MUTATING_TOOLS)

    async def _order_test(self, args: dict[str, Any]) -> ToolOutcome:
        path = safe_relative(argument(args, "path", str))
        reason = str(argument(args, "reason", str)).strip()
        if not reason:
            raise ToolError("reason обязателен: скажи, что не так с тестом")
        return ToolOutcome(
            ORDER_TEST_ORDERED.format(path=path),
            control=ControlRequest(
                TOOL_ORDER_TEST,
                {"path": path, "reason": reason},
                TOOL_ORDER_TEST,
            ),
        )
