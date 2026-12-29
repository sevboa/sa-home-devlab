from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable
from typing import Any

from sa_home_devlab.agent.context import (
    RequestSize,
    estimate_tokens,
    fold_old_results,
    pinned_report,
    set_notes_block,
    task_text,
)
from sa_home_devlab.agent.dialog import Dialog
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop_cranes import (
    CODE_REPEAT_TURN,
    READ_DENIAL_HEAD,
    READ_DENIAL_LIMIT,
    READ_DENIAL_REASON,
    REPEAT_REASON,
    REPEAT_SKIPPED,
    REPEAT_TURN,
    REPEAT_TURNS,
    TEXT_CALL_TEXT,
    RepeatGuard,
    call_label,
    output_shown,
    red_streak,
)
from sa_home_devlab.agent.loop_finish import ASK_SKIPPED, Finisher
from sa_home_devlab.agent.loop_state import (
    AgentLimits,
    AgentResult,
    AgentStatus,
    ChangeListener,
    Crane,
    Segment,
    SpendMeter,
    StepListener,
    TokenMeter,
)
from sa_home_devlab.agent.loop_trace import TRACE_TEXT_CHARS, LoopJournal
from sa_home_devlab.agent.markup import task_steps
from sa_home_devlab.agent.model import (
    ChatModel,
    ModelError,
    ModelReply,
    PaidFreeModelError,
    ToolCall,
)
from sa_home_devlab.agent.sandbox import SandboxPathError
from sa_home_devlab.agent.tools import UNKNOWN_TOOL_EXAMPLE, ToolBox
from sa_home_devlab.agent.tools_base import (
    READ_ONLY_TOOLS,
    TOOL_ASK_OWNER,
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_ORDER_TEST,
    TOOL_STEP_DONE,
    ControlRequest,
    ToolError,
)
from sa_home_devlab.agent.trace import TraceSink
from sa_home_devlab.agent.unsaved_thinking import unsaved_thinking_note

log = logging.getLogger(__name__)

NUDGE_TEXT = (
    "Ответ без вызова инструмента не выполняется: работа идёт только вызовами инструментов, "
    f"задание закрывает {TOOL_FINISH}."
)
CODE_NUDGE_TEXT = (
    "Ответ без вызова инструмента не выполняется: код выполняется только вызовом execute, "
    'задание закрывает finish("итог") внутри него.'
)
TEXT_CALL = re.compile(r"<tool_call>|^\s*[A-Za-z_]\w*\s*\(", re.MULTILINE)
FINISH_NUDGE = (
    "Ты несколько шагов без правок после зелёного прогона. "
    "Если работа закончена — вызови finish, иначе продолжай правки."
)
CODE_COUNTER = "[вызов {number} · контекст {thousands} тыс. токенов]"
CRANE_QUESTION = (
    "Стоп-кран: {reason}. Продолжить (тогда выдаётся новый отрезок лимитов) или остановить?"
)
PARK_QUESTION = (
    "Парковка исполнителя: агент остановлен между вызовами модели и продолжит сам. Остановить?"
)
PARK_REASON = "парковка исполнителя"
PLAN_FINISHED_ON_REPEAT = (
    "План в plans/ прошёл проверку стража; модель повторяла вызовы вместо finish(), "
    "задание завершено средой."
)
OVERFLOW_REASON = (
    "{pinned}, схемы инструментов {tools} ток.; бюджет диалога {budget} ток. "
    "при окне {window} ток.: "
    "сократи [agent] rules или task.md"
)


