from __future__ import annotations

import json

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub import http, mcp_http
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_parts import compose_task
from sa_home_devlab.hub.tool_texts import TOOLS_LANGS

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


def goal_for_length(size):
    return "x" * (size - len(compose_task({**PARTS, protocol.TASK_GOAL: "x"})) + 1)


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


async def all_jobs_app(store, name):
    app = http.build_app(store, FakeNodes(), all_jobs_clients=frozenset({name}), tools_lang="ru")
    mcp_http.add_routes(app)
    return app
