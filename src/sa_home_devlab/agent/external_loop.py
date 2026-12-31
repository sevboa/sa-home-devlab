from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sa_home_devlab.agent.dialog import ANSWER_PREFIX, Dialog
from sa_home_devlab.agent.external_contract import (
    ASK_QUESTION_TOOL,
    DeleteFile,
    ExternalAgent,
    ExternalEvent,
    ExternalTurnRequest,
    extract_delete_paths,
    extract_marker_question,
    extract_tool_question,
)
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import CRANE_QUESTION, PARK_QUESTION, PARK_REASON
from sa_home_devlab.agent.loop_finish import Finisher
from sa_home_devlab.agent.loop_state import (
    AgentLimits,
    AgentResult,
    AgentStatus,
    ChangeListener,
    Crane,
    Segment,
)
from sa_home_devlab.agent.loop_trace import TRACE_TEXT_CHARS, LoopJournal
from sa_home_devlab.agent.model import ModelReply
from sa_home_devlab.agent.sandbox import SandboxPathError, safe_relative
from sa_home_devlab.agent.spend import JobSpend
from sa_home_devlab.agent.trace import TraceSink

log = logging.getLogger(__name__)

DEFAULT_MAX_TURNS = 10
DEFAULT_PULL_INTERVAL_S = 60.0
ASK_DENIED_PROMPT = (
    "Вопросы владельцу в этом задании запрещены. "
    "Прими решение самостоятельно и доведи задачу до конца."
)
RESUME_PARKED_PROMPT = "Работа возобновлена после паузы. Продолжай выполнение задачи."
NO_RESULT_REASON = "внешний агент завершился без итогового события result"
DEFAULT_ERROR_REASON = "ошибка внешнего агента"
MAX_TURNS_REASON = "исчерпан общий предел числа ходов ({limit})"
CANCEL_SYNC_LABEL = "отмена: сохранение правок"
TURN_SYNC_LABEL = "итог хода: сохранение правок"
MISSING_ANSWER_ERROR = "диалог без ответа владельца не продолжается"
DENIED_EDITS_PROMPT = "Эти правки отменены:\n{reasons}\nСделай задачу без них."

LimitCheck = Callable[[], str | None]
PushChanges = Callable[[], Awaitable[None]]
PullChanges = Callable[[], Awaitable[None]]
SettleChanges = Callable[[], Awaitable[list[str]]]


@dataclass
class _SessionState:
    session_id: str = ""
    last_step: int = -1
    accounted_in: int = 0
    accounted_out: int = 0
    accounted_thinking: int = 0
    accounted_cache_read: int = 0


@dataclass(frozen=True)
class _TurnOutcome:
    result: ExternalEvent | None = None
    crane: tuple[Crane, str] | None = None
    question: str | None = None
    error: str | None = None


