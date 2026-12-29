from __future__ import annotations

import sys
from dataclasses import replace

import pytest

from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import AgentLoop
from sa_home_devlab.agent.loop_state import AgentLimits
from sa_home_devlab.agent.notes import AgentNotes
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import worker_argv
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE
from sa_home_devlab.agent.unsaved_thinking import (
    LONG_THINKING_CHARS,
    UNSAVED_THINKING,
    UNSAVED_THINKING_EN,
)
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply

LONG = "р" * LONG_THINKING_CHARS
READ = 'print(read("app.py"))'
EDIT = 'edit("app.py", "x = 1", "x = 2")'


@pytest.fixture
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


async def second_request(tmp_path, code: str, reasoning: str, **spec_fields):
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")
    sandbox = LocalSandbox(tmp_path)
    spec = AgentSpec(code_mode=True, **spec_fields)
    toolbox = ToolBox(sandbox, spec, notes=AgentNotes(tmp_path / "notes.md"))
    first = replace(
        tool_reply(TOOL_EXECUTE, code=code), reasoning={"reasoning_content": reasoning}
    )
    model = ScriptedChatModel(first, tool_reply(TOOL_EXECUTE, code='finish("Итог: готово.")'))
    try:
        await AgentLoop(
            model, toolbox, FinishGuard(sandbox, spec), limits=AgentLimits(max_steps=2)
        ).run("система", "задача")
    finally:
        await sandbox.session_close()
    return model.seen[1][-1]["content"]


@pytest.mark.parametrize(
    ("lang", "note"), [("ru", UNSAVED_THINKING), ("en", UNSAVED_THINKING_EN)], ids=["ru", "en"]
)
async def test_long_thinking_followed_by_reading_only_gets_a_note(
    tmp_path, current_python, lang, note
):
    shown = await second_request(tmp_path, READ, LONG, prompt_lang=lang)
    assert "x = 1" in shown
    assert shown.endswith(note)


@pytest.mark.parametrize(
    ("code", "reasoning"),
    [(READ, "коротко"), (EDIT, LONG), ('note("решено: x = 2")', LONG)],
    ids=["short", "edited", "noted"],
)
async def test_short_or_saved_thinking_gets_no_note(tmp_path, current_python, code, reasoning):
    shown = await second_request(tmp_path, code, reasoning)
    assert UNSAVED_THINKING not in shown
