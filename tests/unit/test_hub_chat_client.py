from __future__ import annotations

import json
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.process import run

from sa_home_devlab import protocol, task_template
from sa_home_devlab.hub import git_http, http, mcp_http
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.tool_texts import DEFAULT_TOOLS_LANG
from sa_home_devlab.protocol import TASK_BOUNDS, TASK_GOAL

LOOPBACK = "127.0.0.1"
FOREIGN = "10.1.2.3"
NODE_NAME = "alice"
OTHER_NODE = "bob"
CHAT_NAME = "chat-client"
PROJECT = "proj"
MODEL = "test-model"
BASE = "base/start"
GUIDE_TEXT = "Правила постановки задач: цель, границы, образец."
PARTS = {TASK_GOAL: "g", TASK_BOUNDS: "b"}


class FakeNodes:
    def __init__(self, nodes: dict[str, frozenset[str]]):
        self._nodes = nodes

    async def addresses(self):
        return self._nodes


def guide_file(content_dir: Path) -> Path:
    return content_dir / f"{protocol.TOOL_GUIDE}.{DEFAULT_TOOLS_LANG}.md"


def chat_tools() -> tuple[str, ...]:
    return (
        protocol.TOOL_GUIDE,
        protocol.TOOL_LIST,
        protocol.TOOL_STATUS,
        protocol.TOOL_PROJECT_ADD,
        protocol.TOOL_EPIC_SUBMIT,
        protocol.TOOL_EPIC,
    )


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    yield hub_store
    await hub_store.close()


@pytest.fixture
def content_dir(tmp_path):
    directory = tmp_path / "content"
    directory.mkdir()
    return directory


@pytest.fixture
def nodes():
    return FakeNodes({NODE_NAME: frozenset({LOOPBACK}), OTHER_NODE: frozenset({LOOPBACK})})


@pytest.fixture
async def app(store, nodes):
    application = http.build_app(store, nodes)
    git_http.add_routes(application)
    mcp_http.add_routes(application)
    return application


@pytest.fixture
async def client(app):
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


@pytest.fixture
async def guide_client(store, nodes, content_dir):
    application = http.build_app(store, nodes, content_dir=content_dir)
    mcp_http.add_routes(application)
    async with TestClient(TestServer(application)) as test_client:
        yield test_client


