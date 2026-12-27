from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.hub import http, mcp_http, mcp_tools
from sa_home_devlab.hub.mcp_texts import tool_texts
from sa_home_devlab.hub.mcp_tools import RESOURCE_URIS, TOOLS_BY_NAME
from sa_home_devlab.hub.tool_texts import TOOLS_LANGS, load_catalog
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import (
    BASE,
    MODEL,
    PARTS,
    PROJECT,
    FakeNodes,
    call,
    goal_for_length,
    headers_for,
    register,
    rpc,
    submit,
)

store = hub_mcp_env.store
client = hub_mcp_env.client
language_client = hub_mcp_env.language_client
alice = hub_mcp_env.alice
TOOL_NAMES = {
    protocol.TOOL_MODELS,
    protocol.TOOL_PROJECT_ADD,
    protocol.TOOL_PROJECTS,
    protocol.TOOL_SUBMIT,
    protocol.TOOL_TEST,
    protocol.TOOL_ASK,
    protocol.TOOL_TEST_LOG,
    protocol.TOOL_LIST,
    protocol.TOOL_STATUS,
    protocol.TOOL_INBOX,
    protocol.TOOL_ACK,
    protocol.TOOL_ANSWER,
    protocol.TOOL_RESUME,
    protocol.TOOL_STOP,
    protocol.TOOL_RELEASE,
    protocol.TOOL_REVIEW,
    protocol.TOOL_REVIEWS,
    protocol.TOOL_EPIC_SUBMIT,
    protocol.TOOL_EPIC,
    protocol.TOOL_EPIC_RESUME,
    protocol.TOOL_EPIC_STOP,
    protocol.TOOL_EPIC_DELETE,
    protocol.TOOL_BRANCHES,
    protocol.TOOL_BASE,
    protocol.TOOL_FILE,
    protocol.TOOL_DIFF,
    protocol.TOOL_WATCH,
    protocol.TOOL_UNWATCH,
}


async def test_real_mcp_client_lists_tools_and_reads_resources(client, alice):
    httpx2 = pytest.importorskip("httpx2")
    mcp = pytest.importorskip("mcp")
    streamable_http = pytest.importorskip("mcp.client.streamable_http")
    url = str(client.make_url(protocol.HTTP_MCP_PATH))
    async with (
        httpx2.AsyncClient(headers=alice) as http_client,
        streamable_http.streamable_http_client(url, http_client=http_client) as (read, write),
        mcp.ClientSession(read, write) as session,
    ):
        await session.initialize()
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == TOOL_NAMES
        assert all(tool.description for tool in tools.tools)
        resources = await session.list_resources()
        assert {str(r.uri) for r in resources.resources} == {
            protocol.RESOURCE_TASK_TEMPLATE,
            protocol.RESOURCE_USAGE,
        }
        added = await session.call_tool(protocol.TOOL_PROJECT_ADD, {"name": PROJECT})
        assert not added.is_error
        listed = await session.call_tool(protocol.TOOL_PROJECTS, {})
        assert json.loads(listed.content[0].text) == [PROJECT]


@pytest.mark.parametrize(
    "uri, marker",
    [(protocol.RESOURCE_TASK_TEMPLATE, "## Границы"), (protocol.RESOURCE_USAGE, "agent/<id>")],
)
async def test_resources_read(client, alice, uri, marker):
    result = await rpc(client, alice, "resources/read", {"uri": uri})
    assert marker in result["contents"][0]["text"]


async def test_protocol_basics(client, alice):
    init = await rpc(client, alice, "initialize", {"protocolVersion": "2025-06-18"})
    assert init["protocolVersion"] == "2025-06-18"
    assert await rpc(client, alice, "ping") == {}
    tools = await rpc(client, alice, "tools/list")
    assert {t["name"] for t in tools["tools"]} == TOOL_NAMES
    note = await client.post(
        protocol.HTTP_MCP_PATH,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=alice,
    )
    assert note.status == 202
    assert (await client.get(protocol.HTTP_MCP_PATH, headers=alice)).status == 405
    bad = await client.post(protocol.HTTP_MCP_PATH, data=b"{", headers=alice)
    assert bad.status == 400


