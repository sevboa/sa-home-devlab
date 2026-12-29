from __future__ import annotations

import json
import sys

from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import CODE_NUDGE_TEXT, TEXT_CALL_TEXT, AgentLoop
from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import UNKNOWN_TOOL_EXAMPLE, ToolBox
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE, TOOL_FINISH
from tests.unit.support.agent_fakes import ScriptedChatModel

GREEN_TEST = (sys.executable, "-c", "import sys; sys.exit(0)")
TAGGED = '<tool_call>execute(code="print(ls())")'
TAGGED_NUDGE = TEXT_CALL_TEXT + UNKNOWN_TOOL_EXAMPLE
PLAIN_REPLY = ModelReply("готово, всё сделано (см. дифф)")

REAL_CALL = ModelReply(
    "",
    (ToolCall("c1", TOOL_EXECUTE, json.dumps({"code": "print(ls())"})),),
    tokens_in=10,
    tokens_out=5,
)
FINISH_CALL = ModelReply("", (ToolCall("c2", TOOL_FINISH, json.dumps({"summary": "итог"})),))


def contents(messages: list[dict[str, object]]) -> list[str]:
    return [message["content"] for message in messages]


async def run_steps(tmp_path, *script):
    (tmp_path / "src").mkdir(exist_ok=True)
    (tmp_path / "src/app.py").write_text("VALUE = 1\n")
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), allow_no_changes=True, code_mode=True)
    sandbox = LocalSandbox(tmp_path)
    model = ScriptedChatModel(*script)
    loop = AgentLoop(model, ToolBox(sandbox, spec), FinishGuard(sandbox, spec))
    return model, await loop.run("правила", "задача")


async def test_text_call_and_nudge_disappear_after_real_call(tmp_path):
    model, result = await run_steps(tmp_path, ModelReply(TAGGED), REAL_CALL, FINISH_CALL)
    assert model.seen[0] == [
        {"role": "system", "content": "правила"},
        {"role": "user", "content": "задача"},
    ]
    assert model.seen[1][-2]["content"] == TAGGED
    assert model.seen[1][-1] == {"role": "user", "content": TAGGED_NUDGE}
    assert TAGGED not in contents(model.seen[2])
    assert TAGGED_NUDGE not in contents(model.seen[2])
    assert [message["tool_call_id"] for message in model.seen[2] if message["role"] == "tool"] == ["c1"]
    assert result.steps == 3


async def test_three_text_calls_disappear_after_real_call(tmp_path):
    model, result = await run_steps(
        tmp_path,
        ModelReply(TAGGED),
        ModelReply(TAGGED),
        ModelReply(TAGGED),
        REAL_CALL,
        FINISH_CALL,
    )
    assert all(model.seen[index][-1]["content"] == TAGGED_NUDGE for index in (1, 2, 3))
    assert TAGGED not in contents(model.seen[4])
    assert TAGGED_NUDGE not in contents(model.seen[4])
    assert result.steps == 5


async def test_plain_reply_keeps_text_and_nudge_after_real_call(tmp_path):
    model, result = await run_steps(tmp_path, PLAIN_REPLY, REAL_CALL, FINISH_CALL)
    assert model.seen[1][-2]["content"] == "готово, всё сделано (см. дифф)"
    assert model.seen[1][-1] == {"role": "user", "content": CODE_NUDGE_TEXT}
    assert "готово, всё сделано (см. дифф)" in contents(model.seen[2])
    assert CODE_NUDGE_TEXT in contents(model.seen[2])
    assert result.steps == 3


async def test_failed_call_step_counts_in_result_steps(tmp_path):
    model, result = await run_steps(tmp_path, ModelReply(TAGGED), REAL_CALL, FINISH_CALL)
    assert result.steps == 3