class ExternalAgentLoop:
    def __init__(
        self,
        agent: ExternalAgent,
        guard: FinishGuard,
        limits: AgentLimits | None = None,
        on_change: ChangeListener | None = None,
        spend: JobSpend | None = None,
        trace: TraceSink | None = None,
        clock: Callable[[], float] = time.monotonic,
        park: Callable[[], bool] | None = None,
        limit_check: LimitCheck | None = None,
        delete_file: DeleteFile | None = None,
        allow_ask_owner: bool = True,
        max_turns: int = DEFAULT_MAX_TURNS,
        push_changes: PushChanges | None = None,
        pull_changes: PullChanges | None = None,
        settle_changes: SettleChanges | None = None,
        pull_interval_s: float = DEFAULT_PULL_INTERVAL_S,
    ) -> None:
        self._agent = agent
        self._limits = limits or AgentLimits()
        self._on_change = on_change
        self._spend = spend
        self._clock = clock
        self._park = park
        self._limit_check = limit_check
        self._delete_file = delete_file
        self._allow_ask_owner = allow_ask_owner
        self._max_turns = max_turns
        self._push_changes = push_changes
        self._pull_changes = pull_changes
        self._settle_changes = settle_changes
        self._pull_interval_s = pull_interval_s
        self._last_pull = float("-inf")
        self._last_seg: Segment | None = None
        self._last_turns = 0
        self._journal = LoopJournal(trace)
        self._finisher = Finisher(guard)

    @property
    def last_usage(self) -> tuple[int, int, int, int, int]:
        seg = self._last_seg
        if seg is None:
            return 0, 0, 0, 0, self._last_turns
        return (
            seg.tokens_in,
            seg.cache_read_tokens,
            seg.tokens_out,
            seg.thinking_tokens,
            self._last_turns,
        )

    def _result(self, status: AgentStatus, seg: Segment, turns: int = 0, **fields: Any) -> AgentResult:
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
            cache_read_tokens=seg.cache_read_tokens,
            thinking_tokens=seg.thinking_tokens,
            turns=turns,
            duration_s=max(0.0, self._clock() - seg.started),
            **fields,
        )

    def _dialog(self, state: _SessionState, question: str, parked: bool = False) -> Dialog:
        return Dialog(
            question=question,
            parked=parked,
            external_session_id=state.session_id,
            external_last_step=state.last_step,
            external_tokens_in=state.accounted_in,
            external_tokens_out=state.accounted_out,
            external_thinking_tokens=state.accounted_thinking,
            external_cache_read_tokens=state.accounted_cache_read,
        )

    def _crane_result(
        self, seg: Segment, state: _SessionState, crane: Crane, reason: str, turns: int = 0
    ) -> AgentResult:
        if crane is Crane.PARK:
            dialog = self._dialog(state, PARK_QUESTION, parked=True)
        else:
            dialog = self._dialog(state, CRANE_QUESTION.format(reason=reason))
        return self._result(
            AgentStatus.ASKED, seg, turns=turns, reason=reason, dialog=dialog, crane=crane
        )

    def _crane(self, seg: Segment) -> tuple[Crane, str] | None:
        limits = self._limits
        if limits.max_steps and seg.steps >= limits.max_steps:
            return Crane.STEPS, f"исчерпан лимит шагов {limits.max_steps}"
        if self._clock() - seg.started >= limits.max_wall_s:
            return Crane.WALL, f"исчерпан бюджет времени {limits.max_wall_s:g} с"
        spent_tokens = (
            self._spend.segment_tokens()
            if self._spend is not None
            else seg.tokens_in + seg.tokens_out
        )
        if limits.max_tokens and spent_tokens >= limits.max_tokens:
            return Crane.TOKENS, f"исчерпан потолок токенов {limits.max_tokens}"
        if self._limit_check is not None:
            extra_reason = self._limit_check()
            if extra_reason:
                return Crane.COST, extra_reason
        if self._park is not None and self._park():
            return Crane.PARK, PARK_REASON
        return None

    def _add_usage(
        self,
        seg: Segment,
        state: _SessionState,
        tokens_in: int,
        tokens_out: int,
        thinking: int,
        cache_read: int = 0,
        text: str = "",
    ) -> None:
        if not (tokens_in or tokens_out or thinking or cache_read):
            return
        seg.tokens_in += tokens_in
        seg.tokens_out += tokens_out
        seg.cache_read_tokens += cache_read
        seg.thinking_tokens += thinking
        state.accounted_in += tokens_in
        state.accounted_out += tokens_out
        state.accounted_thinking += thinking
        state.accounted_cache_read += cache_read
        if self._spend is not None and (tokens_in or tokens_out or thinking):
            self._spend.record(
                ModelReply(
                    content=text,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    tokens_reasoning=thinking or None,
                )
            )

    def _record_step(self, seg: Segment, state: _SessionState, event: ExternalEvent) -> None:
        seg.steps += 1
        self._add_usage(
            seg,
            state,
            event.input_tokens,
            event.output_tokens,
            event.thinking_tokens,
            event.cache_read_tokens,
            event.text,
        )
        if self._spend is not None:
            self._spend.set_segment(seg.steps, self._limits.max_steps, self._limits.max_tokens)
        calls: list[dict[str, Any]] = []
        if event.kind == "tool" and event.tool_name:
            calls.append(
                {
                    "name": event.tool_name,
                    "args": dict(event.tool_info),
                    "result": event.text[:TRACE_TEXT_CHARS],
                    "result_chars": len(event.text),
                    "rejected": event.state == "ERROR",
                }
            )
        self._journal.emit(
            step=seg.steps,
            model_s=round(event.duration_s, 2),
            tokens_in=event.input_tokens,
            tokens_out=event.output_tokens,
            cache_read_tokens=event.cache_read_tokens,
            cost_usd=None,
            window=0,
            folded=False,
            reasoning="",
            text="" if calls else event.text[:TRACE_TEXT_CHARS],
            calls=calls,
            skipped=0,
        )

    def _apply_result_usage(
        self, seg: Segment, state: _SessionState, event: ExternalEvent
    ) -> None:
        if event.cumulative_usage:
            delta_in = max(0, event.input_tokens - state.accounted_in)
            delta_out = max(0, event.output_tokens - state.accounted_out)
            delta_thinking = max(0, event.thinking_tokens - state.accounted_thinking)
            delta_cache_read = max(0, event.cache_read_tokens - state.accounted_cache_read)
        else:
            delta_in = event.input_tokens
            delta_out = event.output_tokens
            delta_thinking = event.thinking_tokens
            delta_cache_read = event.cache_read_tokens
        self._add_usage(
            seg, state, delta_in, delta_out, delta_thinking, delta_cache_read, event.text
        )

    async def _run_single_turn(
        self,
        prompt: str,
        seg: Segment,
        state: _SessionState,
    ) -> _TurnOutcome:
        request = ExternalTurnRequest(prompt=prompt, session_id=state.session_id)
        stream = self._agent.run_turn(request)
        active_tools: set[int] = set()
        pending_crane: tuple[Crane, str] | None = None
        result_event: ExternalEvent | None = None
        asked_question: str | None = None
        error_reason: str | None = None
        try:
            async for event in stream:
                if event.session_id:
                    state.session_id = event.session_id
                if event.kind == "error":
                    self._apply_result_usage(seg, state, event)
                    error_reason = event.text or DEFAULT_ERROR_REASON
                    break
                if event.kind == "result":
                    self._apply_result_usage(seg, state, event)
                    result_event = event
                    break
                is_active = event.state == "ACTIVE"
                if event.kind == "tool":
                    key = event.step_index
                    if is_active:
                        active_tools.add(key)
                    else:
                        active_tools.discard(key)
                if event.kind == "tool" and event.tool_name == ASK_QUESTION_TOOL:
                    asked_question = extract_tool_question(event)
                    active_tools.discard(event.step_index)
                if not is_active:
                    already_counted = (
                        event.step_index >= 0 and event.step_index <= state.last_step
                    )
                    if not already_counted:
                        if event.step_index >= 0:
                            state.last_step = event.step_index
                        self._record_step(seg, state, event)
                    if event.kind == "tool" and event.state == "DONE" and event.mutating:
                        await self._maybe_pull_and_commit(event)
                if asked_question is not None and not active_tools:
                    break
                if pending_crane is None:
                    pending_crane = self._crane(seg)
                if pending_crane is not None and not active_tools:
                    break
        except asyncio.CancelledError:
            await self._close_stream(stream)
            await self._save_on_cancel()
            raise
        except Exception as exc:
            error_reason = str(exc) or type(exc).__name__
            await self._close_stream(stream)
        else:
            await self._close_stream(stream)
        return _TurnOutcome(
            result=result_event,
            crane=pending_crane,
            question=asked_question,
            error=error_reason,
        )

    @staticmethod
    async def _close_stream(stream: Any) -> None:
        aclose = getattr(stream, "aclose", None)
        if aclose is not None:
            await aclose()

    async def _maybe_pull_and_commit(self, event: ExternalEvent) -> None:
        if self._pull_changes is None and self._on_change is None:
            return
        now = self._clock()
        if now - self._last_pull < self._pull_interval_s:
            return
        self._last_pull = now
        if self._pull_changes is not None:
            await self._pull_changes()
        if self._on_change is not None:
            head = (event.text.splitlines() or [""])[0]
            label = f"{event.tool_name}: {head}" if head else event.tool_name
            await self._on_change(label)

    async def _save_on_cancel(self) -> None:
        try:
            if self._settle_changes is not None:
                await self._settle_changes()
            if self._on_change is not None:
                await self._on_change(CANCEL_SYNC_LABEL)
        except Exception as exc:
            log.warning("Сбой сохранения правок при отмене: %s", exc)

    async def _apply_deletes(self, text: str) -> str | None:
        paths = extract_delete_paths(text)
        if not paths:
            return None
        if self._delete_file is None:
            return "Удаление файлов недоступно"
        deleted: list[str] = []
        try:
            for raw_path in paths:
                try:
                    path = safe_relative(raw_path)
                except SandboxPathError as exc:
                    return f"Удаление отклонено: {exc}"
                if path == ".":
                    return "Удаление отклонено: нельзя удалить корень рабочей папки"
                try:
                    await self._delete_file(path)
                except FileNotFoundError:
                    pass
                except (SandboxPathError, OSError, ValueError) as exc:
                    return f"Удаление {path} отклонено: {exc}"
                deleted.append(path)
        finally:
            if deleted and self._on_change is not None:
                await self._on_change(f"delete: {', '.join(deleted)}")
        return None

    async def run(self, prompt: str, resume: Dialog | None = None) -> AgentResult:
        state = _SessionState()
        if resume is not None:
            state.session_id = resume.external_session_id
            state.last_step = resume.external_last_step
            state.accounted_in = resume.external_tokens_in
            state.accounted_out = resume.external_tokens_out
            state.accounted_thinking = resume.external_thinking_tokens
            state.accounted_cache_read = resume.external_cache_read_tokens
            if resume.parked:
                next_prompt = RESUME_PARKED_PROMPT
            else:
                if resume.answer is None:
                    raise ValueError(MISSING_ANSWER_ERROR)
                next_prompt = ANSWER_PREFIX + resume.answer
        else:
            next_prompt = prompt
        seg = Segment([], self._clock())
        self._last_seg = seg
        self._last_turns = 0
        self._journal.emit(event="start", resumed=resume is not None)
        turns = 0
        while True:
            crane = self._crane(seg)
            if crane is not None:
                return self._crane_result(seg, state, *crane, turns=turns)
            if turns >= self._max_turns:
                return self._result(
                    AgentStatus.STUCK,
                    seg,
                    turns=turns,
                    reason=MAX_TURNS_REASON.format(limit=self._max_turns),
                )
            turns += 1
            self._last_turns = turns
            if self._push_changes is not None:
                await self._push_changes()
            outcome = await self._run_single_turn(next_prompt, seg, state)
            settle_reasons: list[str] = []
            if self._settle_changes is not None:
                try:
                    settle_reasons = await self._settle_changes()
                except Exception as exc:
                    return self._result(
                        AgentStatus.MODEL_FAILED,
                        seg,
                        turns=turns,
                        reason=str(exc) or type(exc).__name__,
                    )
                if self._on_change is not None:
                    await self._on_change(TURN_SYNC_LABEL)
            if outcome.error is not None:
                return self._result(
                    AgentStatus.MODEL_FAILED, seg, turns=turns, reason=outcome.error
                )
            if outcome.crane is not None:
                return self._crane_result(seg, state, *outcome.crane, turns=turns)
            asked_question = outcome.question
            if asked_question is None and outcome.result is not None:
                asked_question = extract_marker_question(outcome.result.text)
            if asked_question is not None:
                if not self._allow_ask_owner:
                    next_prompt = ASK_DENIED_PROMPT
                    continue
                return self._result(
                    AgentStatus.ASKED,
                    seg,
                    turns=turns,
                    reason=asked_question,
                    dialog=self._dialog(state, asked_question),
                )
            if settle_reasons:
                formatted = "\n".join(f"- {reason}" for reason in settle_reasons)
                next_prompt = DENIED_EDITS_PROMPT.format(reasons=formatted)
                continue
            if outcome.result is None:
                return self._result(
                    AgentStatus.MODEL_FAILED, seg, turns=turns, reason=NO_RESULT_REASON
                )
            delete_error = await self._apply_deletes(outcome.result.text)
            if delete_error is not None:
                next_prompt = delete_error
                continue
            reply_text, final_summary = await self._finisher.finish(
                {"summary": outcome.result.text}, seg
            )
            if final_summary is not None:
                return self._result(
                    AgentStatus.FINISHED, seg, turns=turns, summary=final_summary
                )
            if seg.asked is not None:
                question, _ = seg.asked
                seg.asked = None
                return self._result(
                    AgentStatus.ASKED,
                    seg,
                    turns=turns,
                    reason=question,
                    dialog=self._dialog(state, question),
                )
            next_prompt = reply_text
