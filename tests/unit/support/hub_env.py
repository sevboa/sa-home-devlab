from __future__ import annotations

import asyncio
import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.hub.app import build_hub_app
from sa_home_devlab.hub.store import HubStore
from tests.unit.support.fakes import FakeNodes

CLIENT = "laptop"
PROJECT = "demo"


def run_git(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_GLOBAL": "/dev/null"}
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


async def arun_git(cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return await asyncio.to_thread(run_git, cwd, *argv)


def git_auth(token: str) -> tuple[str, ...]:
    return ("-c", f"http.extraHeader=Authorization: Bearer {token}")


class McpClient:
    def __init__(self, client: TestClient, token: str) -> None:
        self._client = client
        self._token = token

    async def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        body = {
            "jsonrpc": protocol.MCP_JSONRPC,
            "id": 1,
            "method": protocol.MCP_METHOD_TOOLS_CALL,
            "params": {"name": tool, "arguments": arguments},
        }
        headers = {"Authorization": f"Bearer {self._token}"}
        response = await self._client.post(protocol.HTTP_MCP_PATH, json=body, headers=headers)
        result = (await response.json())["result"]
        text = result["content"][0]["text"]
        assert not result["isError"], text
        return json.loads(text)


class HubEnv:
    def __init__(self, client: TestClient, store: HubStore, tmp_path: Path) -> None:
        self.client = client
        self.store = store
        self.tmp_path = tmp_path
        self.client_token = ""
        self.executor_token = ""
        self.git_url = ""
        self.hubs: list[ExecutorHub] = []
        self.mcp = McpClient(client, self.client_token)

    @property
    def hub_url(self) -> str:
        return str(self.client.make_url("")).rstrip("/")

    async def start(self) -> None:
        self.client_token = await self.store.issue_token(CLIENT, protocol.ROLE_CLIENT)
        self.executor_token = await self.store.issue_token("pc", protocol.ROLE_EXECUTOR)
        self.mcp = McpClient(self.client, self.client_token)
        added = await self.mcp.call(protocol.TOOL_PROJECT_ADD, name=PROJECT)
        self.git_url = str(self.client.make_url(added["git_path"]))

    async def push(self, branch: str, files: dict[str, bytes]) -> str:
        work = self.tmp_path / f"snap-{branch.replace('/', '-')}"
        work.mkdir()
        run_git(work, "init", "-q", "-b", "main")
        for name, data in files.items():
            (work / name).parent.mkdir(parents=True, exist_ok=True)
            (work / name).write_bytes(data)
        run_git(work, "add", "-A")
        run_git(work, "commit", "-q", "-m", "snap")
        pushed = await arun_git(
            work, *git_auth(self.client_token), "push", self.git_url, f"main:refs/heads/{branch}"
        )
        assert pushed.returncode == 0, pushed.stderr
        return run_git(work, "rev-parse", "HEAD").stdout.strip()

    async def status(self, job_id: str) -> str:
        return (await self.store.queue.lookup.get_job(job_id)).status

    async def inbox_kinds(self) -> list[str]:
        return [message.kind for message in await self.store.queue.inbox.for_client(CLIENT)]

    def worker_hub(self) -> ExecutorHub:
        hub = ExecutorHub(self.hub_url, self.executor_token)
        self.hubs.append(hub)
        return hub


async def hub_refs(env) -> dict[str, str]:
    probe = env.tmp_path / "probe"
    probe.mkdir(exist_ok=True)
    out = await arun_git(probe, *git_auth(env.client_token), "ls-remote", env.git_url)
    assert out.returncode == 0, out.stderr
    return {ref: sha for sha, ref in (line.split("\t") for line in out.stdout.splitlines())}


async def hub_branch(env, branch: str) -> str | None:
    return (await hub_refs(env)).get(f"{protocol.HEADS_REF_PREFIX}{branch}")


async def tracked_files(env, sha: str) -> list[str]:
    probe = env.tmp_path / "probe"
    probe.mkdir(exist_ok=True)
    await arun_git(probe, "init", "-q")
    await arun_git(probe, *git_auth(env.client_token), "fetch", "-q", env.git_url, sha)
    out = await arun_git(probe, "ls-tree", "-r", "--name-only", sha)
    return out.stdout.split()


@pytest.fixture
async def env(tmp_path: Path):
    (tmp_path / "hub").mkdir()
    store = HubStore(tmp_path / "hub")
    await store.open()
    async with TestClient(TestServer(build_hub_app(store, FakeNodes()))) as client:
        hub_env = HubEnv(client, store, tmp_path)
        await hub_env.start()
        yield hub_env
        for hub in hub_env.hubs:
            await hub.close()
    await store.close()