class AgentLoop:
    def __init__(
        self,
        model: ChatModel,
        tools: ToolBox,
        guard: FinishGuard,
        limits: AgentLimits | None = None,
        on_change: ChangeListener | None = None,
        on_step: StepListener | None = None,
        spend: SpendMeter | None = None,
        tokens: TokenMeter | None = None,
        trace: TraceSink | None = None,
        clock: Callable[[], float] = time.monotonic,
        overflow_hint: str = "",
        on_fold: Callable[[], None] | None = None,
        on_segment: Callable[[int, int, int], None] | None = None,
        park: Callable[[], bool] | None = None,
    ) -> None:
        self._on_fold = on_fold
        self._on_segment = on_segment
        self._park = park
        self._model = model
        self._tools = tools
        self._guard = guard
        self._limits = limits or AgentLimits()
        self._on_change = on_change
        self._spend = spend
        self._tokens = tokens
        self._clock = clock
        self._overflow_hint = overflow_hint
        self._script_calls = 0
        self._journal = LoopJournal(trace)
        self._finisher = Finisher(guard, tools, on_step)
        self._repeat_guard = RepeatGuard(self._limits, tools)

    def _result(self, status: AgentStatus, seg: Segment, **fields: Any) -> AgentResult:
        crane = fields.get("crane")
        self._journal.emit(
            event="end",
            status=status.value,
            reason=str(fields.get("reason", ""))[:TRACE_TEXT_CHARS],
            crane=crane.value if crane else None,
            steps=seg.steps,
        )
        return AgentResult(
            status,
            steps=seg.steps,
            tokens_in=seg.tokens_in,
            tokens_out=seg.tokens_out,
            **fields,
        )

    def _crane_result(
        self, seg: Segment, messages: list[dict[str, Any]], crane: Crane, reason: str
    ) -> AgentResult:
        question = CRANE_QUESTION.format(reason=reason)
        return self._result(
            AgentStatus.ASKED,
            seg,
            reason=reason,
            dialog=Dialog(messages=messages, question=question),
            crane=crane,
        )

    def _crane(self, seg: Segment) -> tuple[Crane, str] | None:
        limits = self._limits
        if limits.max_red_runs and seg.red_runs >= limits.max_red_runs:
            return Crane.RED_RUNS, f"{seg.red_runs} красных прогонов тестов подряд без улучшения"
        if seg.read_denials >= READ_DENIAL_LIMIT:
            return Crane.REPEAT, READ_DENIAL_REASON
        if seg.steps >= limits.max_steps:
            return Crane.STEPS, f"исчерпан лимит шагов {limits.max_steps}"
        if self._clock() - seg.started >= limits.max_wall_s:
            return Crane.WALL, f"исчерпан бюджет времени {limits.max_wall_s:g} с"
        if self._spend is not None and self._spend() >= limits.max_cost_usd:
            return Crane.COST, f"исчерпан потолок расхода ${limits.max_cost_usd:g}"
        spent_tokens = self._tokens() if self._tokens else seg.tokens_in + seg.tokens_out
        if limits.max_tokens and spent_tokens >= limits.max_tokens:
            return Crane.TOKENS, f"исчерпан потолок токенов {limits.max_tokens}"
        return None

    async def run(self, system: str, task: str, resume: Dialog | None = None) -> AgentResult:
        limits = self._limits
        messages: list[dict[str, Any]] = (
            resume.resumed_messages()
            if resume is not None
            else [{"role": "system", "content": system}, {"role": "user", "content": task}]
        )
        seg = Segment(messages, self._clock())
        opening = task_text(messages)
        await self._tools.open_segment(opening)
        set_notes_block(messages, self._tools.notes_text())
        self._finisher.task_steps = [number for number, _ in task_steps(opening)]
        self._journal.emit(event="start", resumed=resume is not None)
        tools_tokens = estimate_tokens(self._tools.definitions)
        request_limit = limits.context_tokens - limits.reply_tokens
        budget = request_limit - tools_tokens
        request_size = RequestSize(budget, request_limit)
        while True:
            crane = self._crane(seg)
            if crane is not None:
                return self._crane_result(seg, messages, *crane)
            if self._park is not None and self._park():
                return self._result(
                    AgentStatus.ASKED,
                    seg,
                    reason=PARK_REASON,
                    dialog=Dialog(messages=messages, question=PARK_QUESTION, parked=True),
                    crane=Crane.PARK,
                )
            before = window = request_size.tokens(messages)
            crowded = not request_size.fits(messages)
            if crowded:
                window = fold_old_results(
                    messages,
                    budget,
                    limits.keep_recent,
                    self._tools.notes_text,
                    self._tools.reset_reads,
                    crowded=True,
                )
                request_size.forget()
            if self._on_fold is not None and window < before:
                self._on_fold()
            if crowded and window > budget:
                return self._result(
                    AgentStatus.CONTEXT_OVERFLOW,
                    seg,
                    reason=OVERFLOW_REASON.format(
                        pinned=pinned_report(messages),
                        tools=tools_tokens,
                        budget=budget,
                        window=limits.context_tokens,
                    )
                    + self._overflow_hint,
                )
            if (
                limits.finish_nudge_after
                and seg.green_run_steps >= limits.finish_nudge_after
                and seg.edits_since_green == 0
                and not seg.nudged
            ):
                seg.nudged = True
                messages.append({"role": "user", "content": FINISH_NUDGE})
            self._begin_step(seg)
            asked_at = self._clock()
            quick = bool(limits.quick_params) and seg.steps <= limits.quick_steps
            extra = {**limits.params, **(limits.quick_params if quick else {})}
            if limits.reply_cap_tokens:
                extra = {**extra, "max_tokens": limits.reply_cap_tokens}
            try:
                reply = await (
                    self._model.complete(messages, self._tools.definitions, extra=extra)
                    if extra
                    else self._model.complete(messages, self._tools.definitions)
                )
            except PaidFreeModelError as exc:
                return self._crane_result(seg, messages, Crane.PAID_FREE, str(exc))
            except ModelError as exc:
                return self._result(AgentStatus.MODEL_FAILED, seg, reason=str(exc))
            model_s = round(self._clock() - asked_at, 2)
            seg.tokens_in += reply.tokens_in
            seg.context_tokens = reply.tokens_in
            seg.tokens_out += reply.tokens_out
            messages.append(reply.as_message())
            request_size.measure(reply.tokens_in, messages[-1])
            if not reply.tool_calls:
                result = self._idle_reply(
                    seg, reply, messages, window, window < before, model_s, quick
                )
                if result is not None:
                    return result
                continue
            seg.idle = 0
            self._repeat_guard.collapse_text_calls(messages)
            reply_index = len(messages) - 1
            notes_before = self._tools.own_notes_text()
            finished = await self._handle_calls(reply.tool_calls, seg)
            if self._tools.code_mode and finished is None and seg.asked is None:
                saved = seg.saved or self._tools.own_notes_text() != notes_before
                self._append_to_last_result(
                    seg, unsaved_thinking_note(reply, saved, self._tools.prompt_lang)
                )
            self._journal.step(seg, reply, window, window < before, model_s, quick)
            result = await self._after_calls(seg, messages, reply_index, reply, finished)
            if result is not None:
                return result

    def _append_to_last_result(self, seg: Segment, note: str) -> None:
        if note:
            seg.messages[-1]["content"] += f"\n{note}"

    def _begin_step(self, seg: Segment) -> None:
        seg.steps += 1
        if self._on_segment is not None:
            self._on_segment(seg.steps, self._limits.max_steps, self._limits.max_tokens)
        if seg.green_run_steps >= 0:
            seg.green_run_steps += 1
        else:
            seg.green_run_steps = -1
        seg.calls = []
        seg.skipped = 0
        seg.saved = False
        seg.repeat_reason = None
        seg.near_hit = False
        seg.repeated = 0

    def _idle_reply(
        self,
        seg: Segment,
        reply: ModelReply,
        messages: list[dict[str, Any]],
        window: int,
        folded: bool,
        model_s: float,
        quick: bool,
    ) -> AgentResult | None:
        self._journal.step(seg, reply, window, folded, model_s, quick)
        seg.idle += 1
        if seg.idle > self._limits.max_idle_replies:
            return self._result(
                AgentStatus.STUCK,
                seg,
                reason=f"модель {seg.idle} раз ответила без инструментов",
            )
        messages.append({"role": "user", "content": self._nudge(reply.content)})
        return None

    async def _after_calls(
        self,
        seg: Segment,
        messages: list[dict[str, Any]],
        reply_index: int,
        reply: ModelReply,
        finished: str | None,
    ) -> AgentResult | None:
        if (
            finished is None
            and seg.repeat_reason is None
            and seg.asked is None
            and seg.repeated == len(reply.tool_calls)
        ):
            self._repeat_guard.collapse_repeat(messages, reply_index, seg)
            return None
        if finished is not None:
            return self._result(AgentStatus.FINISHED, seg, summary=finished)
        if seg.repeat_reason is not None:
            if self._guard.plan_check and not await self._guard.verify():
                return self._result(
                    AgentStatus.FINISHED, seg, summary=PLAN_FINISHED_ON_REPEAT
                )
            if seg.near_hit:
                template = CODE_REPEAT_TURN if self._tools.code_mode else REPEAT_TURN
                messages.append(
                    {"role": "user", "content": template.format(number=seg.near_number)}
                )
            return self._crane_result(seg, messages, Crane.REPEAT, seg.repeat_reason)
        if seg.asked is not None:
            question, call_id = seg.asked
            return self._result(
                AgentStatus.ASKED,
                seg,
                reason=question,
                dialog=Dialog(messages=messages, question=question, call_id=call_id),
            )
        return None

    def _nudge(self, content: str | None) -> str:
        if TEXT_CALL.search(content or ""):
            return TEXT_CALL_TEXT + (UNKNOWN_TOOL_EXAMPLE if self._tools.code_mode else "")
        return CODE_NUDGE_TEXT if self._tools.code_mode else NUDGE_TEXT

    async def _handle_calls(self, calls: tuple[ToolCall, ...], seg: Segment) -> str | None:
        for index, call in enumerate(calls):
            text, summary = await self._execute(call, seg)
            self._journal.note_call(call, text, seg)
            if seg.repeat_reason is not None:
                seg.skipped = len(calls) - index - 1
                seg.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
                for skipped in calls[index + 1 :]:
                    seg.messages.append(
                        {"role": "tool", "tool_call_id": skipped.id, "content": REPEAT_SKIPPED}
                    )
                return None
            if seg.asked is not None:
                seg.asked = (seg.asked[0], call.id)
                seg.skipped = len(calls) - index - 1
                for skipped in calls[index + 1 :]:
                    seg.messages.append(
                        {"role": "tool", "tool_call_id": skipped.id, "content": ASK_SKIPPED}
                    )
                return None
            seg.messages.append({"role": "tool", "tool_call_id": call.id, "content": text})
            if summary is not None:
                return summary
        return None

    async def _execute(self, call: ToolCall, seg: Segment) -> tuple[str, str | None]:
        try:
            args = json.loads(call.arguments)
        except ValueError:
            return "ошибка: аргументы не являются JSON", None
        if not isinstance(args, dict):
            return "ошибка: аргументы должны быть JSON-объектом", None
        if call.name == TOOL_FINISH:
            return await self._finisher.finish(args, seg)
        if call.name == TOOL_STEP_DONE:
            return await self._finisher.step_done(args, seg), None
        if call.name == TOOL_ASK_OWNER:
            if not getattr(self._tools, "ask_owner_enabled", True):
                denied = getattr(self._tools, "ask_owner_denied_text", "ask_owner недоступен")
                return f"ошибка: {denied}", None
            return self._finisher.ask(args, seg), None
        if not self._tools.knows(call.name):
            return self._repeat_guard.unknown_tool(call.name, seg), None
        seg.unknown_calls = 0
        repeats, entry = await self._repeat_guard.count_repeats(call, args, seg)
        if self._repeat_guard.count_near(call, args, seg):
            seg.near_hit = True
            seg.repeat_reason = REPEAT_REASON.format(call=call_label(call.name, args))
            return REPEAT_SKIPPED, None
        if repeats and entry in seg.first_numbers and output_shown(seg, entry):
            if repeats + 1 >= self._limits.max_repeats + REPEAT_TURNS:
                seg.repeat_reason = REPEAT_REASON.format(call=call_label(call.name, args))
                return REPEAT_SKIPPED, None
            seg.repeated += 1
            seg.turn_number = seg.first_numbers[entry]
            template = CODE_REPEAT_TURN if self._tools.code_mode else REPEAT_TURN
            return template.format(number=seg.turn_number), None
        seg.denial = None
        text, summary = await self._run_tool(call, args, seg)
        self._repeat_guard.note_near_output(text, seg)
        if call.name not in READ_ONLY_TOOLS:
            seg.tree_fingerprint = None
        repeated = self._repeat_guard.denial_repeat(seg, entry)
        if repeated is not None:
            return repeated, None
        number = seg.steps
        if call.name == TOOL_EXECUTE:
            self._script_calls += 1
            number = self._script_calls
            counter = CODE_COUNTER.format(number=number, thousands=round(seg.context_tokens / 1000))
            text = f"{text}\n{counter}" if text else counter
        seg.first_numbers[entry] = number
        seg.first_calls[entry] = call.id
        if seg.denial is not None:
            seg.denials[(seg.denial, entry[1])] = (number, 0)
        if seg.near_count == 1:
            seg.near_number = number
        return text, summary

    async def _run_tool(
        self, call: ToolCall, args: dict[str, Any], seg: Segment
    ) -> tuple[str, str | None]:
        try:
            outcome = await self._tools.call(
                call.name,
                args,
                step_gate=lambda step_args: self._finisher.check_step(step_args, seg),
            )
        except ToolError as exc:
            return f"ошибка: {exc}", None
        except (OSError, SandboxPathError, RuntimeError) as exc:
            log.warning("Инструмент %s упал: %s", call.name, type(exc).__name__)
            return f"ошибка инструмента: {type(exc).__name__}: {exc}", None
        if outcome.green is not None:
            seg.red_runs = red_streak(seg, outcome.green, outcome.tests)
            if outcome.green:
                seg.green_run_steps = 0
                seg.edits_since_green = 0
                seg.nudged = False
        seg.denial = outcome.denial
        if seg.denial is not None and seg.denial.startswith(READ_DENIAL_HEAD):
            seg.read_denials += 1
        if outcome.mutating or outcome.green is not None:
            seg.read_denials = 0
            seg.saved = True
        if outcome.mutating:
            seg.edits_since_green += 1
            if self._on_change is not None:
                await self._on_change(f"{call.name}: {(outcome.text.splitlines() or [''])[0]}")
        if outcome.control is None:
            return outcome.text, None
        return await self._close_from_script(outcome.text, outcome.control, seg)

    async def _close_from_script(
        self, text: str, control: ControlRequest, seg: Segment
    ) -> tuple[str, str | None]:
        summary = None
        if control.tool == TOOL_FINISH:
            result, summary = await self._finisher.finish(control.args, seg)
        elif control.tool == TOOL_ORDER_TEST:
            result, summary = await self._finisher.order_test(control.args)
        else:
            result = self._finisher.ask(control.args, seg)
        parts = [text, f"{control.label}: {result}" if result else ""]
        return "\n".join(part for part in parts if part), summary
