from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub import http, mcp_http, mcp_tools
from sa_home_devlab.hub.mcp_tools import RESOURCE_URIS, TOOLS_BY_NAME, tool_texts
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_parts import compose_task
from sa_home_devlab.hub.tool_texts import TOOLS_LANGS, load_catalog

LOOPBACK = "127.0.0.1"
NODE_NAMES = ("alice", "bob", "cl", "gw", "laptop", "other", "other-one", "pc", "pc2", "runner", "who")


class FakeNodes:
    def __init__(self, nodes: dict[str, frozenset[str]] | None = None):
        self._nodes = nodes if nodes is not None else {name: frozenset({LOOPBACK}) for name in NODE_NAMES}

    async def addresses(self):
        return self._nodes


PROJECT = "proj"
MODEL = "test-model"
BASE = "base/start"
PARTS = {protocol.TASK_GOAL: "g", protocol.TASK_BOUNDS: "b"}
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


@pytest.fixture(params=TOOLS_LANGS)
async def language_client(store, request):
    app = http.build_app(store, FakeNodes(), tools_lang=request.param)
    mcp_http.add_routes(app)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client, request.param


async def headers_for(store, name, role=protocol.ROLE_CLIENT):
    return {"Authorization": f"Bearer {await store.issue_token(name, role)}"}


@pytest.fixture
async def alice(store):
    return await headers_for(store, "alice")


@pytest.fixture
async def bob(store):
    return await headers_for(store, "bob")


async def rpc(client, headers, method, params=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = await client.post(protocol.HTTP_MCP_PATH, json=body, headers=headers)
    assert resp.status == 200
    return (await resp.json())["result"]


async def call(http_client, headers, tool, /, **arguments):
    result = await rpc(http_client, headers, "tools/call", {"name": tool, "arguments": arguments})
    text = result["content"][0]["text"]
    return result["isError"], json.loads(text) if not result["isError"] else text


async def register(client, store, headers, branch=BASE):
    is_error, _ = await call(client, headers, protocol.TOOL_PROJECT_ADD, name=PROJECT)
    assert not is_error
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    tree = await run(["git", "--git-dir", repo, "hash-object", "-t", "tree", "/dev/null"], timeout=60.0)
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    commit = await run(
        ["git", *ident, "--git-dir", repo, "commit-tree", tree.stdout_text.strip(), "-m", "b"], timeout=60.0
    )
    ref = protocol.HEADS_REF_PREFIX + branch
    await run(["git", "--git-dir", repo, "update-ref", ref, commit.stdout_text.strip()], timeout=60.0)


async def submit(client, headers, **overrides):
    arguments = {
        "project": PROJECT,
        "model": MODEL,
        **PARTS,
        "base_branch": BASE,
        **overrides,
    }
    return await call(client, headers, protocol.TOOL_SUBMIT, **arguments)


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


async def test_job_lifecycle(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    assert submitted["job"]["base_branch"] == BASE
    assert submitted["warnings"]

    _, page = await call(client, alice, protocol.TOOL_LIST, statuses=[protocol.STATUS_QUEUED])
    jobs = page["jobs"]
    assert [j["id"] for j in jobs] == [job_id]
    assert "task" not in jobs[0] and "params" not in jobs[0]
    assert jobs[0][protocol.PARAM_PROFILE] == protocol.DEFAULT_PROFILE
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert detail["task"] == "## Цель\ng\n\n## Границы\nb\n"

    claimed = await store.queue.dispatch.claim("pc", [MODEL])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await store.queue.post_from_executor(
        job_id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "как?"}, executor="pc"
    )

    _, waiting = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert waiting["question"] == "как?"
    _, page = await call(client, alice, protocol.TOOL_LIST, statuses=[protocol.STATUS_WAITING_OWNER])
    assert page["jobs"][0]["question"] == "как?"

    _, first = await call(client, alice, protocol.TOOL_INBOX)
    assert [m["kind"] for m in first["messages"]] == [protocol.MSG_QUESTION]
    _, again = await call(client, alice, protocol.TOOL_INBOX)
    assert again["messages"] == []
    _, history = await call(client, alice, protocol.TOOL_INBOX, unread=False, job_id=job_id)
    assert [(m["kind"], m["read"]) for m in history["messages"]] == [(protocol.MSG_QUESTION, True)]
    _, answered = await call(client, alice, protocol.TOOL_ANSWER, id=job_id, text="так")
    assert answered["status"] == protocol.STATUS_RUNNING

    _, stopped = await call(client, alice, protocol.TOOL_STOP, id=job_id)
    assert stopped["status"] == protocol.STATUS_STOPPED
    _, resumed = await call(client, alice, protocol.TOOL_RESUME, id=job_id, text="правки", model="other")
    assert resumed["status"] == protocol.STATUS_QUEUED
    assert resumed["warnings"]
    assert (await store.queue.lookup.get_job(job_id)).model == "other"
    _, unlocked = await call(client, alice, protocol.TOOL_RESUME, id=job_id, unlock=["tests/test_a.py"])
    assert unlocked["status"] == protocol.STATUS_QUEUED


async def test_known_model_gives_no_warning(client, store, alice):
    await register(client, store, alice)
    gateway = await store.issue_token("gw", protocol.ROLE_GATEWAY)
    principal = await store.authenticate(gateway)
    await store.heartbeat(principal, {protocol.FIELD_MODELS: [{protocol.MODEL_NAME: MODEL}]})
    _, catalog = await call(client, alice, protocol.TOOL_MODELS)
    assert [m[protocol.MODEL_NAME] for m in catalog] == [MODEL]
    _, submitted = await submit(client, alice)
    assert submitted["warnings"] == []


async def test_submit_without_base_branch_pushed(client, store, alice):
    await register(client, store, alice)
    is_error, text = await submit(client, alice, base_branch="base/missing")
    assert is_error and "git push" in text and "base/missing" in text
    assert protocol.TOOL_BASE in text and protocol.TOOL_BRANCHES in text
    assert await store.queue.lookup.list_jobs() == []


def goal_for_length(size):
    return "x" * (size - len(compose_task({**PARTS, protocol.TASK_GOAL: "x"})) + 1)


async def test_task_is_composed_from_parts_in_order(client, store, alice):
    await register(client, store, alice)
    parts = {
        protocol.TASK_BOUNDS: "Менять можно только a.py.",
        protocol.TASK_SOURCES: "docs/a.md",
        protocol.TASK_EXAMPLE: "b.py",
        protocol.TASK_GOAL: "Сейчас нет.\nНужно, чтобы было.",
    }
    _, submitted = await submit(client, alice, **parts)
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=submitted["job"]["id"])
    assert detail["task"] == (
        "## Цель\nСейчас нет.\nНужно, чтобы было.\n\n## Образец\nb.py\n\n"
        "## Источники\ndocs/a.md\n\n## Границы\nМенять можно только a.py.\n"
    )


