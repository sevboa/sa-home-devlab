from __future__ import annotations

import copy
import json
import sys

from sa_home_devlab.agent.context import REASONING_FIELDS, estimate_tokens
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import AgentLoop
from sa_home_devlab.agent.loop_state import AgentLimits
from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE, TOOL_FINISH
from tests.unit.support.agent_fakes import ScriptedChatModel

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
CONTEXT_TOKENS = 52000
REPLY_TOKENS = 2000
KEEP_RECENT = 1
REQUEST_LIMIT = CONTEXT_TOKENS - REPLY_TOKENS
SPEC = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), allow_no_changes=True, code_mode=True)
HUGE_REASONING = "разбор" * 5000
SHORT_CODE_FIRST = "print(ls())"
SHORT_CODE_SECOND = "print(len(ls()))"
LONG_CODE_X = "print('x' * 10000)"
LONG_CODE_Y = "print('y' * 10000)"
LONG_CODE_Z = "print('z' * 10000)"


def budget(tmp_path) -> int:
    return REQUEST_LIMIT - estimate_tokens(ToolBox(LocalSandbox(tmp_path), SPEC).definitions)


def execute_reply(code: str, call_id: str, tokens_in: int = 0) -> ModelReply:
    return ModelReply(
        "",
        (ToolCall(call_id, TOOL_EXECUTE, json.dumps({"code": code})),),
        tokens_in=tokens_in,
        tokens_out=10,
        reasoning={"reasoning": HUGE_REASONING},
    )


FINISH_REPLY = ModelReply("", (ToolCall("fin", TOOL_FINISH, json.dumps({"summary": "итог"})),))


def estimate_without_reasoning(messages: list[dict[str, object]]) -> int:
    stripped = copy.deepcopy(messages)
    for message in stripped:
        for field in REASONING_FIELDS:
            message.pop(field, None)
    return estimate_tokens(stripped)


async def run_loop(tmp_path, *script):
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src/app.py").write_text("VALUE = 1\n")
    sandbox = LocalSandbox(tmp_path)
    model = ScriptedChatModel(*script)
    entries: list[dict[str, object]] = []
    limits = AgentLimits(context_tokens=CONTEXT_TOKENS, reply_tokens=REPLY_TOKENS, keep_recent=KEEP_RECENT)
    loop = AgentLoop(
        model, ToolBox(sandbox, SPEC), FinishGuard(sandbox, SPEC), limits=limits, trace=entries.append
    )
    result = await loop.run("правила", "задача")
    return model, entries, result


def windows(entries: list[dict[str, object]]) -> list[object]:
    return [entry["window"] for entry in entries if "window" in entry]


def folded_flags(entries: list[dict[str, object]]) -> list[bool]:
    return [bool(entry["folded"]) for entry in entries if "window" in entry]


def tool_outputs(messages: list[dict[str, object]]) -> list[str]:
    return [message["content"] for message in messages if message["role"] == "tool"]


def added_estimate(model, index: int) -> int:
    return estimate_without_reasoning(model.seen[index][len(model.seen[index - 1]) :])


async def test_long_reasoning_far_below_limit_folds_nothing(tmp_path):
    model, entries, result = await run_loop(
        tmp_path,
        execute_reply(SHORT_CODE_FIRST, "c1", tokens_in=REQUEST_LIMIT // 3),
        execute_reply(SHORT_CODE_SECOND, "c2", tokens_in=REQUEST_LIMIT // 3),
        FINISH_REPLY,
    )
    assert result.status.value == "finished"
    assert folded_flags(entries) == [False, False, False]
    assert windows(entries) == [
        estimate_without_reasoning(model.seen[0]),
        REQUEST_LIMIT // 3 + added_estimate(model, 1),
        REQUEST_LIMIT // 3 + added_estimate(model, 2),
    ]


async def test_tokens_in_with_new_long_output_folds_old_outputs(tmp_path):
    model, entries, result = await run_loop(
        tmp_path,
        execute_reply(LONG_CODE_X, "c1", tokens_in=10),
        execute_reply(LONG_CODE_Y, "c2", tokens_in=REQUEST_LIMIT - 100),
        FINISH_REPLY,
    )
    assert result.status.value == "finished"
    assert folded_flags(entries) == [False, False, True]
    assert "[вывод свёрнут: " in tool_outputs(model.seen[2])[0]


async def test_zero_tokens_in_uses_estimate_without_reasoning(tmp_path):
    model, entries, result = await run_loop(
        tmp_path,
        execute_reply(LONG_CODE_X, "c1", tokens_in=0),
        execute_reply(LONG_CODE_Y, "c2", tokens_in=0),
        execute_reply(LONG_CODE_Z, "c3", tokens_in=0),
        FINISH_REPLY,
    )
    assert result.status.value == "finished"
    assert windows(entries) == [estimate_without_reasoning(step) for step in model.seen]


async def test_step_after_fold_uses_estimate_not_tokens_in(tmp_path):
    model, entries, result = await run_loop(
        tmp_path,
        execute_reply(LONG_CODE_X, "c1", tokens_in=0),
        execute_reply(LONG_CODE_Y, "c2", tokens_in=REQUEST_LIMIT - 50),
        execute_reply(LONG_CODE_Z, "c3", tokens_in=1000),
        FINISH_REPLY,
    )
    assert result.status.value == "finished"
    assert folded_flags(entries) == [False, False, True, False]
    assert windows(entries)[2] == estimate_without_reasoning(model.seen[2])
    assert windows(entries)[3] == 1000 + added_estimate(model, 3)


async def test_journal_window_is_tokens_in_plus_estimate_of_added(tmp_path):
    model, entries, result = await run_loop(
        tmp_path,
        execute_reply(SHORT_CODE_FIRST, "c1", tokens_in=REQUEST_LIMIT // 2),
        execute_reply(SHORT_CODE_SECOND, "c2", tokens_in=REQUEST_LIMIT // 2),
        FINISH_REPLY,
    )
    assert result.status.value == "finished"
    assert windows(entries) == [
        estimate_without_reasoning(model.seen[0]),
        REQUEST_LIMIT // 2 + added_estimate(model, 1),
        REQUEST_LIMIT // 2 + added_estimate(model, 2),
    ]


async def test_tokens_in_above_budget_with_small_additions_folds_nothing(tmp_path):
    model, entries, result = await run_loop(
        tmp_path,
        execute_reply(SHORT_CODE_FIRST, "c1", tokens_in=budget(tmp_path) + 500),
        execute_reply(SHORT_CODE_SECOND, "c2", tokens_in=budget(tmp_path) + 500),
        FINISH_REPLY,
    )
    tokens_in = budget(tmp_path) + 500
    assert result.status.value == "finished"
    assert folded_flags(entries) == [False, False, False]
    assert windows(entries) == [
        estimate_without_reasoning(model.seen[0]),
        tokens_in + added_estimate(model, 1),
        tokens_in + added_estimate(model, 2),
    ]
