from __future__ import annotations

import json
import re
from typing import Any

from sa_home_devlab.agent.context import FOLDED_OUTPUT_PREFIX
from sa_home_devlab.agent.loop_state import AgentLimits, Segment
from sa_home_devlab.agent.model import ToolCall
from sa_home_devlab.agent.script import TestCounts
from sa_home_devlab.agent.tools import ToolBox

REPEAT_TURN = (
    "Вызов не выполнен: он повторяет вызов {number}, файлы с тех пор не менялись — "
    "содержимое выше, ответ тот же.\nПовтор выполняется, когда меняются файлы или вывод "
    "того вызова свёрнут."
)
TEXT_CALL_TEXT = (
    "Вызов пришёл текстом в ответе, а должен прийти вызовом инструмента (tool_calls); "
    "текст ответа не выполняется"
)
READ_DENIAL_HEAD = "Чтение не выполнено"
READ_DENIAL_LIMIT = 6
READ_DENIAL_REASON = (
    f"{READ_DENIAL_LIMIT} отказов в чтении подряд без правок и прогона тестов"
)
CODE_REPEAT_TURN = (
    "Вызов не выполнен: он повторяет вызов {number} (повтором считается и тот же код с другими "
    "числами), файлы с тех пор не менялись — содержимое выше, ответ тот же."
    "\nПовтор выполняется, когда меняются файлы или вывод того вызова свёрнут."
)
DENIAL_REPEAT_TURN = (
    "Вызов повторяет отказ вызова {number}, файлы с тех пор не менялись, ответ тот же:\n{denial}"
)
REPEAT_REASON = "модель повторяет {call}"
DENIAL_REPEAT_REASON = "модель повторяет вызов, на который среда отказала"
REPEAT_SKIPPED = "не выполнено: стоп-кран на повторах"
UNKNOWN_TOOL_LIMIT = 3
UNKNOWN_TOOL_REASON = "модель шлёт вызовы неизвестных инструментов"
RECENT_CALLS_WINDOW = 6
REPEAT_TURNS = 2
NUMBERS = re.compile(r"\d+")
SPACES = re.compile(r"\s+")
NUMBER_PLACEHOLDER = "#"


def red_streak(seg: Segment, green: bool, tests: TestCounts | None) -> int:
    if green:
        seg.best_runs.clear()
        return 0
    if tests is None:
        return seg.red_runs + 1
    best = seg.best_runs.get(tests.key)
    if best is None:
        seg.best_runs[tests.key] = (tests.failed, tests.passed)
        return seg.red_runs + 1
    seg.best_runs[tests.key] = (min(best[0], tests.failed), max(best[1], tests.passed))
    if tests.failed < best[0] or tests.passed > best[1]:
        return 0
    return seg.red_runs + 1


def output_shown(seg: Segment, entry: tuple[str, str]) -> bool:
    call_id = seg.first_calls.get(entry)
    for message in reversed(seg.messages):
        if message.get("role") == "tool" and message.get("tool_call_id") == call_id:
            return not str(message.get("content") or "").startswith(FOLDED_OUTPUT_PREFIX)
    return call_id is None


def _near_key(code: str | None) -> str | None:
    if code is None:
        return None
    return SPACES.sub(" ", NUMBERS.sub(NUMBER_PLACEHOLDER, code)).strip()


def call_label(name: str, args: dict[str, Any]) -> str:
    target = args.get("path") or args.get("command") or ""
    return f"{name} {target}".strip()


class RepeatGuard:
    def __init__(self, limits: AgentLimits, tools: ToolBox) -> None:
        self._limits = limits
        self._tools = tools

    def collapse_text_calls(self, messages: list[dict[str, Any]]) -> None:
        index = 0
        while index + 1 < len(messages):
            reply = messages[index]
            nudge = messages[index + 1]
            text_call = (
                reply.get("role") == "assistant"
                and not reply.get("tool_calls")
                and nudge.get("role") == "user"
                and str(nudge.get("content") or "").startswith(TEXT_CALL_TEXT)
            )
            if not text_call:
                index += 1
                continue
            del messages[index : index + 2]

    def collapse_repeat(self, messages: list[dict[str, Any]], index: int, seg: Segment) -> None:
        del messages[index:]
        if seg.turn_message is not None and messages and messages[-1] is seg.turn_message:
            messages.pop()
        template = CODE_REPEAT_TURN if self._tools.code_mode else REPEAT_TURN
        seg.turn_message = {"role": "user", "content": template.format(number=seg.turn_number)}
        messages.append(seg.turn_message)

    def denial_repeat(self, seg: Segment, entry: tuple[str, str]) -> str | None:
        if seg.denial is None:
            return None
        if seg.denial.startswith(READ_DENIAL_HEAD):
            return None
        key = (seg.denial, entry[1])
        known = seg.denials.get(key)
        if known is None:
            return None
        number, count = known[0], known[1] + 1
        seg.denials[key] = (number, count)
        if count + 1 >= self._limits.max_repeats + REPEAT_TURNS:
            seg.repeat_reason = DENIAL_REPEAT_REASON
            return REPEAT_SKIPPED
        return DENIAL_REPEAT_TURN.format(number=number, denial=seg.denial)

    def unknown_tool(self, name: str, seg: Segment) -> str:
        seg.unknown_calls += 1
        if seg.unknown_calls >= UNKNOWN_TOOL_LIMIT:
            seg.repeat_reason = UNKNOWN_TOOL_REASON
            return REPEAT_SKIPPED
        return f"ошибка: {self._tools.unknown_text(name)}"

    async def count_repeats(
        self, call: ToolCall, args: dict[str, Any], seg: Segment
    ) -> tuple[int, tuple[str, str]]:
        key = f"{call.name} {json.dumps(args, sort_keys=True, ensure_ascii=False)}"
        if seg.tree_fingerprint is None:
            seg.tree_fingerprint = await self._tools.tree_fingerprint()
        entry = (key, seg.tree_fingerprint)
        repeats = seg.recent_calls.count(entry)
        seg.recent_calls = [*seg.recent_calls, entry][-RECENT_CALLS_WINDOW:]
        return repeats, entry

    def note_near_output(self, text: str, seg: Segment) -> None:
        output = NUMBERS.sub("", text)
        if seg.near_count > 1 and output != seg.near_output:
            seg.near_count = 1
        seg.near_output = output

    def count_near(self, call: ToolCall, args: dict[str, Any], seg: Segment) -> bool:
        near = _near_key(self._tools.script_code(call.name, args))
        if near is None or seg.tree_fingerprint is None:
            seg.near_entry, seg.near_count = None, 0
            return False
        entry = (near, seg.tree_fingerprint)
        seg.near_count = seg.near_count + 1 if entry == seg.near_entry else 1
        seg.near_entry = entry
        return seg.near_count >= self._limits.max_near_repeats
