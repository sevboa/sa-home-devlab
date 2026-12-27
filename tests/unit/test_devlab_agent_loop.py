from __future__ import annotations

import asyncio
import json

import pytest


def _make_tool_call(name: str, arguments: dict, call_id: str = "c1"):
    from sa_home_devlab.agent.model import ToolCall

    return ToolCall(id=call_id, name=name, arguments=json.dumps(arguments))


def _make_reply(content: str = "", tool_calls=None, tokens_in: int = 0, tokens_out: int = 0):
    from sa_home_devlab.agent.model import ModelReply

    return ModelReply(
        content=content,
        tool_calls=tuple(tool_calls or ()),
        tokens_in=tokens_in,
        tokens_out=tokens_out,
    )


class ScriptedModel:
    def __init__(self, *replies):
        self._replies = list(replies)
        self.seen = []

    async def complete(self, messages, tools, *, extra=None):
        self.seen.append((messages, tools, extra))
        return self._replies.pop(0)


def _setup_files(tmp_path, files=None):
    default = {"src/app.py": "VALUE = 1\n"}
    for name, text in (files or default).items():
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)


def test_tool_call_fields():
    from sa_home_devlab.agent.model import ToolCall

    call = ToolCall(id="tc1", name="finish", arguments='{"summary": "done"}')
    assert call.id == "tc1"
    assert call.name == "finish"
    assert call.arguments == '{"summary": "done"}'


def test_model_reply_fields_and_defaults():
    from sa_home_devlab.agent.model import ModelReply

    reply = ModelReply(content="text", tokens_in=100, tokens_out=50)
    assert reply.content == "text"
    assert reply.tool_calls == ()
    assert reply.tokens_in == 100
    assert reply.tokens_out == 50


def test_model_reply_as_message_with_tool_calls():
    from sa_home_devlab.agent.model import ModelReply, ToolCall

    call = ToolCall(id="c1", name="edit_file", arguments='{"path": "a.py"}')
    reply = ModelReply(content="thinking", tool_calls=(call,))
    msg = reply.as_message()
    assert msg["role"] == "assistant"
    assert msg["content"] == "thinking"
    assert len(msg["tool_calls"]) == 1
    assert msg["tool_calls"][0]["function"]["name"] == "edit_file"


def test_model_reply_as_message_without_tool_calls():
    from sa_home_devlab.agent.model import ModelReply

    reply = ModelReply(content="just text")
    msg = reply.as_message()
    assert msg["role"] == "assistant"
    assert "tool_calls" not in msg


def test_agent_limits_fields():
    from sa_home_devlab.agent.loop_state import AgentLimits

    limits = AgentLimits(max_steps=5, max_tokens=50000)
    assert limits.max_steps == 5
    assert limits.max_tokens == 50000


def test_agent_status_values():
    from sa_home_devlab.agent.loop_state import AgentStatus

    assert AgentStatus.FINISHED == "finished"
    assert AgentStatus.ASKED == "asked"
    assert AgentStatus.MODEL_FAILED == "model_failed"
    assert AgentStatus.CONTEXT_OVERFLOW == "context_overflow"
    assert AgentStatus.STUCK == "stuck"


def test_crane_values():
    from sa_home_devlab.agent.loop_state import Crane

    assert Crane.STEPS == "steps"
    assert Crane.TOKENS == "tokens"
    assert Crane.COST == "cost"
    assert Crane.PARK == "park"


