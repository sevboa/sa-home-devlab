from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.hub import refpolicy
from sa_home_devlab.hub.store import HubStore

PROJECT = "demo"
ZERO = refpolicy.ZERO_SHA
SHA = "a" * 40


@pytest.fixture
async def store(tmp_path):
    (tmp_path / "hub").mkdir()
    hub_store = HubStore(tmp_path / "hub")
    await hub_store.open()
    yield hub_store
    await hub_store.close()


@pytest.fixture
async def tokens(store):
    return {
        protocol.ROLE_CLIENT: await store.issue_token("laptop", protocol.ROLE_CLIENT),
        protocol.ROLE_EXECUTOR: await store.issue_token("pc", protocol.ROLE_EXECUTOR),
    }


LOOPBACK = "127.0.0.1"


class FakeNodes:
    def __init__(self, nodes: dict[str, frozenset[str]] | None = None):
        self._nodes = nodes if nodes is not None else {
            "laptop": frozenset({LOOPBACK}),
            "pc": frozenset({LOOPBACK}),
            "gw": frozenset({LOOPBACK}),
        }

    async def addresses(self):
        return self._nodes


@pytest.mark.parametrize(
    ("role", "ref", "old", "new", "allowed"),
    [
        (protocol.ROLE_EXECUTOR, "refs/heads/wip/x", ZERO, SHA, True),
        (protocol.ROLE_EXECUTOR, "refs/heads/wip/x", SHA, SHA, True),
        (protocol.ROLE_EXECUTOR, "refs/heads/wip/x", SHA, ZERO, True),
        (protocol.ROLE_EXECUTOR, "refs/heads/agent/x", ZERO, SHA, True),
        (protocol.ROLE_EXECUTOR, "refs/heads/agent/x", SHA, SHA, True),
        (protocol.ROLE_EXECUTOR, "refs/heads/agent/x", SHA, ZERO, False),
        (protocol.ROLE_EXECUTOR, "refs/heads/base/x", ZERO, SHA, False),
        (protocol.ROLE_EXECUTOR, "refs/heads/master", SHA, SHA, False),
        (protocol.ROLE_EXECUTOR, "refs/heads/wip/", ZERO, SHA, False),
        (protocol.ROLE_EXECUTOR, "refs/tags/wip/x", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "refs/heads/base/x", ZERO, SHA, True),
        (protocol.ROLE_CLIENT, "refs/heads/base/x", SHA, SHA, True),
        (protocol.ROLE_CLIENT, "refs/heads/base/x", SHA, ZERO, True),
        (protocol.ROLE_CLIENT, "refs/heads/agent/x", SHA, ZERO, True),
        (protocol.ROLE_CLIENT, "refs/heads/agent/x", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "refs/heads/archive/agent/x", ZERO, SHA, True),
        (protocol.ROLE_CLIENT, "refs/heads/archive/agent/x", SHA, SHA, False),
        (protocol.ROLE_CLIENT, "refs/heads/archive/agent/x", SHA, ZERO, False),
        (protocol.ROLE_EXECUTOR, "refs/heads/archive/agent/x", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "refs/heads/wip/x", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "refs/heads/main", SHA, SHA, False),
        (protocol.ROLE_CLIENT, "refs/heads/master", SHA, ZERO, False),
        (protocol.ROLE_GATEWAY, "refs/heads/base/x", ZERO, SHA, False),
        ("", "refs/heads/base/x", ZERO, SHA, False),
    ],
)
def test_check_ref(role, ref, old, new, allowed):
    assert (refpolicy.check_ref(role, ref, old, new) is None) is allowed


def test_check_updates_reports_each_bad_line():
    lines = [f"{ZERO} {SHA} refs/heads/base/a", f"{ZERO} {SHA} refs/heads/master", "junk"]
    assert len(refpolicy.check_updates(protocol.ROLE_CLIENT, lines)) == 2