@pytest.mark.parametrize("lang", TOOLS_LANGS)
def test_submit_schema_describes_each_part(lang):
    texts = tool_texts(lang)
    parts = load_catalog(lang)["task_parts"]
    schema = TOOLS_BY_NAME[protocol.TOOL_SUBMIT].schema(texts)
    assert "task" not in schema["properties"]
    assert set(protocol.TASK_PARTS) <= set(schema["properties"])
    assert {protocol.TASK_GOAL, protocol.TASK_BOUNDS} <= set(schema["required"])
    assert protocol.FIELD_TITLE in schema["properties"]
    assert protocol.FIELD_TITLE not in schema["required"]
    assert not {protocol.TASK_EXAMPLE, protocol.TASK_SOURCES} & set(schema["required"])
    for name in (*protocol.TASK_PARTS, protocol.FIELD_TITLE):
        assert schema["properties"][name]["description"] == parts[name]
    assert parts["forbidden"] in TOOLS_BY_NAME[protocol.TOOL_SUBMIT].description(texts)
    epic_tool = TOOLS_BY_NAME[protocol.TOOL_EPIC_SUBMIT]
    epic_item = epic_tool.schema(texts)["properties"]["tasks"]["items"]
    assert set(protocol.TASK_PARTS) <= set(epic_item["properties"])
    for name in (*protocol.TASK_PARTS, protocol.FIELD_TITLE):
        assert epic_item["properties"][name]["description"] == parts[name]


def catalog_keys(table, prefix=""):
    keys = set()
    for key, value in table.items():
        keys |= catalog_keys(value, f"{prefix}{key}.") if isinstance(value, dict) else {prefix + key}
    return keys


def test_tool_catalogs_share_keys():
    english, russian = (catalog_keys(load_catalog(lang)) for lang in TOOLS_LANGS)
    assert english == russian


def test_tool_catalogs_share_placeholders():
    english, russian = (load_catalog(lang)["errors"] for lang in TOOLS_LANGS)
    for key, text in english.items():
        assert set(re.findall(r"\$(\w+)", text)) == set(re.findall(r"\$(\w+)", russian[key])), key


def test_every_error_key_used_in_code_is_in_the_catalog():
    sources = Path(mcp_tools.__file__).parent.parent.rglob("*.py")
    used = {
        key
        for source in sources
        for key in re.findall(
            r'(?:HubError|Phrase|texts\.error|error_text)\(\s*(?:ctx,\s*)?"([a-z][a-z0-9_]*)"',
            source.read_text(),
        )
    }
    assert used
    assert used <= set(load_catalog("en")["errors"])


@pytest.mark.parametrize("lang", TOOLS_LANGS)
def test_tool_catalog_covers_every_tool(lang):
    texts = tool_texts(lang)
    known = set(TOOLS_BY_NAME)
    assert set(load_catalog(lang)["tools"]) == known
    rendered = [texts.instructions()]
    for tool in TOOLS_BY_NAME.values():
        rendered.append(tool.description(texts))
        rendered.append(json.dumps(tool.schema(texts), ensure_ascii=False))
    for uri in RESOURCE_URIS:
        rendered.append(mcp_tools.read_resource(uri, texts))
    mentioned = set(re.findall(r"devlab_[a-z_]+", " ".join(rendered)))
    assert mentioned - {"devlab_hub"} <= known