@pytest.mark.parametrize(
    "overrides, fragment",
    [
        ({"task": "# t"}, "goal и bounds"),
        ({protocol.TASK_GOAL: "  "}, "нужно поле goal"),
        ({protocol.TASK_BOUNDS: ""}, "нужно поле bounds"),
    ],
)
async def test_submit_without_parts_is_refused(client, store, alice, overrides, fragment):
    await register(client, store, alice)
    is_error, text = await submit(client, alice, **overrides)
    assert is_error and fragment in text
    assert await store.queue.lookup.list_jobs() == []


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


async def test_task_at_limit_is_queued(client, store, alice):
    await register(client, store, alice)
    gateway = await store.issue_token("gw", protocol.ROLE_GATEWAY)
    principal = await store.authenticate(gateway)
    await store.heartbeat(principal, {protocol.FIELD_MODELS: [{protocol.MODEL_NAME: MODEL}]})
    goal = goal_for_length(protocol.TASK_LONG_CHARS)
    is_error, submitted = await submit(client, alice, goal=goal)
    assert not is_error
    assert submitted["job"]["id"]
    assert submitted["warnings"] == []


async def test_long_task_is_rejected(client, store, alice):
    await register(client, store, alice)
    size = protocol.TASK_LONG_CHARS + 1
    is_error, text = await submit(client, alice, goal=goal_for_length(size))
    assert is_error
    assert str(size) in text and "не поставлена" in text
    assert await store.queue.lookup.list_jobs() == []


async def test_title_heads_task_and_shows_in_list_and_status(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, title="  Заголовок задачи ")
    job_id = submitted["job"]["id"]
    assert submitted["job"][protocol.FIELD_TITLE] == "Заголовок задачи"
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert detail["task"] == "# Заголовок задачи\n\n## Цель\ng\n\n## Границы\nb\n"
    assert detail[protocol.FIELD_TITLE] == "Заголовок задачи"
    _, page = await call(client, alice, protocol.TOOL_LIST)
    assert [job[protocol.FIELD_TITLE] for job in page["jobs"]] == ["Заголовок задачи"]


@pytest.mark.parametrize("title", [None, "", "   "])
async def test_submit_without_title_keeps_task_as_before(client, store, alice, title):
    await register(client, store, alice)
    overrides = {} if title is None else {"title": title}
    _, submitted = await submit(client, alice, **overrides)
    _, detail = await call(client, alice, protocol.TOOL_STATUS, id=submitted["job"]["id"])
    assert detail["task"] == "## Цель\ng\n\n## Границы\nb\n"
    assert detail[protocol.FIELD_TITLE] == ""


async def test_multiline_title_is_refused(client, store, alice):
    await register(client, store, alice)
    is_error, text = await submit(client, alice, title="a\nb")
    assert is_error and "title — одна строка" in text
    assert await store.queue.lookup.list_jobs() == []


async def test_title_counts_toward_task_length(client, store, alice):
    await register(client, store, alice)
    goal = goal_for_length(protocol.TASK_LONG_CHARS)
    is_error, text = await submit(client, alice, goal=goal, title="T")
    assert is_error and "не поставлена" in text
    assert await store.queue.lookup.list_jobs() == []


