from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest

from sa_home_devlab.agent.dialog import ANSWER_PREFIX, Dialog
from sa_home_devlab.agent.external_contract import ExternalEvent, ExternalTurnRequest
from sa_home_devlab.agent.external_loop import (
    ASK_DENIED_PROMPT,
    DEFAULT_ERROR_REASON,
    ExternalAgentLoop,
)
from sa_home_devlab.agent.loop_finish import FINISH_LOOP_LIMIT
from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus, Crane
from sa_home_devlab.agent.spend import JobSpend, SpendState
from sa_home_devlab.agent.trace import StepTrace


class FakeExternalAgent:
    def __init__(self, turns: list[list[ExternalEvent]]) -> None:
        self._turns = list(turns)
        self.requests: list[ExternalTurnRequest] = []
        self.closed_turns: list[int] = []

    def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
        turn_index = len(self.requests)
        self.requests.append(request)
        events = self._turns[turn_index] if turn_index < len(self._turns) else []

        async def _stream() -> AsyncIterator[ExternalEvent]:
            try:
                for event in events:
                    yield event
            finally:
                self.closed_turns.append(turn_index)

        return _stream()


class FakeGuard:
    def __init__(
        self,
        failures_by_call: list[list[str]] | None = None,
        *,
        flaky: list[str] | None = None,
        red_tests: list[str] | None = None,
        excused: list[str] | None = None,
    ) -> None:
        self._failures = list(failures_by_call or [])
        self.flaky = list(flaky or [])
        self.red_tests = list(red_tests or [])
        self.excused = list(excused or [])
        self.verify_calls = 0

    def verify_summary(self, summary: str) -> list[str]:
        return []

    async def verify(self) -> list[str]:
        index = self.verify_calls
        self.verify_calls += 1
        if index < len(self._failures):
            return self._failures[index]
        return []


def _make_spend() -> tuple[JobSpend, list[SpendState]]:
    saved: list[SpendState] = []
    spend = JobSpend(SpendState(), saved.append)
    return spend, saved


def test_turn_journal_and_spend(tmp_path: Path) -> None:
    trace_path = tmp_path / "steps.jsonl"
    trace = StepTrace(trace_path)
    spend, _ = _make_spend()
    agent = FakeExternalAgent(
        [
            [
                ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="ACTIVE",
                    session_id="conv-1",
                    tool_name="read_file",
                    tool_info={"path": "a.py"},
                ),
                ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="DONE",
                    session_id="conv-1",
                    tool_name="read_file",
                    tool_info={"path": "a.py"},
                    text="содержимое",
                    input_tokens=100,
                    output_tokens=20,
                    thinking_tokens=5,
                    duration_s=1.25,
                ),
                ExternalEvent(
                    kind="result",
                    session_id="conv-1",
                    text="Готово",
                    input_tokens=100,
                    output_tokens=20,
                    thinking_tokens=5,
                    cumulative_usage=True,
                ),
            ]
        ]
    )
    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        spend=spend,
        trace=trace.record,
    )
    result = asyncio.run(loop.run("сделай задачу"))
    assert result.status is AgentStatus.FINISHED
    assert result.summary == "Готово"
    assert result.steps == 1
    assert result.tokens_in == 100
    assert result.tokens_out == 20
    assert spend.total_tokens() == 120
    entries = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines()]
    step_entries = [item for item in entries if "step" in item]
    assert len(step_entries) == 1
    assert step_entries[0]["step"] == 1
    assert step_entries[0]["tokens_in"] == 100
    assert step_entries[0]["tokens_out"] == 20
    assert step_entries[0]["calls"][0]["name"] == "read_file"
    assert step_entries[0]["calls"][0]["args"] == {"path": "a.py"}


def test_mutating_tool_calls_on_change() -> None:
    changes: list[str] = []

    async def on_change(label: str) -> None:
        changes.append(label)

    agent = FakeExternalAgent(
        [
            [
                ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="ACTIVE",
                    tool_name="edit_file",
                    mutating=True,
                ),
                ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="DONE",
                    tool_name="edit_file",
                    text="обновлён a.py",
                    mutating=True,
                ),
                ExternalEvent(
                    kind="tool",
                    step_index=1,
                    state="DONE",
                    tool_name="read_file",
                    text="прочитан b.py",
                    mutating=False,
                ),
                ExternalEvent(kind="result", text="Готово"),
            ]
        ]
    )
    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        on_change=on_change,
    )
    result = asyncio.run(loop.run("правь файл"))
    assert result.status is AgentStatus.FINISHED
    assert changes == ["edit_file: обновлён a.py"]


