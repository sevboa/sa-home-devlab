from __future__ import annotations

from dataclasses import replace
from typing import Any

from sa_home_devlab.agent.context import CHARS_PER_TOKEN
from sa_home_devlab.agent.markup import Markup
from sa_home_devlab.agent.notes import AgentNotes
from sa_home_devlab.agent.prompt_en import (
    EN,
    SCRIPT_API_CB_V5_EN,
    SCRIPT_API_CB_V5_RED_EN,
    SCRIPT_API_EN,
    SCRIPT_API_R2_EN,
    SCRIPT_CLIPPED_HINT_CB_V5_EN,
)
from sa_home_devlab.agent.pytest_failures import clip_tail
from sa_home_devlab.agent.readstate import RepeatLog
from sa_home_devlab.agent.remote import SCRIPT_OUTPUT_MAX_CHARS_R2, SCRIPT_RUN_OUTPUT_CHARS_R2
from sa_home_devlab.agent.resources import resources_config
from sa_home_devlab.agent.sandbox import Sandbox, clip_head
from sa_home_devlab.agent.script import (
    SCRIPT_API,
    SCRIPT_API_R2,
    SCRIPT_CLIPPED_HINT,
    SCRIPT_FAILED_HEAD,
    SCRIPT_OUTPUT_CHARS,
    api_stubs,
    parse_reply,
    request_payload,
    worker_argv,
)
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools_base import ControlRequest, StepGate, ToolOutcome, argument
from sa_home_devlab.agent.tools_exec import CommandTools, without_xdist
from sa_home_devlab.agent.tools_host import HostCalls
from sa_home_devlab.agent.tools_schemas import hidden_functions, visible_api

SEARCH_EMPTY = 'функций с таким словом нет; search("") покажет все'
SCRIPT_TOOL_NOTE = (
    "[note] {name} — функция внутри кода, а не инструмент; вызов исполнен как код инструмента "
    "execute. В следующий раз вызывай инструмент execute: в аргументе code строка Python, "
    "в одном коде можно несколько функций"
)
SCRIPT_OUTPUT_WINDOW_SHARE = 0.12
SCRIPT_OUTPUT_MAX_CHARS = 40_000
SCRIPT_NO_OUTPUT = (
    "(скрипт ничего не напечатал и последней строкой не было выражения: выводятся print() "
    "и значение выражения в последней строке)"
)
SCRIPT_STATE_RESET = (
    "[состояние сброшено: процесс скрипта перезапущен, переменные и импорты прошлых вызовов "
    "потеряны]"
)
SCRIPT_BUDGET_MARGIN_S = 20.0


def script_output_chars(
    window_tokens: int, floor: int, ceiling: int = SCRIPT_OUTPUT_MAX_CHARS
) -> int:
    scaled = int(window_tokens * CHARS_PER_TOKEN * SCRIPT_OUTPUT_WINDOW_SHARE)
    return max(floor, min(ceiling, scaled))