async def test_long_bench_task_is_queued(client, store, alice):
    await register(client, store, alice)
    goal = goal_for_length(protocol.TASK_LONG_CHARS + 1)
    is_error, submitted = await submit(client, alice, goal=goal, purpose=protocol.PURPOSE_BENCH)
    assert not is_error
    assert submitted["job"]["id"]


async def test_submit_with_profile(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, profile="docs")
    assert submitted["job"]["params"]["profile"] == "docs"


async def test_submit_with_purpose(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, purpose="bench")
    assert submitted["job"]["params"]["purpose"] == "bench"


async def test_submit_with_depends_on(client, store, alice):
    await register(client, store, alice)
    _, first = await submit(client, alice)
    _, second = await submit(client, alice, depends_on=[first["job"]["id"]])
    assert second["job"]["params"]["depends_on"] == [first["job"]["id"]]


@pytest.mark.parametrize("deps", [0, 1, 2])
async def test_submit_without_base_branch_needs_single_dependency(client, store, alice, deps):
    await register(client, store, alice)
    first = [(await submit(client, alice))[1]["job"]["id"] for _ in range(deps)]
    arguments = {"project": PROJECT, "model": MODEL, **PARTS, "depends_on": first}
    is_error, reply = await call(client, alice, protocol.TOOL_SUBMIT, **arguments)
    assert is_error is (deps != 1)
    if deps == 1:
        assert reply["job"]["base_branch"] == protocol.AGENT_BRANCH_PREFIX + first[0]


async def test_devlab_test_with_depends_on_and_missing_ref(client, store, alice):
    await register(client, store, alice)
    _, first = await submit(client, alice)
    is_error, queued = await call(
        client, alice, protocol.TOOL_TEST, project=PROJECT, depends_on=[first["job"]["id"]]
    )
    assert not is_error
    expected_ref = protocol.AGENT_BRANCH_PREFIX + first["job"]["id"]
    assert queued["job"]["params"][protocol.FIELD_REF] == expected_ref
    assert queued["job"]["params"][protocol.PARAM_DEPENDS_ON] == [first["job"]["id"]]


async def test_devlab_test_with_fix_model(client, store, alice):
    await register(client, store, alice)
    _, first = await submit(client, alice)
    is_error, queued = await call(
        client,
        alice,
        protocol.TOOL_TEST,
        project=PROJECT,
        depends_on=[first["job"]["id"]],
        fix_model=MODEL,
    )
    assert not is_error
    assert queued["job"]["params"][protocol.PARAM_FIX_MODEL] == MODEL


async def test_devlab_test_fix_model_on_branch_ref(client, store, alice):
    await register(client, store, alice)
    is_error, queued = await call(
        client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, fix_model=MODEL
    )
    assert not is_error
    assert queued["job"]["params"][protocol.PARAM_FIX_MODEL] == MODEL


async def test_submit_with_fallback(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice, fallback="openrouter-free")
    assert submitted["job"]["params"]["fallback"] == "openrouter-free"


async def test_release_requires_waiting_owner(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    is_error, text = await call(client, alice, protocol.TOOL_RELEASE, id=submitted["job"]["id"])
    assert is_error and "release" in text


async def test_other_client_sees_nothing(client, store, alice, bob):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    assert (await call(client, bob, protocol.TOOL_LIST))[1]["jobs"] == []
    assert (await call(client, bob, protocol.TOOL_STATUS, id=job_id))[0]
    assert (await call(client, bob, protocol.TOOL_STOP, id=job_id))[0]
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    assert (await call(client, bob, protocol.TOOL_INBOX))[1]["messages"] == []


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


async def push_ref(store, name):
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    sha = await run(["git", "--git-dir", repo, "rev-parse", f"refs/heads/{BASE}"], timeout=60.0)
    await run(["git", "--git-dir", repo, "update-ref", f"refs/heads/{name}", sha.stdout_text.strip()], timeout=60.0)
    return sha.stdout_text.strip()


DONE = {
    protocol.PAYLOAD_EXIT_CODE: 1,
    protocol.PAYLOAD_DURATION_S: 3.0,
    protocol.PAYLOAD_SUMMARY: {
        protocol.SUMMARY_PASSED: 1,
        protocol.SUMMARY_FAILED: 1,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
    },
}


async def claim_test(store):
    return await store.queue.dispatch.claim("pc", [], [protocol.JOB_KIND_TEST])


async def test_devlab_test_queues_without_waiting(client, store, alice):
    await register(client, store, alice)
    await push_ref(store, "test/alice/1")
    is_error, queued = await call(
        client, alice, protocol.TOOL_TEST, project=PROJECT, ref="test/alice/1", args=["-x"]
    )
    assert not is_error
    assert queued["result"] is None
    job = queued["job"]
    assert (job["kind"], job["status"]) == (protocol.JOB_KIND_TEST, protocol.STATUS_QUEUED)
    assert job["params"][protocol.FIELD_ARGS] == ["-x"]
    assert (await claim_test(store)).id == job["id"]


async def test_devlab_test_accepts_sha(client, store, alice):
    await register(client, store, alice)
    sha = await push_ref(store, "test/alice/1")
    is_error, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=sha)
    assert not is_error and queued["job"]["params"][protocol.FIELD_REF] == sha


