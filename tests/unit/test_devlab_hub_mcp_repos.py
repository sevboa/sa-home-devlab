from __future__ import annotations

import pytest
from aiohttp.test_utils import TestClient, TestServer
from sa_home_node.process import run

from sa_home_devlab import protocol
from sa_home_devlab.hub import http, mcp_http
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import BASE, PROJECT, FakeNodes, call, push_ref, register, submit

store = hub_mcp_env.store
client = hub_mcp_env.client
alice = hub_mcp_env.alice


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
