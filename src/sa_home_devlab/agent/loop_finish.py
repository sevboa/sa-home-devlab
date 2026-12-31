from __future__ import annotations

import re
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.agent.guard import FinishGuard, red_tests_block
from sa_home_devlab.agent.loop_cranes import NUMBERS, SPACES
from sa_home_devlab.agent.loop_state import Segment, StepListener
from sa_home_devlab.agent.pytest_failures import FAILED_LINE
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_FINISH, TOOL_STEP_DONE

FINISH_REJECTED_HEAD = "финал отклонён"
FINISH_REJECTED = (
    f"{FINISH_REJECTED_HEAD}: причины ниже, это полный вывод стража; {TOOL_FINISH} "
    "принимается, когда страж не находит причин:"
)
STEP_REJECTED_HEAD = "шаг не принят"
STEP_REJECTED = (
    f"{STEP_REJECTED_HEAD}: причины ниже, это полный вывод стража; {TOOL_STEP_DONE} "
    "принимается, когда страж не находит причин; шаг, который по заданию заканчивается "
    "красным тестом, закрывается вместе с правкой:"
)
CODE_FINISH_REJECTED = (
    f"{FINISH_REJECTED_HEAD}: причины ниже, это полный вывод стража; finish() принимается, "
    "когда страж не находит причин:"
)
CODE_STEP_REJECTED = (
    f"{STEP_REJECTED_HEAD}: скрипт остановлен (StepRejected), причины ниже, это полный вывод "
    "стража; step_done() принимается, когда страж не находит причин. step_done() "
    "необязателен: finish() закрывает все шаги сам:"
)
FINISH_LOOP_LIMIT = 3
FINISH_LOOP_QUESTION = (
    "Финиш отклонён {count} раза подряд по одной и той же причине, правки не помогают:\n{reason}\n"
    "Принять работу как есть, продолжить или остановить?"
)
FINISH_LOOP_REASON_CHARS = 600
FINISH_ACCEPTED = "принято"
FINISH_ACCEPTED_BASE_RED = "принято; красные на базе, не блокируют: {tests}"
BASE_RED_SUMMARY = "\n\nКрасные на базе (не блокировали финиш): {tests}"
FLAKY_PASSED = "Прошли со второго раза: {tests}"
STEP_ACCEPTED = "шаг принят"
STEP_TITLE_NUMBERS = re.compile(r"^\s*(\d+(?:\s*(?:[–-]|,)\s*\d+)*)")
FINISH_STEP_TITLE = "{number}: закрыт на finish: {summary}"
FINISH_STEP_SUMMARY_CHARS = 200
ASK_SKIPPED = "не выполнено: задан вопрос владельцу"


def _finish_signature(failures: list[str]) -> str:
    text = "\n".join(failures)
    failed = [line[:120] for line in text.splitlines() if FAILED_LINE.match(line)]
    return "\n".join(failed) if failed else SPACES.sub(" ", NUMBERS.sub("", text))[:300]


def _title_numbers(title: str) -> set[int]:
    found = STEP_TITLE_NUMBERS.match(title)
    if not found:
        return set()
    text = found.group(1)
    numbers: set[int] = set()
    for part in text.split(","):
        bounds = [int(n) for n in re.findall(r"\d+", part)]
        if len(bounds) == 2 and bounds[0] <= bounds[1]:
            numbers.update(range(bounds[0], bounds[1] + 1))
        else:
            numbers.update(bounds)
    return numbers


