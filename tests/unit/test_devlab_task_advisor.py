from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabAdvisorConfig
from sa_home_devlab.hub import http, mcp_http, repos
from sa_home_devlab.hub.task_advisor import ADVISOR_CLIENT, MAX_ADVICES, TaskAdvisor, parse_answer
from tests.unit import test_devlab_ask_tool as ask_support
from tests.unit.test_devlab_ask_tool import FakeNodes, alice, rpc, store  # noqa: F401

ADVISOR_MODEL = "small-model"
INSTRUCTION = "Проверь постановку."
GOAL = "Now paths are counted from the working directory."
DEFECT = {"kind": 3, "quote": GOAL, "why": "нет решения", "fix": "Needed: from dir."}
REPLY = "принят: добавлено, как должно быть"
EPIC_TASK = {
    "title": "t",
    "goal": GOAL,
    "bounds": "b",
    "model": ask_support.MODEL,
    "paths": ["src/a.py"],
}


@pytest.fixture
def advisor_config(tmp_path):
    prompt = tmp_path / "advice.md"
    prompt.write_text(INSTRUCTION, encoding="utf-8")
    return DevlabAdvisorConfig(
        model=ADVISOR_MODEL, projects=[ask_support.PROJECT], prompt_file=str(prompt), wait_s=5
    )


@pytest.fixture
async def client(store, alice, advisor_config):  # noqa: F811
    app = http.build_app(store, FakeNodes(), tools_lang="ru", advisor=TaskAdvisor(advisor_config, store))
    mcp_http.add_routes(app)
    async with TestClient(TestServer(app)) as test_client:
        await ask_support.register(test_client, store, alice)
        await ask_support.register_gateway(store, ADVISOR_MODEL, ask_support.MODEL)
        yield test_client


def answer(*defects, verify=()):
    return json.dumps({"defects": list(defects), "verify": list(verify)}, ensure_ascii=False)


async def submit(client, headers, **overrides):
    arguments = {
        "project": ask_support.PROJECT,
        "model": ask_support.MODEL,
        "goal": GOAL,
        "bounds": "b",
        "base_branch": ask_support.BASE,
        **overrides,
    }
    return await rpc(client, headers, protocol.TOOL_SUBMIT, **arguments)


async def submit_epic(client, headers, **overrides):
    arguments = {
        "project": ask_support.PROJECT,
        "base_branch": ask_support.BASE,
        "tasks": [EPIC_TASK],
        **overrides,
    }
    return await rpc(client, headers, protocol.TOOL_EPIC_SUBMIT, **arguments)


async def advised(store, request, text):  # noqa: F811
    waiting = asyncio.create_task(request)
    question = await ask_support.first_queued_job(store, ADVISOR_CLIENT)
    await ask_support.answer_job(store, question.id, text)
    return question, await asyncio.wait_for(waiting, 5)


@pytest.mark.parametrize(("send", "created_key"), [(submit, "job"), (submit_epic, "epic")])
async def test_advice_holds_the_task_until_the_author_replies(client, store, alice, send, created_key):  # noqa: F811
    question, (is_error, held) = await advised(store, send(client, alice), answer(DEFECT))
    assert not is_error
    assert held["created"] is False
    assert created_key not in held
    assert held["advices"] == [{"quote": GOAL, "why": "нет решения", "fix": "Needed: from dir."}]
    assert question.id in held["next"]
    assert await ask_support.queued_jobs(store) == []

    is_error, created = await send(client, alice, advice_id=held["advice_id"], advice_reply=REPLY)

    assert not is_error
    cur = await store._db.conn.execute("SELECT reply, created_id FROM task_advices")
    assert tuple(await cur.fetchone()) == (REPLY, created[created_key]["id"])
    assert len(await ask_support.queued_jobs(store, ADVISOR_CLIENT)) == 1


@pytest.mark.parametrize(
    ("text", "warned"),
    [
        (answer(), False),
        (answer({**DEFECT, "quote": "такого в задаче нет"}), False),
        ("не JSON", True),
        ('{"defects": 5}', True),
    ],
)
async def test_task_is_created_at_once_without_usable_advice(client, store, alice, text, warned):  # noqa: F811
    _, (is_error, created) = await advised(store, submit(client, alice), text)
    assert not is_error
    assert created["job"]["status"] == protocol.STATUS_QUEUED
    assert bool(created["warnings"]) is warned


async def test_checks_alone_do_not_hold_the_task(client, store, alice):  # noqa: F811
    _, (_, created) = await advised(store, submit(client, alice), answer(verify=["запусти git"]))
    assert created["job"]["id"]
    assert created["check_by_running"] == ["запусти git"]


async def test_advisor_question_carries_the_request_params(client, store, alice, advisor_config):  # noqa: F811
    advisor_config.request_params = {"reasoning": {"max_tokens": 1500}}
    question, _ = await advised(store, submit(client, alice), answer())
    assert question.params[protocol.PARAM_REQUEST] == {"reasoning": {"max_tokens": 1500}}


async def test_silent_advisor_does_not_stop_the_task(client, store, alice, advisor_config):  # noqa: F811
    advisor_config.wait_s = 0.05
    is_error, created = await submit(client, alice)
    assert not is_error
    assert created["job"]["id"]
    assert created["warnings"]
    question = await ask_support.first_queued_job(store, ADVISOR_CLIENT)
    assert question.status == protocol.STATUS_STOPPED


@pytest.mark.parametrize(
    ("setting", "value"), [("model", ""), ("projects", []), ("model", "gone"), ("prompt_file", "/нет")]
)
async def test_advisor_is_not_asked_when_it_cannot_be(  # noqa: F811
    client, store, alice, advisor_config, setting, value  # noqa: F811
):
    setattr(advisor_config, setting, value)
    is_error, created = await submit(client, alice)
    assert not is_error
    assert created["job"]["id"]
    assert await ask_support.queued_jobs(store, ADVISOR_CLIENT) == []


async def test_bench_task_goes_without_advice(client, store, alice):  # noqa: F811
    is_error, created = await submit(client, alice, purpose=protocol.PURPOSE_BENCH)
    assert not is_error
    assert created["job"]["id"]
    assert await ask_support.queued_jobs(store, ADVISOR_CLIENT) == []


async def test_advisor_sees_the_sources_from_the_base(client, store, alice, monkeypatch):  # noqa: F811
    async def show_file(git_root, project, ref, path):
        return f"текст {path} на {ref}"

    monkeypatch.setattr(repos, "show_file", show_file)
    request = submit(client, alice, sources="ref/rule.md, plans/card.md")
    question, _ = await advised(store, request, answer())
    assert question.task.startswith(INSTRUCTION)
    for path in ("ref/rule.md", "plans/card.md"):
        assert f"текст {path} на {protocol.HEADS_REF_PREFIX}{ask_support.BASE}" in question.task
    assert GOAL in question.task


@pytest.mark.parametrize("reply", ["", "принят"])
async def test_unusable_reply_creates_nothing(client, store, alice, reply):  # noqa: F811
    is_error, text = await submit(client, alice, advice_id="нет-такого", advice_reply=reply)
    assert is_error
    assert "нет-такого" in text
    assert await ask_support.queued_jobs(store) == []


def test_answer_is_read_inside_a_fence_and_capped():
    fenced = "```json\n" + answer(*[DEFECT] * (MAX_ADVICES + 2)) + "\n```"
    advices, checks = parse_answer(fenced, f"**{GOAL}**")
    assert len(advices) == MAX_ADVICES
    assert checks == []
