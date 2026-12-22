from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub import http, mcp_http
from sa_home_devlab.hub.store import HubStore

LOOPBACK = "127.0.0.1"
PROJECT = "proj"
MODEL = "test-model"
BASE = "base/start"
PARTS = {protocol.TASK_GOAL: "g", protocol.TASK_BOUNDS: "b"}
CHAT_ID = "chat-open-webui-1"
EPIC_ID = "epic-alpha"
FIELD_WATCHING = "watching"
WATCH_TOOLS = {"watch": "TOOL_WATCH", "unwatch": "TOOL_UNWATCH"}


class FakeNodes:
    def __init__(self, nodes: dict[str, frozenset[str]] | None = None):
        self._nodes = (
            nodes
            if nodes is not None
            else {name: frozenset({LOOPBACK}) for name in ("alice", "pc")}
        )

    async def addresses(self):
        return self._nodes


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    yield hub_store
    await hub_store.close()


@pytest.fixture
async def client(store):
    app = http.build_app(store, FakeNodes(), tools_lang="ru")
    mcp_http.add_routes(app)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


@pytest.fixture
async def alice(store):
    token = await store.issue_token("alice", protocol.ROLE_CLIENT)
    return {"Authorization": f"Bearer {token}"}


async def rpc(client, headers, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = await client.post(protocol.HTTP_MCP_PATH, json=body, headers=headers)
    assert resp.status == 200
    return (await resp.json())["result"]


async def call(client, headers, tool, /, **arguments):
    result = await rpc(client, headers, "tools/call", {"name": tool, "arguments": arguments})
    text = result["content"][0]["text"]
    return result["isError"], json.loads(text) if not result["isError"] else text


async def register(client, store, headers, branch=BASE):
    is_error, _ = await call(client, headers, protocol.TOOL_PROJECT_ADD, name=PROJECT)
    assert not is_error
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    tree = await run(["git", "--git-dir", repo, "hash-object", "-t", "tree", "/dev/null"], timeout=60.0)
    commit = await run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "--git-dir",
            repo,
            "commit-tree",
            tree.stdout_text.strip(),
            "-m",
            "b",
        ],
        timeout=60.0,
    )
    ref = protocol.HEADS_REF_PREFIX + branch
    await run(["git", "--git-dir", repo, "update-ref", ref, commit.stdout_text.strip()], timeout=60.0)


async def job_id_of(client, store, headers):
    await register(client, store, headers)
    arguments = {"project": PROJECT, "model": MODEL, **PARTS, "base_branch": BASE}
    is_error, submitted = await call(client, headers, protocol.TOOL_SUBMIT, **arguments)
    assert not is_error
    return submitted["job"]["id"]


async def test_submit_fixture_reaches_a_job(client, store, alice):
    job_id = await job_id_of(client, store, alice)
    assert job_id


async def test_watch_then_unwatch_single_id(client, store, alice):
    watched_id = await job_id_of(client, store, alice)
    is_error, watched = await call(
        client, alice, protocol.TOOL_WATCH, chat_id=CHAT_ID, ids=[watched_id]
    )
    assert not is_error
    assert watched[FIELD_WATCHING] == [watched_id]

    is_error, unwatched = await call(
        client, alice, protocol.TOOL_UNWATCH, chat_id=CHAT_ID, ids=[watched_id]
    )
    assert not is_error
    assert unwatched[FIELD_WATCHING] == []


async def test_watch_and_unwatch_epic_id(client, alice):
    is_error, watched = await call(
        client, alice, protocol.TOOL_WATCH, chat_id=CHAT_ID, ids=[EPIC_ID]
    )
    assert not is_error
    assert watched[FIELD_WATCHING] == [EPIC_ID]

    is_error, unwatched = await call(
        client, alice, protocol.TOOL_UNWATCH, chat_id=CHAT_ID, ids=[EPIC_ID]
    )
    assert not is_error
    assert unwatched[FIELD_WATCHING] == []


@pytest.mark.parametrize("verb", [*WATCH_TOOLS])
async def test_watch_tools_refuse_empty_ids(client, alice, verb):
    tool = getattr(protocol, WATCH_TOOLS[verb])
    is_error, text = await call(client, alice, tool, chat_id=CHAT_ID, ids=[])
    assert is_error and text


@pytest.mark.parametrize("verb", [*WATCH_TOOLS])
async def test_watch_tool_is_listed_with_description(client, alice, verb):
    tool = getattr(protocol, WATCH_TOOLS[verb])
    listed = await rpc(client, alice, "tools/list")
    described = {listed_tool["name"]: listed_tool for listed_tool in listed["tools"]}
    assert described[tool]["description"]