@pytest.mark.parametrize("ref", ["test/alice/nope", "0" * 40, "-x"])
async def test_devlab_test_missing_ref_hints_push(client, store, alice, ref):
    await register(client, store, alice)
    is_error, text = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=ref)
    assert is_error and "git push" in text and "test/alice/" in text
    assert await store.queue.lookup.list_jobs() == []


@pytest.mark.parametrize("wait", [-1, protocol.TEST_WAIT_MAX_S + 1])
async def test_devlab_test_wait_is_bounded(client, store, alice, wait):
    await register(client, store, alice)
    is_error, _ = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=wait)
    assert is_error


async def test_devlab_test_wait_returns_result_in_time(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    job = None
    while job is None:
        await asyncio.sleep(0.01)
        job = await claim_test(store)
    assert not waiting.done()
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    is_error, done = await asyncio.wait_for(waiting, 2)
    assert not is_error
    assert done["job"]["status"] == protocol.STATUS_DONE
    assert done["result"][protocol.PAYLOAD_EXIT_CODE] == 1


async def test_devlab_test_wait_survives_requeue(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    job = None
    while job is None:
        await asyncio.sleep(0.01)
        job = await claim_test(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_REQUEUE, executor="pc")
    await asyncio.sleep(0.05)
    assert not waiting.done()
    again = await claim_test(store)
    assert again.id == job.id
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    is_error, done = await asyncio.wait_for(waiting, 2)
    assert not is_error
    assert done["job"]["status"] == protocol.STATUS_DONE


async def test_devlab_status_of_test_job_carries_result(client, store, alice):
    await register(client, store, alice)
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job_id = queued["job"]["id"]
    _, before = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert before["result"] is None
    job = await claim_test(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    _, after = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert after["status"] == protocol.STATUS_DONE
    assert after["result"][protocol.PAYLOAD_EXIT_CODE] == 1
    assert after["result"][protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_FAILED] == 1


async def test_devlab_status_of_agent_job_has_no_result(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    _, view = await call(client, alice, protocol.TOOL_STATUS, id=submitted["job"]["id"])
    assert "result" not in view


async def test_devlab_test_wait_failure_returns_reason(client, store, alice):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    job = None
    while job is None:
        await asyncio.sleep(0.01)
        job = await claim_test(store)
    await store.queue.post_from_executor(
        job.id, protocol.MSG_FAILED, {protocol.PAYLOAD_TEXT: "нет образа"}, executor="pc"
    )
    _, failed = await asyncio.wait_for(waiting, 2)
    assert failed["job"]["status"] == protocol.STATUS_FAILED
    assert failed["result"][protocol.PAYLOAD_TEXT] == "нет образа"


async def test_devlab_test_wait_timeout_returns_id_and_result_goes_to_inbox(
    client, store, alice, monkeypatch
):
    await register(client, store, alice)
    monkeypatch.setattr(protocol, "TEST_WAIT_MAX_S", 1)
    started = asyncio.get_running_loop().time()
    is_error, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=1)
    assert not is_error and queued["result"] is None
    assert queued["job"]["status"] == protocol.STATUS_QUEUED
    assert asyncio.get_running_loop().time() - started < 3
    job = await claim_test(store)
    await store.queue.post_from_executor(job.id, protocol.MSG_TEST_DONE, DONE, executor="pc")
    _, inbox = await call(client, alice, protocol.TOOL_INBOX)
    assert [m["kind"] for m in inbox["messages"]] == [protocol.MSG_TEST_DONE]


@pytest.mark.parametrize("tool", [protocol.TOOL_STATUS, protocol.TOOL_INBOX])
async def test_repeated_identical_call_is_marked_unchanged(client, store, alice, bob, tool):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    arguments = {protocol.FIELD_ID: submitted["job"]["id"]} if tool == protocol.TOOL_STATUS else {}
    _, first = await call(client, alice, tool, **arguments)
    _, second = await call(client, alice, tool, **arguments)
    _, third = await call(client, alice, tool, **arguments)
    assert protocol.FIELD_UNCHANGED not in first
    assert second[protocol.FIELD_UNCHANGED] is True
    assert third[protocol.FIELD_UNCHANGED] is True
    assert second[protocol.FIELD_NOTE]


async def grow_progress_counters(store, job_id):
    await store.queue.post_from_executor(
        job_id,
        protocol.MSG_STEP_DONE,
        {protocol.PAYLOAD_TOKENS: 500, protocol.PAYLOAD_COST_USD: 0.25},
        executor="pc",
    )
    await store.queue.observation.note_live({job_id: {protocol.FIELD_MODEL_STEPS: 7, protocol.FIELD_FOLDS: 1}})


async def ask_question(store, job_id):
    await store.queue.post_from_executor(
        job_id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "как?"}, executor="pc"
    )


@pytest.mark.parametrize(
    ("change", "expect_unchanged"),
    [(grow_progress_counters, True), (ask_question, False)],
    ids=["counters_grew", "status_changed"],
)
async def test_running_job_status_is_unchanged_only_without_meaningful_change(
    client, store, alice, change, expect_unchanged
):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    await change(store, job_id)
    _, after = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert (protocol.FIELD_UNCHANGED in after) is expect_unchanged


async def test_unchanged_is_kept_per_client(client, store, alice, bob):
    await call(client, alice, protocol.TOOL_INBOX)
    await call(client, alice, protocol.TOOL_INBOX)
    _, other = await call(client, bob, protocol.TOOL_INBOX)
    assert protocol.FIELD_UNCHANGED not in other


async def test_inbox_with_new_message_is_not_unchanged(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    await call(client, alice, protocol.TOOL_INBOX)
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(
        job_id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "как?"}, executor="pc"
    )
    _, news = await call(client, alice, protocol.TOOL_INBOX)
    assert protocol.FIELD_UNCHANGED not in news
    assert len(news["messages"]) == 1


async def test_inbox_drops_test_log_and_filters_by_date(client, store, alice):
    await register(client, store, alice)
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job = await claim_test(store)
    long_log = "." * 5000
    await store.queue.post_from_executor(
        job.id, protocol.MSG_TEST_DONE, {**DONE, protocol.PAYLOAD_TAIL: long_log}, executor="pc"
    )
    _, later = await call(client, alice, protocol.TOOL_INBOX, after="2999-01-01")
    assert later["messages"] == []
    _, found = await call(client, alice, protocol.TOOL_INBOX, job_id=queued["job"]["id"], before="2999-01-01")
    [message] = found["messages"]
    assert message["kind"] == protocol.MSG_TEST_DONE
    assert protocol.PAYLOAD_TAIL not in message["payload"]
    is_error, text = await call(client, alice, protocol.TOOL_INBOX, after="вчера")
    assert is_error and "вчера" in text


async def test_devlab_test_wait_does_not_block_other_requests(client, store, alice, bob):
    await register(client, store, alice)
    waiting = asyncio.create_task(call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE, wait=30))
    await asyncio.sleep(0.1)
    assert not waiting.done()
    is_error, projects = await asyncio.wait_for(call(client, bob, protocol.TOOL_PROJECTS), 1)
    assert not is_error and projects == [PROJECT]
    assert (await asyncio.wait_for(client.get(protocol.HTTP_HEALTH_PATH), 1)).status == 200
    waiting.cancel()


async def test_devlab_test_log_returns_tail_and_ref(client, store, alice, bob, monkeypatch):
    await register(client, store, alice)
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job_id = queued["job"]["id"]
    is_error, text = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id)
    assert is_error and "нет файла" in text
    directory = store.logs_root / job_id
    directory.mkdir(parents=True)
    (directory / protocol.LOG_FILE_OUTPUT).write_text("0123456789")
    (directory / protocol.LOG_FILE_JUNIT).write_text("<xml/>")
    _, full = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id)
    assert (full["text"], full["truncated"], full["bytes"], full["ref"]) == (
        "0123456789",
        False,
        10,
        BASE,
    )
    monkeypatch.setattr(protocol, "LOG_TAIL_MAX_BYTES", 4)
    _, tail = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id)
    assert (tail["text"], tail["truncated"]) == ("6789", True)
    _, junit = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_JUNIT)
    assert junit["text"] == "ml/>"
    is_error, _ = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file="../x")
    assert is_error
    is_error, _ = await call(client, bob, protocol.TOOL_TEST_LOG, id=job_id)
    assert is_error