class ScriptRunner:
    def __init__(
        self,
        sandbox: Sandbox,
        spec: AgentSpec,
        notes: AgentNotes | None,
        markup: Markup | None,
        repeats: RepeatLog | None,
        commands: CommandTools,
        window_tokens: int,
        remote_r2: bool,
    ) -> None:
        self._sandbox = sandbox
        self._spec = spec
        self._markup = markup
        self._repeats = repeats
        self._commands = commands
        self._window_tokens = window_tokens
        self._remote_r2 = remote_r2
        self._calls = 0
        self.step_gate: StepGate | None = None
        self._host = HostCalls(sandbox, notes, markup, repeats, lambda: self._calls)

    async def as_script(self, name: str, args: dict[str, Any]) -> ToolOutcome:
        code = f"print({name}(**{args!r}))"
        outcome = await self.execute({"code": code})
        note = SCRIPT_TOOL_NOTE.format(name=name)
        return replace(outcome, text=f"{note}\n{outcome.text}")

    async def as_script_expression(self, expression: str) -> ToolOutcome:
        outcome = await self.execute({"code": f"print({expression})"})
        note = SCRIPT_TOOL_NOTE.format(name=expression)
        return replace(outcome, text=f"{note}\n{outcome.text}")

    async def search(self, args: dict[str, Any]) -> str:
        api = SCRIPT_API_EN if self._spec.prompt_lang == EN else SCRIPT_API
        if self._remote_r2:
            api = SCRIPT_API_R2_EN if self._spec.prompt_lang == EN else SCRIPT_API_R2
        elif self._repeats is not None:
            api = SCRIPT_API_CB_V5_RED_EN if self._spec.expect_red else SCRIPT_API_CB_V5_EN
        hidden = hidden_functions(
            allow_ask_owner=self._spec.ask_owner_enabled,
            allow_order_test=self._spec.order_test_enabled,
        )
        return (
            api_stubs(argument(args, "query", str, ""), visible_api(api, hidden)) or SEARCH_EMPTY
        )

    def _script_config(self) -> dict[str, Any]:
        spec = self._spec
        config = {
            "closed": list(spec.forbidden_paths + spec.secret_paths),
            "locked": list(spec.locked_paths),
            "write_prefixes": list(spec.write_prefixes),
            "draft_after_reads": spec.draft_after_reads if spec.write_prefixes else 0,
            "free_reads": list(spec.free_reads),
            "draft_path": spec.draft_path,
            "draft_needs_tests": spec.expect_red,
            "allowed": self._commands.allowed(),
            "test_argv": without_xdist(list(spec.test_argv)),
            "command_timeout": spec.command_timeout_s,
            "test_timeout": spec.narrow_test_timeout_s,
            "budget": spec.script_timeout_s - SCRIPT_BUDGET_MARGIN_S,
            "output_chars": spec.output_chars,
            "markup": self._markup is not None,
            "claude_read": self._repeats is not None,
            "expect_red": spec.expect_red,
            "allow_ask_owner": spec.ask_owner_enabled,
            "allow_order_test": spec.order_test_enabled,
            "write_new_only": spec.write_new_only,
            "resources": resources_config(spec.resources),
        }
        if self._remote_r2:
            config.update(
                compact_tests=True,
                checks=[list(argv) for argv in spec.checks],
                output_chars=max(spec.output_chars, SCRIPT_RUN_OUTPUT_CHARS_R2),
            )
        return config

    async def execute(self, args: dict[str, Any]) -> ToolOutcome:
        self._calls += 1
        if self._markup is None:
            return await self._run_script(args)
        self._markup.begin_call()
        outcome = await self._run_script(args)
        hint = self._markup.after_call(outcome.mutating)
        if hint and outcome.control is None:
            return replace(outcome, text=f"{outcome.text}\n{hint}")
        return outcome

    async def _run_script(self, args: dict[str, Any]) -> ToolOutcome:
        code = argument(args, "code", str)
        timeout_s = self._spec.script_timeout_s
        before = await self._sandbox.changed_digests()
        accepted: list[str] = []
        gate = self.step_gate

        async def serve(request: dict[str, Any]) -> dict[str, Any]:
            return await self._host.serve_call(request, gate, accepted)

        reply = await self._sandbox.session_request(
            worker_argv(self._script_config()), request_payload(code), timeout_s, serve
        )
        mutating = before != await self._sandbox.changed_digests()
        if (reply.timed_out or reply.data is None) and self._repeats is not None:
            self._repeats.reset()
        if reply.timed_out:
            text = f"[таймаут {timeout_s:g} с]\n{SCRIPT_STATE_RESET}"
            return ToolOutcome(text, mutating=mutating)
        if reply.data is None:
            died = f"процесс скрипта завершился ({reply.detail})"
            text = f"{SCRIPT_FAILED_HEAD}\n{died}\n{SCRIPT_STATE_RESET}"
            return ToolOutcome(text, mutating=mutating)
        run = parse_reply(reply.data)
        if self._repeats is not None and run.failed:
            self._repeats.forget_call(self._calls)
        limit = max(self._spec.output_chars, SCRIPT_OUTPUT_CHARS)
        hint = SCRIPT_CLIPPED_HINT
        if self._remote_r2:
            limit = script_output_chars(self._window_tokens, limit, SCRIPT_OUTPUT_MAX_CHARS_R2)
        elif self._repeats is not None:
            limit = script_output_chars(self._window_tokens, limit)
            hint = SCRIPT_CLIPPED_HINT_CB_V5_EN
        if run.failed:
            output = clip_tail(run.output, limit) or SCRIPT_NO_OUTPUT
            return ToolOutcome(
                f"{SCRIPT_FAILED_HEAD}\n{output}",
                mutating=mutating,
                green=run.green,
                tests=run.tests,
            )
        if self._repeats is not None and len(run.output) > limit:
            self._repeats.forget_call(self._calls)
        silent = "" if run.control or accepted else SCRIPT_NO_OUTPUT
        output = clip_head(run.output, limit, hint) or silent
        control = (
            ControlRequest(run.control.tool, run.control.args, run.control.tool)
            if run.control
            else None
        )
        return ToolOutcome(
            output,
            mutating=mutating,
            green=run.green,
            control=control,
            denial=run.denial,
            tests=run.tests,
        )