@pytest.mark.parametrize(
    ("case", "expected_crane", "expected_parked"),
    [
        ("steps", Crane.STEPS, False),
        ("tokens", Crane.TOKENS, False),
        ("wall", Crane.WALL, False),
        ("park", Crane.PARK, True),
        ("extra_limit", Crane.COST, False),
    ],
)
def test_stop_cranes(case: str, expected_crane: Crane, expected_parked: bool) -> None:
    now = [0.0]

    def clock() -> float:
        return now[0]

    limits = AgentLimits(
        max_steps=1 if case == "steps" else 60,
        max_tokens=50 if case == "tokens" else 0,
        max_wall_s=10.0 if case == "wall" else 3600.0,
    )
    park_flag = [False]
    extra_reason: list[str | None] = [None]

    def make_events() -> list[ExternalEvent]:
        return [
            ExternalEvent(
                kind="step",
                step_index=0,
                state="DONE",
                session_id="conv-crane",
                input_tokens=40,
                output_tokens=20,
            ),
            ExternalEvent(kind="result", session_id="conv-crane", text="Готово"),
        ]

    class TriggeringAgent(FakeExternalAgent):
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                for event in make_events():
                    if case == "wall":
                        now[0] = 15.0
                    if case == "park":
                        park_flag[0] = True
                    if case == "extra_limit":
                        extra_reason[0] = "исчерпан лимит квоты"
                    yield event

            return _stream()

    loop = ExternalAgentLoop(
        TriggeringAgent([]),
        FakeGuard(),  # type: ignore[arg-type]
        limits=limits,
        clock=clock,
        park=lambda: park_flag[0],
        limit_check=lambda: extra_reason[0],
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is expected_crane
    assert result.dialog is not None
    assert result.dialog.parked is expected_parked
    assert result.dialog.external_session_id == "conv-crane"


def test_stop_crane_waits_for_active_tool() -> None:
    park_flag = [False]
    changes: list[str] = []

    async def on_change(label: str) -> None:
        changes.append(label)

    class ActiveToolAgent:
        def __init__(self) -> None:
            self.yielded: list[str] = []

        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                park_flag[0] = True
                self.yielded.append("active")
                yield ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="ACTIVE",
                    session_id="conv-active",
                    tool_name="edit_file",
                    mutating=True,
                )
                self.yielded.append("done")
                yield ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="DONE",
                    session_id="conv-active",
                    tool_name="edit_file",
                    text="готово",
                    mutating=True,
                )
                self.yielded.append("after")
                yield ExternalEvent(kind="result", text="Не должно дойти")

            return _stream()

    agent = ActiveToolAgent()
    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        on_change=on_change,
        park=lambda: park_flag[0],
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.PARK
    assert agent.yielded == ["active", "done"]
    assert changes == ["edit_file: готово"]


def test_stop_crane_with_error_tool_does_not_call_on_change() -> None:
    park_flag = [False]
    changes: list[str] = []

    async def on_change(label: str) -> None:
        changes.append(label)

    class ErrorToolAgent:
        def __init__(self) -> None:
            self.yielded: list[str] = []

        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                park_flag[0] = True
                self.yielded.append("active")
                yield ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="ACTIVE",
                    session_id="conv-err",
                    tool_name="edit_file",
                    mutating=True,
                )
                self.yielded.append("error")
                yield ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="ERROR",
                    session_id="conv-err",
                    tool_name="edit_file",
                    text="ошибка записи",
                    mutating=True,
                )
                self.yielded.append("after")
                yield ExternalEvent(kind="result", text="Не должно дойти")

            return _stream()

    agent = ErrorToolAgent()
    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        on_change=on_change,
        park=lambda: park_flag[0],
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.PARK
    assert agent.yielded == ["active", "error"]
    assert changes == []


