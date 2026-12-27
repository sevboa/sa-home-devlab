from __future__ import annotations

from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import (
    BASE,
    MODEL,
    PARTS,
    PROJECT,
    all_jobs_app,
    call,
    headers_for,
    register,
)

store = hub_mcp_env.store
client = hub_mcp_env.client
alice = hub_mcp_env.alice
bob = hub_mcp_env.bob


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
