from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub import http, mcp_http, mcp_tools
from sa_home_devlab.hub.mcp_tools import tool_texts
from sa_home_devlab.hub.store import HubStore

LOOPBACK = "127.0.0.1"
PROJECT = "proj"
MODEL = "test-model"
UNKNOWN_MODEL = "no-such-model"
BASE = "base/start"
TEMPLATE = "Одним предложением: { topic } в тоне { tone }."
FIELDS = {"topic": "рой нод", "tone": "кратко"}
ANSWER = "Рой нод — это несколько нод с общей оболочкой бота."
PARTS = {protocol.TASK_GOAL: "g", protocol.TASK_BOUNDS: "b"}


class FakeNodes:
    async def addresses(self):
        return {name: frozenset({LOOPBACK}) for name in ("alice", "pc", "gw")}


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    yield hub_store
    await hub_store.close()


@pytest.fixture
async def alice(store):
    token = await store.issue_token("alice", protocol.ROLE_CLIENT)
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def client(store):
    app = http.build_app(store, FakeNodes(), tools_lang="ru")
    mcp_http.add_routes(app)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


async def rpc(test_client, headers, tool, /, **arguments):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}
    resp = await test_client.post(protocol.HTTP_MCP_PATH, json=body, headers=headers)
    assert resp.status == 200
    result = (await resp.json())["result"]
    text = result["content"][0]["text"]
    return result["isError"], json.loads(text) if not result["isError"] else text


async def register(test_client, store, headers):
    is_error, _ = await rpc(test_client, headers, protocol.TOOL_PROJECT_ADD, name=PROJECT)
    assert not is_error
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    tree = await run(["git", "--git-dir", repo, "hash-object", "-t", "tree", "/dev/null"], timeout=60.0)
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    commit = await run(
        ["git", *ident, "--git-dir", repo, "commit-tree", tree.stdout_text.strip(), "-m", "b"], timeout=60.0
    )
    await run(
        ["git", "--git-dir", repo, "update-ref", protocol.HEADS_REF_PREFIX + BASE, commit.stdout_text.strip()],
        timeout=60.0,
    )


async def ask(test_client, headers, /, **overrides):
    arguments = {
        "project": PROJECT,
        "template": TEMPLATE,
        "fields": dict(FIELDS),
        "model": MODEL,
        **overrides,
    }
    return await rpc(test_client, headers, protocol.TOOL_ASK, **arguments)


async def queued_jobs(store, client="alice"):
    jobs, _total = await store.queue.lookup.page_jobs(client, None, 0, 5)
    return jobs


async def first_queued_job(store, client="alice"):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + 5
    while True:
        jobs = await queued_jobs(store, client)
        if jobs:
            return jobs[0]
        if loop.time() >= deadline:
            raise AssertionError("задание не попало в очередь")
        await asyncio.sleep(0.01)


async def answer_job(store, job_id, /, answer=ANSWER):
    claimed = await store.queue.dispatch.claim("pc", [], [protocol.JOB_KIND_ASK])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(
        job_id, protocol.MSG_DONE, {protocol.PAYLOAD_TEXT: answer}, executor="pc"
    )


async def register_gateway(store, /, *names):
    gateway = await store.issue_token("gw", protocol.ROLE_GATEWAY)
    principal = await store.authenticate(gateway)
    await store.heartbeat(principal, {protocol.FIELD_MODELS: [{protocol.MODEL_NAME: name} for name in names]})


def stored_text(job):
    return json.dumps(dataclasses.asdict(job), ensure_ascii=False, default=str)


def test_devlab_ask_tool_declares_its_arguments():
    texts = tool_texts("ru")
    schema = mcp_tools.TOOLS_BY_NAME[protocol.TOOL_ASK].schema(texts)
    assert {"project", "template", "fields", "model", "wait", "id"} <= set(schema["properties"])
    assert schema["properties"]["fields"]["type"] == "object"


async def test_ask_job_keeps_model_and_fields(client, store, alice):
    await register(client, store, alice)
    _, queued = await ask(client, alice)
    stored = await store.queue.lookup.get_job(queued["job"]["id"])
    assert stored.model == MODEL
    assert all(FIELDS[name] in stored_text(stored) for name in FIELDS)


async def test_ask_without_wait_returns_job_and_no_answer(client, store, alice):
    await register(client, store, alice)
    is_error, queued = await ask(client, alice)
    assert not is_error
    assert queued["job"]["kind"] == protocol.JOB_KIND_ASK
    assert queued["job"]["status"] == protocol.STATUS_QUEUED
    assert queued["answer"] is None


async def test_ask_with_wait_returns_answer_of_done_message(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(ask(client, alice, wait=30))
    job = await first_queued_job(store)
    assert not waiting.done()
    await answer_job(store, job.id)
    is_error, done = await asyncio.wait_for(waiting, 2)
    assert not is_error
    assert done["job"]["id"] == job.id
    assert done["job"]["status"] == protocol.STATUS_DONE
    assert done["answer"] == ANSWER


async def test_ask_with_id_reads_answer_of_earlier_job(client, store, alice):
    await register(client, store, alice)
    _, queued = await ask(client, alice)
    job_id = queued["job"]["id"]
    await answer_job(store, job_id)
    is_error, done = await rpc(client, alice, protocol.TOOL_ASK, id=job_id)
    assert not is_error
    assert done["job"]["id"] == job_id
    assert done["answer"] == ANSWER


@pytest.mark.parametrize("field_name", sorted(FIELDS))
async def test_ask_without_template_field_is_refused(client, store, alice, field_name):
    await register(client, store, alice)
    fields = {name: value for name, value in FIELDS.items() if name != field_name}
    is_error, text = await ask(client, alice, fields=fields)
    assert is_error and field_name in text
    assert await queued_jobs(store) == []


async def test_ask_with_unknown_model_is_refused(client, store, alice):
    await register(client, store, alice)
    await register_gateway(store, MODEL)
    is_error, text = await ask(client, alice, model=UNKNOWN_MODEL)
    assert is_error and UNKNOWN_MODEL in text
    assert await queued_jobs(store) == []


async def test_agent_and_test_jobs_keep_their_kind(client, store, alice):
    await register(client, store, alice)
    _, submitted = await rpc(
        client, alice, protocol.TOOL_SUBMIT, project=PROJECT, model=MODEL, **PARTS, base_branch=BASE
    )
    _, queued = await rpc(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    kinds = {
        job_id: (await store.queue.lookup.get_job(job_id)).kind
        for job_id in (submitted["job"]["id"], queued["job"]["id"])
    }
    assert kinds[submitted["job"]["id"]] == protocol.JOB_KIND_AGENT
    assert kinds[queued["job"]["id"]] == protocol.JOB_KIND_TEST