@pytest.mark.parametrize(
    ("mode", "expected_status"),
    [
        ("accepted_with_notes", AgentStatus.FINISHED),
        ("rejected_then_accepted", AgentStatus.FINISHED),
        ("loop_limit", AgentStatus.ASKED),
    ],
)
def test_finish_guard_outcomes(mode: str, expected_status: AgentStatus) -> None:
    if mode == "accepted_with_notes":
        guard = FakeGuard(
            flaky=["tests/test_a.py::test_flaky"],
            red_tests=["tests/test_new.py::test_red"],
            excused=["tests/test_base.py::test_old"],
        )
        turns = [[ExternalEvent(kind="result", session_id="s1", text="Итог")]]
    elif mode == "rejected_then_accepted":
        guard = FakeGuard([["тесты не зелёные: test_x"], []])
        turns = [
            [ExternalEvent(kind="result", session_id="s1", text="Первая попытка")],
            [ExternalEvent(kind="result", session_id="s1", text="Исправлено")],
        ]
    else:
        guard = FakeGuard([["FAILED tests/test_x.py::test_one"]] * FINISH_LOOP_LIMIT)
        turns = [
            [ExternalEvent(kind="result", session_id="s1", text=f"Попытка {i}")]
            for i in range(FINISH_LOOP_LIMIT)
        ]

    agent = FakeExternalAgent(turns)
    loop = ExternalAgentLoop(agent, guard)  # type: ignore[arg-type]
    result = asyncio.run(loop.run("задача"))
    assert result.status is expected_status
    if mode == "accepted_with_notes":
        assert "test_flaky" in result.summary
        assert "test_red" in result.summary
        assert "test_old" in result.summary
    elif mode == "rejected_then_accepted":
        assert len(agent.requests) == 2
        assert agent.requests[1].session_id == "s1"
        assert "тесты не зелёные: test_x" in agent.requests[1].prompt
    else:
        assert result.dialog is not None
        assert result.dialog.external_session_id == "s1"


@pytest.mark.parametrize("via_tool", [True, False])
@pytest.mark.parametrize("allow_ask_owner", [True, False])
def test_questions_and_owner_answer(via_tool: bool, allow_ask_owner: bool) -> None:
    if via_tool:
        first_turn = [
            ExternalEvent(
                kind="tool",
                step_index=0,
                state="DONE",
                session_id="conv-q",
                tool_name="ask_question",
                tool_info={"question": "Какой формат выбрать?"},
            )
        ]
    else:
        first_turn = [
            ExternalEvent(
                kind="result",
                session_id="conv-q",
                text="DEVLAB_QUESTION: Какой формат выбрать?",
            )
        ]
    second_turn = [ExternalEvent(kind="result", session_id="conv-q", text="Готово")]
    agent = FakeExternalAgent([first_turn, second_turn])
    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        allow_ask_owner=allow_ask_owner,
    )
    first = asyncio.run(loop.run("задача"))
    if not allow_ask_owner:
        assert first.status is AgentStatus.FINISHED
        assert len(agent.requests) == 2
        assert agent.requests[1].session_id == "conv-q"
        assert agent.requests[1].prompt == ASK_DENIED_PROMPT
        return

    assert first.status is AgentStatus.ASKED
    assert first.reason == "Какой формат выбрать?"
    assert first.dialog is not None
    resumed_dialog = first.dialog.model_copy(update={"answer": "JSON"})
    second = asyncio.run(loop.run("задача", resume=resumed_dialog))
    assert second.status is AgentStatus.FINISHED
    assert agent.requests[1].session_id == "conv-q"
    assert agent.requests[1].prompt == f"{ANSWER_PREFIX}JSON"


def test_resume_deduplication_and_cumulative_usage() -> None:
    old_dialog = Dialog.model_validate({"question": "старый вопрос"})
    assert old_dialog.external_session_id == ""
    assert old_dialog.external_last_step == -1

    spend, _ = _make_spend()
    resume = Dialog(
        question="продолжить?",
        answer="да",
        external_session_id="conv-res",
        external_last_step=1,
        external_tokens_in=100,
        external_tokens_out=40,
        external_thinking_tokens=10,
    )
    agent = FakeExternalAgent(
        [
            [
                ExternalEvent(
                    kind="step",
                    step_index=1,
                    state="DONE",
                    session_id="conv-res",
                    input_tokens=100,
                    output_tokens=40,
                ),
                ExternalEvent(
                    kind="step",
                    step_index=2,
                    state="DONE",
                    session_id="conv-res",
                    input_tokens=50,
                    output_tokens=20,
                    thinking_tokens=5,
                ),
                ExternalEvent(
                    kind="result",
                    session_id="conv-res",
                    text="Завершено",
                    input_tokens=170,
                    output_tokens=70,
                    thinking_tokens=15,
                    cumulative_usage=True,
                ),
            ]
        ]
    )
    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        spend=spend,
    )
    result = asyncio.run(loop.run("задача", resume=resume))
    assert result.status is AgentStatus.FINISHED
    assert result.steps == 1
    assert result.tokens_in == 70
    assert result.tokens_out == 30
    assert spend.total_tokens() == 100