class Finisher:
    def __init__(
        self,
        guard: FinishGuard,
        tools: ToolBox | None = None,
        on_step: StepListener | None = None,
    ) -> None:
        self._guard = guard
        self._tools = tools
        self._code_mode = tools is not None and tools.code_mode
        self._on_step = on_step
        self.task_steps: list[int] = []
        self._closed_steps: set[int] = set()
        self._finish_signature = ""
        self._finish_repeats = 0

    async def order_test(self, args: dict[str, Any]) -> tuple[str, str | None]:
        path = args.get("path")
        reason = args.get("reason")
        if not isinstance(path, str) or not path.strip():
            return "ошибка: order_test требует непустой path", None
        if not isinstance(reason, str) or not reason.strip():
            return "ошибка: order_test требует непустой reason", None
        return "", f"{protocol.ANSWER_BAD_TEST} {path.strip()}\n{reason.strip()}"

    def ask(self, args: dict[str, Any], seg: Segment) -> str:
        question = args.get("question")
        if not isinstance(question, str) or not question.strip():
            return "ошибка: ask_owner требует непустой question"
        seg.asked = (question.strip(), None)
        return ""

    async def step_done(self, args: dict[str, Any], seg: Segment) -> str:
        return await self.check_step(args, seg) or STEP_ACCEPTED

    async def check_step(self, args: dict[str, Any], seg: Segment) -> str:
        title = args.get("title")
        if not isinstance(title, str) or not title.strip():
            return "ошибка: step_done требует непустой title"
        failures = await self._guard.verify_step()
        if failures:
            seg.red_runs += 1
            rejected = CODE_STEP_REJECTED if self._code_mode else STEP_REJECTED
            return rejected + "\n" + "\n".join(failures)
        seg.red_runs = 0
        self._closed_steps |= _title_numbers(title)
        if self._tools is not None:
            self._tools.close_steps(self._closed_steps)
        if self._on_step is not None:
            await self._on_step(title.strip())
        return ""

    def _finish_looped(self, failures: list[str], seg: Segment) -> str | None:
        signature = _finish_signature(failures)
        same = signature == self._finish_signature
        self._finish_repeats = self._finish_repeats + 1 if same else 1
        self._finish_signature = signature
        if self._finish_repeats < FINISH_LOOP_LIMIT:
            return None
        count = self._finish_repeats
        self._finish_repeats = 0
        reason = "\n".join(failures)[-FINISH_LOOP_REASON_CHARS:]
        question = FINISH_LOOP_QUESTION.format(count=count, reason=reason)
        seg.asked = (question, None)
        return ASK_SKIPPED

    async def finish(self, args: dict[str, Any], seg: Segment) -> tuple[str, str | None]:
        summary = args.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            return "ошибка: finish требует непустой summary", None
        failures = self._guard.verify_summary(summary) or await self._guard.verify()
        if failures:
            looped = self._finish_looped(failures, seg)
            if looped is not None:
                return looped, None
            rejected = CODE_FINISH_REJECTED if self._code_mode else FINISH_REJECTED
            return rejected + "\n" + "\n".join(failures), None
        self._finish_signature, self._finish_repeats = "", 0
        await self._close_open_steps(summary.strip())
        flaky_tests = self._guard.flaky
        flaky_line = FLAKY_PASSED.format(tests=", ".join(flaky_tests)) if flaky_tests else ""
        reply_break = "\n" if flaky_line else ""
        summary_break = "\n\n" if flaky_line else ""
        final = (
            summary.strip()
            + red_tests_block(self._guard.red_tests)
            + summary_break
            + flaky_line
        )
        excused = ", ".join(self._guard.excused)
        if not excused:
            return FINISH_ACCEPTED + reply_break + flaky_line, final
        return (
            FINISH_ACCEPTED_BASE_RED.format(tests=excused) + reply_break + flaky_line,
            final + BASE_RED_SUMMARY.format(tests=excused),
        )

    async def _close_open_steps(self, summary: str) -> None:
        if not self._code_mode or self._on_step is None:
            return
        assert self._tools is not None
        head = (summary.splitlines() or [""])[0][:FINISH_STEP_SUMMARY_CHARS]
        for number in self.task_steps:
            if number in self._closed_steps:
                continue
            self._closed_steps.add(number)
            self._tools.close_steps(self._closed_steps)
            await self._on_step(FINISH_STEP_TITLE.format(number=number, summary=head))