def test_parse_reply_with_tool_calls():
    from sa_home_devlab.agent.model import parse_reply

    raw = {
        "choices": [
            {
                "message": {
                    "content": "thinking",
                    "tool_calls": [
                        {"id": "c1", "type": "function", "function": {"name": "finish", "arguments": "{}"}}
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    reply = parse_reply(raw)
    assert reply.content == "thinking"
    assert len(reply.tool_calls) == 1
    assert reply.tool_calls[0].name == "finish"
    assert reply.tool_calls[0].id == "c1"
    assert reply.tokens_in == 10
    assert reply.tokens_out == 5


def test_parse_reply_without_tool_calls():
    from sa_home_devlab.agent.model import parse_reply

    raw = {
        "choices": [{"message": {"content": "just text"}, "finish_reason": "stop"}],
    }
    reply = parse_reply(raw)
    assert reply.content == "just text"
    assert reply.tool_calls == ()


def test_parse_reply_finish_reason_length():
    from sa_home_devlab.agent.model import parse_reply

    raw = {
        "choices": [{"message": {"content": "truncated"}, "finish_reason": "length"}],
    }
    reply = parse_reply(raw)
    assert "обрезан" in reply.content


def test_parse_reply_invalid_raises_model_error():
    from sa_home_devlab.agent.model import ModelError, parse_reply

    with pytest.raises(ModelError):
        parse_reply({})


def test_spend_state_defaults():
    from sa_home_devlab.agent.spend import SpendState

    state = SpendState()
    assert state.cost == 0.0
    assert state.tokens == 0
    assert state.replies == 0
    assert state.base_cost == 0.0
    assert state.base_tokens == 0


def test_spend_record_updates_state():
    from sa_home_devlab.agent.model import ModelReply
    from sa_home_devlab.agent.spend import JobSpend, SpendState

    saved = []
    state = SpendState()
    spend = JobSpend(state, lambda s: saved.append(s))
    reply = ModelReply(content="", tokens_in=100, tokens_out=50, cost_usd=0.01)
    spend.record(reply)
    assert spend.replies() == 1
    assert spend.total_tokens() == 150
    assert spend.total_cost() == pytest.approx(0.01)
    assert len(saved) == 1


def test_spend_total_cost_includes_base():
    from sa_home_devlab.agent.model import ModelReply
    from sa_home_devlab.agent.spend import JobSpend, SpendState

    state = SpendState(base_cost=1.0, base_tokens=500)
    spend = JobSpend(state, lambda s: None)
    reply = ModelReply(content="", tokens_in=100, tokens_out=50, cost_usd=0.05)
    spend.record(reply)
    assert spend.total_cost() == pytest.approx(1.05)
    assert spend.total_tokens() == 650


def test_spend_extend_increments():
    from sa_home_devlab.agent.spend import JobSpend, SpendState

    spend = JobSpend(SpendState(), lambda s: None)
    spend.extend()
    spend.extend()
    assert spend.extensions == 2


def test_finish_guard_verify_methods_exist():
    from sa_home_devlab.agent.guard import FinishGuard

    assert hasattr(FinishGuard, "verify")
    assert hasattr(FinishGuard, "verify_green")
    assert hasattr(FinishGuard, "verify_summary")
    assert not hasattr(FinishGuard, "check")


def test_agent_loop_runs_and_reports_status_in_result():
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentResult

    assert hasattr(AgentLoop, "run")
    assert "status" in AgentResult.__dataclass_fields__


def test_loop_finish_returns_finished_status(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(
        _make_reply(tool_calls=[_make_tool_call("finish", {"summary": "готово"})]),
    )
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(model, tools, guard, AgentLimits(max_steps=10))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.FINISHED
    assert result.summary == "готово"
    assert result.steps == 1


def test_loop_max_steps_crane(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus, Crane
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(*[_make_reply(content="работаю", tokens_in=10, tokens_out=5) for _ in range(5)])
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(model, tools, guard, AgentLimits(max_steps=2, max_idle_replies=10))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.STEPS


def test_loop_ask_owner_parks(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(
        _make_reply(tool_calls=[_make_tool_call("ask_owner", {"question": "какой путь?"})]),
    )
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(model, tools, guard, AgentLimits(max_steps=10))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.ASKED
    assert result.dialog is not None
    assert "какой путь?" in result.dialog.question


def test_loop_model_error_returns_model_failed(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
    from sa_home_devlab.agent.model import ModelError
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)

    class FailModel:
        async def complete(self, messages, tools, *, extra=None):
            raise ModelError("сервер упал")

    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(FailModel(), tools, guard, AgentLimits(max_steps=10))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.MODEL_FAILED
    assert "сервер упал" in result.reason


def test_loop_idle_replies_stuck(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(*[_make_reply(content="думаю") for _ in range(5)])
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(model, tools, guard, AgentLimits(max_steps=10, max_idle_replies=2))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.STUCK


def test_loop_spend_meter_triggers_cost_crane(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus, Crane
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(*[_make_reply(content="работаю", tokens_in=10, tokens_out=5) for _ in range(5)])
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(
        model,
        tools,
        guard,
        AgentLimits(max_steps=100, max_idle_replies=100, max_cost_usd=0.5),
        spend=lambda: 1.0,
    )
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.COST


def test_loop_park_callback_stops(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus, Crane
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(_make_reply(content="работаю"))
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(
        model,
        tools,
        guard,
        AgentLimits(max_steps=10),
        park=lambda: True,
    )
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.PARK


def test_loop_edit_then_finish(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    edit_call = _make_tool_call(
        "edit_file", {"path": "src/app.py", "old": "VALUE = 1", "new": "VALUE = 2"}, call_id="c1"
    )
    finish_call = _make_tool_call("finish", {"summary": "сделано"}, call_id="c2")
    model = ScriptedModel(
        _make_reply(tool_calls=[edit_call]),
        _make_reply(tool_calls=[finish_call]),
    )
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(model, tools, guard, AgentLimits(max_steps=10))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.FINISHED
    assert result.summary == "сделано"
    assert result.steps == 2
    assert (tmp_path / "src/app.py").read_text() == "VALUE = 2\n"


def test_loop_tokens_crane(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus, Crane
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(*[_make_reply(content="работаю", tokens_in=500, tokens_out=200) for _ in range(5)])
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(
        model,
        tools,
        guard,
        AgentLimits(max_steps=100, max_idle_replies=100, max_tokens=1000),
    )
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.TOKENS


def test_loop_tracks_tokens_in_result(tmp_path):
    from sa_home_devlab.agent.guard import FinishGuard
    from sa_home_devlab.agent.loop import AgentLoop
    from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
    from sa_home_devlab.agent.sandbox import LocalSandbox
    from sa_home_devlab.agent.spec import AgentSpec
    from sa_home_devlab.agent.tools import ToolBox

    _setup_files(tmp_path)
    model = ScriptedModel(
        _make_reply(tool_calls=[_make_tool_call("finish", {"summary": "ок"})], tokens_in=100, tokens_out=50),
    )
    sandbox = LocalSandbox(tmp_path, baseline={})
    spec = AgentSpec(diff_prefixes=("src/",))
    tools = ToolBox(sandbox, spec)
    guard = FinishGuard(sandbox, spec)
    loop = AgentLoop(model, tools, guard, AgentLimits(max_steps=10))
    result = asyncio.run(loop.run("правила", "задача"))
    assert result.status is AgentStatus.FINISHED
    assert result.tokens_in == 100
    assert result.tokens_out == 50