async def test_devlab_test_log_rejects_agent_job(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    is_error, _ = await call(client, alice, protocol.TOOL_TEST_LOG, id=submitted["job"]["id"])
    assert is_error


async def test_devlab_test_log_serves_agent_steps_journal(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    directory = store.logs_root / job_id
    directory.mkdir(parents=True)
    (directory / protocol.LOG_FILE_STEPS).write_text('{"step": 1}\n')
    _, data = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_STEPS)
    assert data["text"] == '{"step": 1}\n'
    assert protocol.FIELD_REF not in data
    is_error, _ = await call(client, alice, protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_JUNIT)
    assert is_error


async def test_devlab_review_writes_and_reads(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    claimed = await store.queue.dispatch.claim("pc", [MODEL])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await store.queue.post_from_executor(job_id, protocol.MSG_DONE, executor="pc")

    is_error, written = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED_WITH_FIXES,
        issues=[{"tag": protocol.ISSUE_SCOPE, "note": "лишний рефакторинг"}],
        fix_commit="abc123",
        tests="test_job_id",
    )
    assert not is_error
    assert written[protocol.FIELD_VERDICT] == protocol.REVIEW_ACCEPTED_WITH_FIXES
    assert written[protocol.FIELD_ISSUES] == [{"tag": protocol.ISSUE_SCOPE, "note": "лишний рефакторинг"}]
    assert written[protocol.FIELD_FIX_COMMIT] == "abc123"
    assert written[protocol.FIELD_TESTS] == "test_job_id"

    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS)
    assert not is_error
    assert len(reviews_list["reviews"]) == 1
    review = reviews_list["reviews"][0]
    assert review[protocol.FIELD_VERDICT] == protocol.REVIEW_ACCEPTED_WITH_FIXES
    assert review[protocol.FIELD_ISSUES] == [{"tag": protocol.ISSUE_SCOPE, "note": "лишний рефакторинг"}]
    assert review[protocol.FIELD_FIX_COMMIT] == "abc123"
    assert review[protocol.FIELD_TESTS] == "test_job_id"


