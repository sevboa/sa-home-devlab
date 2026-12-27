from __future__ import annotations

import json
import sys

import pytest

from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.loop_state import AgentLimits, AgentStatus
from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.script import worker_argv
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools_base import (
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_READ_FILE,
    TOOL_WRITE_FILE,
)
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply
from tests.unit.test_devlab_agent import GREEN_TEST, RED_TEST, edit, make_loop


async def test_trace_has_one_entry_per_step_and_cuts_long_arguments(tmp_path):
    entries = []
    long_content = "SECRET" * 200
    model = ScriptedChatModel(
        tool_reply(TOOL_WRITE_FILE, "w1", path="src/new.py", content=long_content),
        edit("c2", old="NO SUCH TEXT"),
        edit("c3"),
        tool_reply(TOOL_FINISH, "f1", summary="готово"),
    )
    ticks = iter(range(1000))
    loop, _ = make_loop(tmp_path, model, trace=entries.append, clock=lambda: next(ticks) * 0.375)
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.FINISHED
    steps = [entry for entry in entries if "step" in entry]
    assert [entry["step"] for entry in steps] == [1, 2, 3, 4]
    assert {entry["model_s"] for entry in steps} == {0.38}
    assert entries[0]["event"] == "start"
    assert entries[-1]["event"] == "end"
    assert entries[-1]["status"] == "finished"
    first = steps[0]["calls"][0]
    assert first["name"] == TOOL_WRITE_FILE
    assert first["args"]["path"] == "src/new.py"
    assert len(first["args"]["content"]) < len(long_content)
    assert steps[0]["tokens_in"] == 100
    assert steps[1]["calls"][0]["result"].startswith("ошибка")
    assert steps[-1]["calls"][0]["name"] == TOOL_FINISH
    assert steps[-1]["calls"][0]["rejected"] is False


@pytest.mark.parametrize(
    ("code", "failed"), [("print('ok')", False), ("raise ValueError('нет')", True)]
)
async def test_trace_notes_execute_code_size_and_failure(tmp_path, monkeypatch, code, failed):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )
    entries = []
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True)
    model = ScriptedChatModel(tool_reply(TOOL_EXECUTE, "s1", code=code))
    loop, _ = make_loop(
        tmp_path, model, spec=spec, limits=AgentLimits(max_steps=1), trace=entries.append
    )
    await loop.run("правила", "задача")
    call = next(entry for entry in entries if "step" in entry)["calls"][0]
    assert call["code_chars"] == len(code)
    assert call["script_failed"] is failed


async def test_trace_marks_rejected_finish_and_crane(tmp_path):
    entries = []
    spec = AgentSpec(test_argv=RED_TEST, diff_prefixes=("src/",))
    model = ScriptedChatModel(edit(), tool_reply(TOOL_FINISH, "f1", summary="x"))
    loop, _ = make_loop(
        tmp_path, model, spec=spec, limits=AgentLimits(max_steps=2), trace=entries.append
    )
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.ASKED
    rejected = [c for e in entries for c in e.get("calls", []) if c["rejected"]]
    assert [c["name"] for c in rejected] == [TOOL_FINISH]
    assert entries[-1]["event"] == "end"
    assert entries[-1]["crane"] == "steps"


async def test_trace_counts_calls_skipped_after_ask_owner(tmp_path):
    entries = []
    reply = ModelReply(
        "",
        (
            ToolCall("a1", "ask_owner", json.dumps({"question": "как?"})),
            ToolCall("a2", TOOL_READ_FILE, json.dumps({"path": "src/app.py"})),
            ToolCall("a3", TOOL_READ_FILE, json.dumps({"path": "src/app.py"})),
        ),
    )
    loop, _ = make_loop(tmp_path, ScriptedChatModel(reply), trace=entries.append)
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.ASKED
    step = next(entry for entry in entries if "step" in entry)
    assert step["skipped"] == 2
    assert len(step["calls"]) == 1


async def test_trace_skipped_is_zero_by_default(tmp_path):
    entries = []
    model = ScriptedChatModel(edit(), tool_reply(TOOL_FINISH, summary="ok"))
    loop, _ = make_loop(tmp_path, model, trace=entries.append)
    await loop.run("правила", "задача")
    assert [e["skipped"] for e in entries if "step" in e] == [0, 0]
