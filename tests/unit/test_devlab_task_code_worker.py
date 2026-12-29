from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabProfileConfig
from tests.unit.support import hub_env
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply
from tests.unit.support.hub_env import PROJECT
from tests.unit.test_devlab_agent_worker import (
    BASE,
    BASE_FILES,
    FINISH,
    MODEL,
    WRITE_DONE,
    make_worker,
)

env = hub_env.env
SPEC = BASE_FILES[".devlab.toml"] + b'secret_paths = ["keys/"]\n'
FILES = {
    **BASE_FILES,
    ".devlab.toml": SPEC,
    "lib/app.py": b"def alpha():\n    return 1\n",
    "keys/hidden.py": b"def hidden():\n    return 'secret'\n",
}
SOURCES = "lib/app.py (alpha), keys/hidden.py (hidden)"
ASK = tool_reply("ask_owner", "q1", question="какой формат?")


async def submit_with_sources(env, files=FILES, sources=SOURCES) -> str:
    await env.push(BASE, files)
    data = await env.mcp.call(
        protocol.TOOL_SUBMIT,
        project=PROJECT,
        model=MODEL,
        goal="сделай out.txt",
        sources=sources,
        bounds="b",
        base_branch=BASE,
    )
    return data["job"]["id"]


@pytest.mark.parametrize(
    ("profile", "label"),
    [
        (DevlabProfileConfig(), "уже прочитан"),
        (DevlabProfileConfig(code_mode=True), "уже прочитан"),
        (DevlabProfileConfig(code_mode=True, prompt_lang="en"), "already read"),
        (DevlabProfileConfig(prompt_lang="en"), "уже прочитан"),
    ],
)
async def test_first_message_ends_with_the_named_code(env, profile, label):
    await submit_with_sources(env)
    model = ScriptedChatModel(WRITE_DONE, FINISH)
    worker = make_worker(env, model, profiles={protocol.DEFAULT_PROFILE: profile})

    assert await worker.claim_once()

    first = model.seen[0][1]["content"]
    assert "2\t    return 1" in first
    assert first.endswith("</task_code>")
    assert "return 'secret'" not in first
    assert label in first


async def test_continued_dialog_keeps_the_one_section_it_started_with(env):
    job_id = await submit_with_sources(env)
    model = ScriptedChatModel(WRITE_DONE, ASK, FINISH)
    worker = make_worker(env, model)
    assert await worker.claim_once()
    await env.mcp.call(protocol.TOOL_ANSWER, id=job_id, text="json")
    await worker.poll_once()

    assert await worker.claim_once()

    assert await env.status(job_id) == protocol.STATUS_DONE
    openings = {messages[1]["content"] for messages in model.seen}
    assert len(model.seen) == 3
    assert len(openings) == 1
    assert openings.pop().count("<task_code>") == 1


async def test_project_without_python_gets_the_task_unchanged(env):
    files = {**BASE_FILES, "cmd/main.go": b"package main\n\nfunc Run() {}\n"}
    await submit_with_sources(env, files, "cmd/main.go (Run)")
    model = ScriptedChatModel(WRITE_DONE, FINISH)

    assert await make_worker(env, model).claim_once()

    assert model.seen[0][1]["content"] == (
        "## Цель\nсделай out.txt\n\n## Источники\ncmd/main.go (Run)\n\n## Границы\nb\n"
    )