async def test_devlab_review_invalid_verdict_is_tool_error(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    is_error, text = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict="invalid_verdict",
        issues=[],
    )
    assert is_error
    assert "вердикт" in text.lower()


async def test_devlab_review_invalid_issue_tag_is_tool_error(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    is_error, text = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED,
        issues=[{"tag": "bad_tag", "note": "note"}],
    )
    assert is_error
    assert "метка" in text.lower()


@pytest.mark.parametrize(
    "tag",
    [protocol.ISSUE_SCOPE, protocol.ISSUE_TASK_SPEC],
)
async def test_devlab_review_accepts_issue_tag(client, store, alice, tag):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    is_error, written = await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED,
        issues=[{"tag": tag, "note": "note"}],
    )
    assert not is_error
    assert written[protocol.FIELD_ISSUES] == [{"tag": tag, "note": "note"}]


async def test_devlab_reviews_filter_by_model_and_since(client, store, alice):
    await register(client, store, alice)
    _, submitted = await submit(client, alice)
    job_id = submitted["job"]["id"]
    claimed = await store.queue.dispatch.claim("pc", [MODEL])
    assert claimed and claimed.id == job_id
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    await store.queue.post_from_executor(job_id, protocol.MSG_DONE, executor="pc")

    await call(
        client,
        alice,
        protocol.TOOL_REVIEW,
        id=job_id,
        verdict=protocol.REVIEW_ACCEPTED,
        issues=[],
    )

    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS, model=MODEL)
    assert not is_error
    assert len(reviews_list["reviews"]) == 1

    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS, model="other")
    assert not is_error
    assert reviews_list["reviews"] == []

    from datetime import datetime, timedelta

    future = (datetime.now() + timedelta(days=1)).isoformat()
    is_error, reviews_list = await call(client, alice, protocol.TOOL_REVIEWS, since=future)
    assert not is_error
    assert reviews_list["reviews"] == []


async def test_epic_tools_submit_refuse_and_read(client, store, alice, bob):
    await register(client, store, alice)
    task = {"title": "t", **PARTS, "model": MODEL, "paths": ["src/a.py"]}
    refused, text = await call(
        client,
        alice,
        protocol.TOOL_EPIC_SUBMIT,
        project=PROJECT,
        base_branch=BASE,
        tasks=[{**task, "paths": []}],
    )
    assert refused
    assert "paths пуст" in text
    ok, created = await call(
        client, alice, protocol.TOOL_EPIC_SUBMIT, project=PROJECT, base_branch=BASE, tasks=[task]
    )
    assert not ok
    epic_id = created["epic"]["id"]
    assert created["epic"]["branch"] == protocol.EPIC_BRANCH_PREFIX + epic_id
    assert created["warnings"]
    ok, seen = await call(client, alice, protocol.TOOL_EPIC, id=epic_id)
    assert not ok
    assert seen["tasks"][0]["job_id"]
    foreign, _ = await call(client, bob, protocol.TOOL_EPIC, id=epic_id)
    assert foreign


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


@pytest.mark.parametrize("arguments", [{"limit": 0}, {"limit": mcp_tools.LIST_MAX_LIMIT + 1}, {"offset": -1}])
async def test_list_rejects_bad_page(client, store, alice, arguments):
    is_error, text = await call(client, alice, protocol.TOOL_LIST, **arguments)
    assert is_error and text


async def test_list_pages_newest_first_with_total(client, store, alice):
    await register(client, store, alice)
    submitted = [(await submit(client, alice))[1]["job"]["id"] for _ in range(3)]
    _, first = await call(client, alice, protocol.TOOL_LIST, limit=2)
    assert first["total"] == 3
    assert [job["id"] for job in first["jobs"]] == submitted[:0:-1]
    _, rest = await call(client, alice, protocol.TOOL_LIST, limit=2, offset=2)
    assert [job["id"] for job in rest["jobs"]] == [submitted[0]]


async def all_jobs_app(store, name):
    app = http.build_app(store, FakeNodes(), all_jobs_clients=frozenset({name}), tools_lang="ru")
    mcp_http.add_routes(app)
    return app