@pytest.mark.parametrize(
    ("events", "expected_part"),
    [
        ([ExternalEvent(kind="error", text="сбой CLI")], "сбой CLI"),
        ([ExternalEvent(kind="error", text="")], DEFAULT_ERROR_REASON),
        ([ExternalEvent(kind="step", step_index=0, state="DONE")], "result"),
    ],
)
def test_cli_errors_return_model_failed(events: list[ExternalEvent], expected_part: str) -> None:
    agent = FakeExternalAgent([events])
    loop = ExternalAgentLoop(agent, FakeGuard())  # type: ignore[arg-type]
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.MODEL_FAILED
    assert expected_part in result.reason
    assert len(agent.requests) == 1


def test_cancellation_stops_process_and_saves_edits() -> None:
    changes: list[str] = []
    closed = [False]
    started = asyncio.Event()

    async def on_change(label: str) -> None:
        changes.append(label)

    class BlockingAgent:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                try:
                    yield ExternalEvent(
                        kind="tool",
                        step_index=0,
                        state="DONE",
                        tool_name="write_file",
                        text="a.py",
                        mutating=True,
                    )
                    started.set()
                    await asyncio.Future()
                finally:
                    closed[0] = True

            return _stream()

    async def _run_and_cancel() -> None:
        loop = ExternalAgentLoop(
            BlockingAgent(),
            FakeGuard(),  # type: ignore[arg-type]
            on_change=on_change,
        )
        task = asyncio.create_task(loop.run("задача"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run_and_cancel())
    assert closed[0] is True
    assert changes[0] == "write_file: a.py"
    assert len(changes) == 2


def test_max_turns_limit() -> None:
    guard = FakeGuard([["причина 1"], ["причина 2"], ["причина 3"]])
    turns = [
        [ExternalEvent(kind="result", session_id="s1", text=f"Попытка {i}")]
        for i in range(5)
    ]
    agent = FakeExternalAgent(turns)
    loop = ExternalAgentLoop(agent, guard, max_turns=2)  # type: ignore[arg-type]
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.STUCK
    assert len(agent.requests) == 2


def test_turn_order_push_run_close_settle_commit_and_counters() -> None:
    events_log: list[str] = []
    now = [10.0]

    def clock() -> float:
        return now[0]

    class OrderedAgent:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                try:
                    events_log.append("run")
                    now[0] += 2.5
                    yield ExternalEvent(
                        kind="result",
                        session_id="s-ord",
                        text="Готово",
                        input_tokens=50,
                        output_tokens=10,
                        thinking_tokens=7,
                        cumulative_usage=True,
                    )
                finally:
                    events_log.append("close")

            return _stream()

    async def push() -> None:
        events_log.append("push")

    async def settle() -> list[str]:
        events_log.append("settle")
        return []

    async def on_change(label: str) -> None:
        events_log.append(f"commit:{label}")

    loop = ExternalAgentLoop(
        OrderedAgent(),
        FakeGuard(),  # type: ignore[arg-type]
        on_change=on_change,
        clock=clock,
        push_changes=push,
        settle_changes=settle,
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.FINISHED
    assert events_log[:4] == ["push", "run", "close", "settle"]
    assert events_log[4].startswith("commit:")
    assert result.turns == 1
    assert result.thinking_tokens == 7
    assert result.duration_s == pytest.approx(2.5)


def test_pull_changes_throttled_by_clock() -> None:
    now = [0.0]
    calls: list[str] = []

    class MultiEditAgent:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                for step, ts in enumerate((0.0, 30.0, 60.0)):
                    now[0] = ts
                    yield ExternalEvent(
                        kind="tool",
                        step_index=step,
                        state="DONE",
                        tool_name="edit_file",
                        text=f"f{step}.py",
                        mutating=True,
                    )
                yield ExternalEvent(kind="result", text="Готово")

            return _stream()

    async def pull() -> None:
        calls.append(f"pull@{now[0]:g}")

    async def on_change(label: str) -> None:
        calls.append(f"change@{now[0]:g}:{label}")

    loop = ExternalAgentLoop(
        MultiEditAgent(),
        FakeGuard(),  # type: ignore[arg-type]
        on_change=on_change,
        clock=lambda: now[0],
        pull_changes=pull,
        pull_interval_s=60.0,
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.FINISHED
    assert calls == [
        "pull@0",
        "change@0:edit_file: f0.py",
        "pull@60",
        "change@60:edit_file: f2.py",
    ]


@pytest.mark.parametrize("settle_fails", [False, True])
def test_cancellation_closes_stream_before_settle_and_tolerates_save_error(
    settle_fails: bool,
) -> None:
    order: list[str] = []
    started = asyncio.Event()

    class BlockingAgent:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                try:
                    started.set()
                    await asyncio.Future()
                    yield ExternalEvent(kind="result")
                finally:
                    order.append("close")

            return _stream()

    async def settle() -> list[str]:
        order.append("settle")
        if settle_fails:
            raise RuntimeError("sync-out boom")
        return []

    async def on_change(label: str) -> None:
        order.append("commit")

    async def _run() -> None:
        loop = ExternalAgentLoop(
            BlockingAgent(),
            FakeGuard(),  # type: ignore[arg-type]
            on_change=on_change,
            settle_changes=settle,
        )
        task = asyncio.create_task(loop.run("задача"))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(_run())
    assert order == (["close", "settle"] if settle_fails else ["close", "settle", "commit"])


def test_settle_reasons_reprompt_without_finisher_and_respect_max_turns() -> None:
    guard = FakeGuard()
    agent = FakeExternalAgent(
        [
            [ExternalEvent(kind="result", session_id="s1", text="Попытка 1")],
            [ExternalEvent(kind="result", session_id="s1", text="Попытка 2")],
        ]
    )

    async def settle() -> list[str]:
        return ["путь tests/t.py закрыт для правок правилами проекта"]

    loop = ExternalAgentLoop(
        agent,
        guard,  # type: ignore[arg-type]
        max_turns=2,
        settle_changes=settle,
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.STUCK
    assert result.turns == 2
    assert guard.verify_calls == 0
    assert "tests/t.py" in agent.requests[1].prompt


@pytest.mark.parametrize("trigger", ["crane", "question"])
def test_settle_reasons_yield_to_crane_and_question(trigger: str) -> None:
    park_flag = [False]
    if trigger == "question":
        agent: Any = FakeExternalAgent(
            [[ExternalEvent(kind="result", session_id="s1", text="DEVLAB_QUESTION: Уточни?")]]
        )
    else:
        class MidTurnParkAgent:
            def __init__(self) -> None:
                self.requests: list[ExternalTurnRequest] = []

            def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
                self.requests.append(request)

                async def _stream() -> AsyncIterator[ExternalEvent]:
                    park_flag[0] = True
                    yield ExternalEvent(kind="step", step_index=0, state="DONE", session_id="s1")
                    yield ExternalEvent(kind="result", session_id="s1", text="Готово")

                return _stream()

        agent = MidTurnParkAgent()

    async def settle() -> list[str]:
        return ["путь tests/t.py закрыт"]

    loop = ExternalAgentLoop(
        agent,
        FakeGuard(),  # type: ignore[arg-type]
        park=lambda: park_flag[0],
        settle_changes=settle,
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.ASKED
    assert len(agent.requests) == 1


def test_settle_exception_returns_model_failed_without_finisher() -> None:
    guard = FakeGuard()
    agent = FakeExternalAgent([[ExternalEvent(kind="result", session_id="s1", text="Готово")]])

    async def broken_settle() -> list[str]:
        raise RuntimeError("sync-out failed")

    loop = ExternalAgentLoop(
        agent,
        guard,  # type: ignore[arg-type]
        settle_changes=broken_settle,
    )
    result = asyncio.run(loop.run("задача"))
    assert result.status is AgentStatus.MODEL_FAILED
    assert "sync-out failed" in result.reason
    assert guard.verify_calls == 0