async def headers_for(store, token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
async def chat(store, content_dir):
    guide_file(content_dir).write_text(GUIDE_TEXT, encoding="utf-8")
    token = await store.issue_token(CHAT_NAME, protocol.ROLE_CLIENT, tools=chat_tools(), node=NODE_NAME)
    return await headers_for(store, token)


@pytest.fixture
async def plain(store):
    return await headers_for(store, await store.issue_token(NODE_NAME, protocol.ROLE_CLIENT))


async def rpc(client, headers, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = await client.post(protocol.HTTP_MCP_PATH, json=body, headers=headers)
    assert resp.status == 200
    return (await resp.json())["result"]


async def call(client, headers, tool, **arguments):
    result = await rpc(client, headers, "tools/call", {"name": tool, "arguments": arguments})
    text = result["content"][0]["text"]
    return result["isError"], json.loads(text) if not result["isError"] else text


async def register(client, store, headers):
    is_error, _ = await call(client, headers, protocol.TOOL_PROJECT_ADD, name=PROJECT)
    assert not is_error
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    tree = await run(["git", "--git-dir", repo, "hash-object", "-t", "tree", "/dev/null"], timeout=60.0)
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    commit = await run(
        ["git", *ident, "--git-dir", repo, "commit-tree", tree.stdout_text.strip(), "-m", "b"], timeout=60.0
    )
    ref = protocol.HEADS_REF_PREFIX + BASE
    await run(["git", "--git-dir", repo, "update-ref", ref, commit.stdout_text.strip()], timeout=60.0)


async def test_token_outside_nodes_with_tools_and_node_is_stored(store):
    token = await store.issue_token(CHAT_NAME, protocol.ROLE_CLIENT, tools=chat_tools(), node=NODE_NAME)
    principal = await store.authenticate(token)
    assert principal is not None
    assert principal.name == CHAT_NAME
    assert principal.node == NODE_NAME
    assert tuple(principal.tools) == chat_tools()


async def test_token_without_node_is_refused(store):
    with pytest.raises(HubError):
        await store.issue_token(CHAT_NAME, protocol.ROLE_CLIENT, tools=chat_tools())


@pytest.mark.parametrize("with_tools", [True, False])
async def test_token_name_must_match_node(store, with_tools):
    tools = chat_tools() if with_tools else ()
    node = NODE_NAME if with_tools else OTHER_NODE
    with pytest.raises(HubError):
        await store.issue_token(NODE_NAME, protocol.ROLE_CLIENT, tools=tools, node=node)


@pytest.mark.parametrize("tool", ["nope_tool", ""])
async def test_unknown_tool_in_list_is_refused(store, tool):
    with pytest.raises(HubError):
        await store.issue_token(CHAT_NAME, protocol.ROLE_CLIENT, tools=(tool,), node=NODE_NAME)


@pytest.fixture
async def foreign_client(store, content_dir):
    application = http.build_app(store, FakeNodes({NODE_NAME: frozenset({FOREIGN})}), content_dir=content_dir)
    mcp_http.add_routes(application)
    async with TestClient(TestServer(application)) as test_client:
        yield test_client


async def test_request_from_another_node_address_is_forbidden(foreign_client, store, chat):
    resp = await foreign_client.post(
        protocol.HTTP_MCP_PATH,
        json={"jsonrpc": "2.0", "id": 1, "method": "ping"},
        headers=chat,
    )
    assert resp.status == 403


async def test_tools_list_shows_only_allowed(guide_client, chat):
    tools = await rpc(guide_client, chat, "tools/list")
    assert {tool["name"] for tool in tools["tools"]} == set(chat_tools())


async def test_call_outside_allowed_list_is_access_error(guide_client, chat):
    is_error, text = await call(guide_client, chat, protocol.TOOL_SUBMIT, **PARTS)
    assert is_error
    assert "no access" in text


@pytest.mark.parametrize(
    "path",
    [
        protocol.HTTP_SILENCE_PATH,
        protocol.HTTP_GIT_PREFIX + f"{PROJECT}{protocol.GIT_REPO_SUFFIX}/info/refs",
    ],
)
async def test_api_and_git_are_closed_for_token_with_tools(guide_client, chat, path):
    resp = await guide_client.get(path, headers=chat)
    assert resp.status == 403


async def test_token_without_tools_keeps_api_access(client, plain):
    resp = await client.get(protocol.HTTP_SILENCE_PATH, headers=plain)
    assert resp.status == 200


async def test_two_chat_clients_do_not_see_each_other(guide_client, store, content_dir, chat):
    other = await headers_for(
        store,
        await store.issue_token("second-client", protocol.ROLE_CLIENT, tools=chat_tools(), node=NODE_NAME),
    )
    await register(guide_client, store, chat)
    task = {"title": "t", **PARTS, "model": MODEL, "paths": ["src/a.py"]}
    is_error, created = await call(
        guide_client, chat, protocol.TOOL_EPIC_SUBMIT, project=PROJECT, base_branch=BASE, tasks=[task]
    )
    assert not is_error
    epic_id = created["epic"]["id"]
    assert (await call(guide_client, other, protocol.TOOL_EPIC, id=epic_id))[0]
    assert (await call(guide_client, other, protocol.TOOL_LIST))[1]["jobs"] == []
    assert not (await call(guide_client, chat, protocol.TOOL_LIST))[0]


async def test_guide_returns_file_from_content_dir(guide_client, store, content_dir, chat):
    assert guide_file(content_dir).read_text(encoding="utf-8") == GUIDE_TEXT
    is_error, text = await call(guide_client, chat, protocol.TOOL_GUIDE)
    assert not is_error
    assert text == GUIDE_TEXT


async def test_guide_without_file_returns_builtin_template(guide_client, store):
    token = await store.issue_token(
        "guide-only", protocol.ROLE_CLIENT, tools=(protocol.TOOL_GUIDE,), node=NODE_NAME
    )
    headers = await headers_for(store, token)
    is_error, text = await call(guide_client, headers, protocol.TOOL_GUIDE)
    assert not is_error
    assert task_template.ARCHITECT_HEADER in text