@pytest.mark.parametrize(
    ("role", "user", "ref", "old", "new", "allowed"),
    [
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/laptop/1", ZERO, SHA, True),
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/laptop/a/b", SHA, SHA, True),
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/laptop/1", SHA, ZERO, False),
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/other/1", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/laptop/", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/laptop", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "laptop", "refs/heads/test/laptop2/1", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "", "refs/heads/test/laptop/1", ZERO, SHA, False),
        (protocol.ROLE_CLIENT, "a/b", "refs/heads/test/a/b/1", ZERO, SHA, False),
        (protocol.ROLE_EXECUTOR, "pc", "refs/heads/test/laptop/1", SHA, ZERO, True),
        (protocol.ROLE_EXECUTOR, "pc", "refs/heads/test/laptop/1", ZERO, SHA, False),
        (protocol.ROLE_EXECUTOR, "pc", "refs/heads/test/laptop/1", SHA, SHA, False),
        (protocol.ROLE_GATEWAY, "gw", "refs/heads/test/gw/1", ZERO, SHA, False),
    ],
)
def test_check_ref_test_branches(role, user, ref, old, new, allowed):
    assert (refpolicy.check_ref(role, ref, old, new, user) is None) is allowed


def test_hub_store_git_root(store):
    assert store.git_root is not None
    assert store.git_root.name == "git"


def test_split_repo_path_valid():
    from sa_home_devlab.hub.git_http import split_repo_path
    assert split_repo_path("demo.git/info/refs") == ("demo", "info/refs")


def test_split_repo_path_no_suffix():
    from sa_home_devlab.hub.git_http import split_repo_path
    assert split_repo_path("demo/info/refs") is None


def test_split_repo_path_traversal():
    from sa_home_devlab.hub.git_http import split_repo_path
    assert split_repo_path("demo.git/../etc/passwd") is None


def test_split_repo_path_bad_name():
    from sa_home_devlab.hub.git_http import split_repo_path
    assert split_repo_path("A.git/info/refs") is None


def test_parse_cgi_head():
    from sa_home_devlab.hub.git_http import parse_cgi_head
    head = b"Status: 200 OK\r\nContent-Type: application/x-git-upload-pack-result\r\n"
    status, headers = parse_cgi_head(head)
    assert status == 200
    assert headers["Content-Type"] == "application/x-git-upload-pack-result"


def test_parse_cgi_head_custom_status():
    from sa_home_devlab.hub.git_http import parse_cgi_head
    head = b"Status: 403 Forbidden\r\n"
    status, _headers = parse_cgi_head(head)
    assert status == 403


def test_feed_stdin_exists():
    from sa_home_devlab.hub.git_http import feed_stdin
    assert asyncio.iscoroutinefunction(feed_stdin)


def test_cgi_env_sets_protocol_vars():
    from sa_home_devlab.hub.git_http import cgi_env
    from sa_home_devlab.hub.store import Principal

    class FakeStore:
        git_root = Path("/tmp/git")

    class FakeApp(dict):
        pass

    principal = Principal("laptop", protocol.ROLE_CLIENT)

    class FakeRequest:
        method = "GET"
        query_string = "service=git-upload-pack"
        remote = "127.0.0.1"
        app = FakeApp()

        def __init__(self):
            self.headers: dict = {}

        def __getitem__(self, key):
            return principal

    FakeApp.__contains__ = lambda self, key: True
    FakeApp.__getitem__ = lambda self, key: FakeStore()

    result = cgi_env(FakeRequest(), "demo.git/info/refs")
    assert result.get(protocol.GIT_ENV_USER) == "laptop"
    assert result.get(protocol.GIT_ENV_ROLE) == protocol.ROLE_CLIENT
    assert result.get("GIT_HTTP_EXPORT_ALL") == "1"
    assert result.get("PATH_INFO") == "/demo.git/info/refs"