async def test_all_jobs_client_sees_and_runs_foreign_jobs(store, alice):
    operator = await headers_for(store, "other")
    async with TestClient(TestServer(await all_jobs_app(store, "other"))) as client:
        await register(client, store, alice)
        _, submitted = await submit(client, alice)
        job_id = submitted["job"]["id"]
        _, page = await call(client, operator, protocol.TOOL_LIST)
        assert [job["id"] for job in page["jobs"]] == [job_id]
        assert page["jobs"][0]["client"] == "alice"
        _, mine = await call(client, operator, protocol.TOOL_LIST, client="other")
        assert mine["jobs"] == []
        assert not (await call(client, operator, protocol.TOOL_STATUS, id=job_id))[0]
        _, stopped = await call(client, operator, protocol.TOOL_STOP, id=job_id)
        assert stopped["status"] == protocol.STATUS_STOPPED
        _, resumed = await call(client, operator, protocol.TOOL_RESUME, id=job_id, text="ещё")
        assert resumed["status"] == protocol.STATUS_QUEUED
        assert (await store.queue.lookup.get_job(job_id)).client == "alice"
        _, own = await submit(client, operator)
        assert own["job"]["client"] == "other"
        assert (await call(client, alice, protocol.TOOL_STATUS, id=own["job"]["id"]))[0]


async def test_all_jobs_client_reads_foreign_epic(store, alice):
    operator = await headers_for(store, "other")
    async with TestClient(TestServer(await all_jobs_app(store, "other"))) as client:
        await register(client, store, alice)
        task = {"title": "t", **PARTS, "model": MODEL, "paths": ["src/a.py"]}
        _, created = await call(
            client, alice, protocol.TOOL_EPIC_SUBMIT, project=PROJECT, base_branch=BASE, tasks=[task]
        )
        epic_id = created["epic"]["id"]
        is_error, seen = await call(client, operator, protocol.TOOL_EPIC, id=epic_id)
        assert not is_error and seen["tasks"][0]["job_id"]
        _, stopped = await call(client, operator, protocol.TOOL_EPIC_STOP, id=epic_id)
        assert stopped


async def commit_in(repo, message, parent=None):
    tree = await run(["git", "--git-dir", repo, "hash-object", "-t", "tree", "/dev/null"], timeout=60.0)
    ident = ["-c", "user.name=t", "-c", "user.email=t@t"]
    parents = ["-p", parent] if parent else []
    commit = await run(
        ["git", *ident, "--git-dir", repo, "commit-tree", tree.stdout_text.strip(), *parents, "-m", message],
        timeout=60.0,
    )
    return commit.stdout_text.strip()


@pytest.fixture
async def upstream(tmp_path):
    repo = str(tmp_path / "upstream.git")
    await run(["git", "init", "--bare", "--initial-branch=main", repo], timeout=60.0)
    first = await commit_in(repo, "first")
    second = await commit_in(repo, "second", first)
    await run(["git", "--git-dir", repo, "update-ref", "refs/heads/main", second], timeout=60.0)
    await run(["git", "--git-dir", repo, "update-ref", "refs/tags/v1.2", first], timeout=60.0)
    await run(["git", "--git-dir", repo, "update-ref", "refs/tags/v1.10", second], timeout=60.0)
    await run(["git", "--git-dir", repo, "update-ref", "refs/heads/dev/old", first], timeout=60.0)
    await run(["git", "--git-dir", repo, "update-ref", "refs/tags/web-v1.3", first], timeout=60.0)
    return {"url": repo, "main": second, "v1.2": first, "v1.10": second}


@pytest.fixture
async def upstream_client(store, upstream):
    app = http.build_app(store, FakeNodes(), upstreams={PROJECT: upstream["url"]}, tools_lang="ru")
    mcp_http.add_routes(app)
    async with TestClient(TestServer(app)) as test_client:
        yield test_client


async def test_branches_hide_service_prefixes_unless_asked(client, store, alice):
    await register(client, store, alice)
    for name in ("wip/x", "test/alice/1", "agent/abc"):
        await push_ref(store, name)
    _, listed = await call(client, alice, protocol.TOOL_BRANCHES, project=PROJECT)
    names = {branch["branch"] for branch in listed["hub"]}
    assert {BASE, "agent/abc"} <= names
    assert not names & {"wip/x", "test/alice/1"}
    assert listed["upstream"] is None
    _, wip = await call(client, alice, protocol.TOOL_BRANCHES, project=PROJECT, prefix="wip/")
    assert [branch["branch"] for branch in wip["hub"]] == ["wip/x"]


async def test_branches_list_upstream_heads_then_newest_tags(upstream_client, store, alice):
    await register(upstream_client, store, alice)
    _, listed = await call(upstream_client, alice, protocol.TOOL_BRANCHES, project=PROJECT)
    assert listed["upstream"] == ["main", "v1.10", "web-v1.3", "v1.2", "dev/old"]
    _, limited = await call(upstream_client, alice, protocol.TOOL_BRANCHES, project=PROJECT, limit=1)
    assert limited["upstream"] == ["main"] and limited["upstream_total"] == 5