@pytest.mark.parametrize("lang", TOOLS_LANGS)
async def test_tools_lang_selects_catalog(store, alice, lang):
    app = http.build_app(store, FakeNodes(), tools_lang=lang)
    mcp_http.add_routes(app)
    texts = tool_texts(lang)
    async with TestClient(TestServer(app)) as test_client:
        init = await rpc(test_client, alice, "initialize", {"protocolVersion": "2025-06-18"})
        listed = await rpc(test_client, alice, "tools/list")
        resources = await rpc(test_client, alice, "resources/list")
    assert init["instructions"] == texts.instructions()
    descriptions = {tool["name"]: tool["description"] for tool in listed["tools"]}
    assert descriptions[protocol.TOOL_BASE] == TOOLS_BY_NAME[protocol.TOOL_BASE].description(texts)
    names = {resource["uri"]: resource["name"] for resource in resources["resources"]}
    assert names[protocol.RESOURCE_USAGE] == texts.resource(protocol.RESOURCE_USAGE)["name"]


@pytest.mark.parametrize(
    "tool, arguments",
    [
        (
            protocol.TOOL_SUBMIT,
            {"project": "none", "model": MODEL, **PARTS, "base_branch": BASE},
        ),
        (
            protocol.TOOL_SUBMIT,
            {"project": PROJECT, "model": MODEL, **PARTS, "base_branch": "x"},
        ),
        (protocol.TOOL_SUBMIT, {"project": PROJECT, "model": MODEL}),
        (protocol.TOOL_PROJECT_ADD, {"name": "Плохо Имя"}),
        (protocol.TOOL_STATUS, {"id": "nope00"}),
        (protocol.TOOL_STATUS, {"id": 5}),
        (protocol.TOOL_LIST, {"statuses": ["bogus"]}),
        (protocol.TOOL_ACK, {"upto": True}),
        (protocol.TOOL_STOP, {"id": "a", "extra": 1}),
    ],
)
async def test_hub_error_becomes_tool_error(client, store, alice, tool, arguments):
    await register(client, store, alice)
    is_error, text = await call(client, alice, tool, **arguments)
    assert is_error and text


async def test_unknown_tool_is_rpc_error(client, alice):
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": "nope", "arguments": {}},
    }
    resp = await client.post(protocol.HTTP_MCP_PATH, json=body, headers=alice)
    assert (await resp.json())["error"]["code"] == mcp_http.INVALID_PARAMS


@pytest.mark.parametrize(
    "role, status",
    [
        (None, 401),
        (protocol.ROLE_CLIENT, 200),
        (protocol.ROLE_EXECUTOR, 403),
        (protocol.ROLE_GATEWAY, 403),
    ],
)
async def test_roles(client, store, role, status):
    headers = await headers_for(store, "who", role) if role else {}
    body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
    resp = await client.post(protocol.HTTP_MCP_PATH, json=body, headers=headers)
    assert resp.status == status


CYRILLIC = re.compile("[а-яА-ЯёЁ]")


async def test_tool_errors_follow_tools_lang(language_client, store, alice):
    client, lang = language_client
    await register(client, store, alice)
    broken_task = {"title": "t", **PARTS, "model": MODEL, "paths": [], "depends_on": [5]}
    failures = {
        protocol.TOOL_STATUS: await call(client, alice, protocol.TOOL_STATUS, id="ghost"),
        protocol.TOOL_LIST: await call(client, alice, protocol.TOOL_LIST, statuses=["bogus"]),
        protocol.TOOL_EPIC_SUBMIT: await call(
            client,
            alice,
            protocol.TOOL_EPIC_SUBMIT,
            project=PROJECT,
            base_branch=BASE,
            tasks=[broken_task],
        ),
        protocol.TOOL_SUBMIT: await submit(client, alice, goal=goal_for_length(protocol.TASK_LONG_CHARS + 1)),
    }
    for tool, (is_error, text) in failures.items():
        assert is_error, tool
        assert bool(CYRILLIC.search(text)) is (lang == "ru"), (tool, text)
    plan_lines = failures[protocol.TOOL_EPIC_SUBMIT][1].splitlines()
    assert len(plan_lines) == 3 and all(line.startswith("- ") for line in plan_lines[1:])