def test_principal_key_exists():
    from sa_home_devlab.hub.http import PRINCIPAL_KEY
    assert PRINCIPAL_KEY is not None


def test_store_key_exists():
    from sa_home_devlab.hub.http import STORE_KEY
    assert STORE_KEY is not None


def test_roles_decorator_exists():
    from sa_home_devlab.hub.http import roles
    assert callable(roles)


def test_build_app_exists():
    from sa_home_devlab.hub.http import build_app
    assert callable(build_app)


@pytest.mark.parametrize("name", ["", "../x", "a/b", "A", "a.b", "-x", "x y"])
async def test_add_project_rejects_bad_names(store, name):
    from sa_home_devlab.hub.errors import HubError
    with pytest.raises(HubError):
        await store.queue.projects.add_project(name)


async def test_health_endpoint(store):
    from sa_home_devlab.hub.http import build_app
    app = build_app(store, FakeNodes())
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(protocol.HTTP_HEALTH_PATH)
        assert resp.status == 200
        body = await resp.json()
        assert body[protocol.FIELD_OK] is True


async def test_fetch_without_token_is_401(store):
    from sa_home_devlab.hub.git_http import add_routes
    from sa_home_devlab.hub.http import build_app
    app = build_app(store, FakeNodes())
    add_routes(app)
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/git/{PROJECT}.git/info/refs?service=git-upload-pack")
        assert resp.status == 401


async def test_gateway_cannot_read_repos(store):
    from sa_home_devlab.hub.git_http import add_routes
    from sa_home_devlab.hub.http import build_app
    gateway_token = await store.issue_token("gw", protocol.ROLE_GATEWAY)
    app = build_app(store, FakeNodes())
    add_routes(app)
    headers = {"Authorization": f"Bearer {gateway_token}"}
    async with TestClient(TestServer(app)) as client:
        resp = await client.get(f"/git/{PROJECT}.git/info/refs?service=git-upload-pack", headers=headers)
        assert resp.status == 403


async def test_unknown_project_is_404(store, tokens):
    from sa_home_devlab.hub.git_http import add_routes
    from sa_home_devlab.hub.http import build_app
    app = build_app(store, FakeNodes())
    add_routes(app)
    headers = {"Authorization": f"Bearer {tokens[protocol.ROLE_CLIENT]}"}
    async with TestClient(TestServer(app)) as client:
        resp = await client.get("/git/nope.git/info/refs?service=git-upload-pack", headers=headers)
        assert resp.status == 404


def test_hook_script_format():
    from sa_home_devlab.hub.repos import hook_script
    script = hook_script("/opt/my python/bin/python")
    assert script.startswith("#!/bin/sh\n")
    assert "'/opt/my python/bin/python' -m sa_home_devlab.hub.refpolicy" in script


def test_repo_path():
    from sa_home_devlab.hub.repos import repo_path
    result = repo_path(Path("/data/git"), "demo")
    assert result == Path("/data/git/demo.git")


async def test_merge_branch_fast_forward(tmp_path):
    from sa_home_devlab.hub.repos import create_branch, init_bare, merge_branch, rev
    git_root = tmp_path / "git"
    await init_bare(git_root, "demo")
    await create_branch(git_root, "demo", "base/x", "master")
    sha_before = await rev(git_root, "demo", "base/x")
    result = await merge_branch(git_root, "demo", "base/x", "base/x", "merge")
    assert result == sha_before


async def test_merge_branch_no_working_copy(tmp_path):
    from sa_home_devlab.hub.repos import create_branch, init_bare, merge_branch, rev
    git_root = tmp_path / "git"
    await init_bare(git_root, "demo")
    await create_branch(git_root, "demo", "base/x", "master")
    await create_branch(git_root, "demo", "wip/y", "base/x")
    result = await merge_branch(git_root, "demo", "base/x", "wip/y", "merge wip into base")
    assert result != ZERO
    assert result == await rev(git_root, "demo", "base/x")