async def test_base_from_hub_branch_then_submit(client, store, alice):
    await register(client, store, alice)
    sha = await push_ref(store, "agent/abc")
    is_error, made = await call(
        client, alice, protocol.TOOL_BASE, project=PROJECT, name="next", from_ref="agent/abc"
    )
    assert not is_error
    assert made == {"base_branch": "base/next", "sha": sha, "source": "hub", "previous_sha": ""}
    is_error, _ = await submit(client, alice, base_branch="base/next")
    assert not is_error


@pytest.mark.parametrize("ref", ["main", "v1.2"])
async def test_base_from_upstream_ref_moves_existing_base(upstream_client, store, alice, upstream, ref):
    await register(upstream_client, store, alice)
    old = await push_ref(store, "base/vpn")
    is_error, made = await call(
        upstream_client, alice, protocol.TOOL_BASE, project=PROJECT, name="vpn", from_ref=ref
    )
    assert not is_error
    assert (made["sha"], made["source"], made["previous_sha"]) == (upstream[ref], "upstream", old)
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    head = await run(["git", "--git-dir", repo, "rev-parse", "refs/heads/base/vpn"], timeout=60.0)
    assert head.stdout_text.strip() == upstream[ref]


@pytest.mark.parametrize(
    "arguments, fragment",
    [
        ({"name": "Base/X", "from_ref": BASE}, "name"),
        ({"name": "ok", "from_ref": "-x"}, "from_ref"),
        ({"name": "ok", "from_ref": "nope"}, protocol.TOOL_BRANCHES),
        ({"project": "ghost", "name": "ok", "from_ref": BASE}, protocol.TOOL_PROJECTS),
    ],
)
async def test_base_rejects_bad_arguments(client, store, alice, arguments, fragment):
    await register(client, store, alice)
    is_error, text = await call(client, alice, protocol.TOOL_BASE, **{"project": PROJECT, **arguments})
    assert is_error and fragment in text


async def test_base_unknown_upstream_ref_points_to_branches(upstream_client, store, alice):
    await register(upstream_client, store, alice)
    is_error, text = await call(
        upstream_client, alice, protocol.TOOL_BASE, project=PROJECT, name="ok", from_ref="v9"
    )
    assert is_error and protocol.TOOL_BRANCHES in text


async def commit_file(store, branch, parent_branch, path, content):
    repo = str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")
    checkout = store.git_root / f"checkout-{branch.replace('/', '-')}"
    await run(["git", "clone", "--quiet", "--branch", parent_branch, repo, str(checkout)], timeout=60.0)
    target = checkout / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    work = ["git", "-C", str(checkout), "-c", "user.name=t", "-c", "user.email=t@t"]
    await run([*work, "add", path], timeout=60.0)
    await run([*work, "commit", "--quiet", "-m", "c"], timeout=60.0)
    await run(
        ["git", "--git-dir", repo, "fetch", "--quiet", str(checkout), f"HEAD:refs/heads/{branch}"],
        timeout=60.0,
    )


async def test_file_reads_lines_from_agent_branch(client, store, alice):
    await register(client, store, alice)
    await commit_file(store, "agent/abc", BASE, "plans/x.json", "one\ntwo\nthree\n")
    is_error, read = await call(
        client,
        alice,
        protocol.TOOL_FILE,
        project=PROJECT,
        ref="agent/abc",
        path="plans/x.json",
        start_line=2,
        max_lines=1,
    )
    assert not is_error, read
    assert (read["text"], read["total_lines"]) == ("two", 3)


async def test_diff_shows_agent_changes_against_base(client, store, alice):
    await register(client, store, alice)
    await commit_file(store, "agent/abc", BASE, "src/new.py", "x = 1\n")
    is_error, shown = await call(
        client, alice, protocol.TOOL_DIFF, project=PROJECT, ref="agent/abc", base=BASE
    )
    assert not is_error, shown
    assert "src/new.py" in shown["stat"] and "+x = 1" in shown["patch"] and not shown["truncated"]
    _, cut = await call(
        client, alice, protocol.TOOL_DIFF, project=PROJECT, ref="agent/abc", base=BASE, max_chars=5
    )
    assert cut["truncated"] and len(cut["patch"]) == 5


@pytest.mark.parametrize(
    "tool, arguments, fragment",
    [
        (protocol.TOOL_FILE, {"ref": "agent/none", "path": "a"}, protocol.TOOL_BRANCHES),
        (protocol.TOOL_FILE, {"ref": BASE, "path": "../etc"}, "path"),
        (protocol.TOOL_FILE, {"ref": BASE, "path": "missing.txt"}, "missing.txt"),
        (protocol.TOOL_DIFF, {"ref": "-x", "base": BASE}, "ref"),
        (protocol.TOOL_DIFF, {"ref": BASE, "base": "base/none"}, "base"),
    ],
)
async def test_file_and_diff_reject_bad_arguments(client, store, alice, tool, arguments, fragment):
    await register(client, store, alice)
    is_error, text = await call(client, alice, tool, project=PROJECT, **arguments)
    assert is_error and fragment in text
