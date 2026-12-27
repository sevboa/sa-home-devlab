from __future__ import annotations

import asyncio
import json
import socket
from types import SimpleNamespace
from typing import Any

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.address import resolve_bind_address
from sa_home_devlab.config import DevlabHubConfig, DevlabModelsConfig
from sa_home_devlab.hub.mcp_core import Context
from sa_home_devlab.hub.mcp_epics import epic_submit
from sa_home_devlab.hub.store import HubStore

PROJECT = "demo"
BASE = "base/start"
CLIENT = "claude"
EXECUTOR = "executor"
MODEL = "model"
LOOPBACK = "127.0.0.1"


class RecordingEmitter:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []

    async def __call__(self, event_type: str, data: dict[str, Any]) -> None:
        self.events.append((event_type, data))


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((LOOPBACK, 0))
        return probe.getsockname()[1]


async def port_open(port: int) -> bool:
    try:
        _reader, writer = await asyncio.open_connection(LOOPBACK, port)
    except OSError:
        return False
    writer.close()
    await writer.wait_closed()
    return True


def repo_of(store):
    return str(store.git_root / f"{PROJECT}{protocol.GIT_REPO_SUFFIX}")


async def git(store, *argv, input_text=None):
    proc = await asyncio.create_subprocess_exec(
        "git",
        "--git-dir",
        repo_of(store),
        *argv,
        stdin=asyncio.subprocess.PIPE if input_text is not None else None,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await proc.communicate(input_text.encode() if input_text is not None else None)
    assert proc.returncode == 0, stderr.decode()
    return stdout.decode().strip()


async def commit(store, parent, name, content):
    blob = await git(store, "hash-object", "-w", "--stdin", input_text=content)
    lines = []
    if parent:
        base_tree = await git(store, "rev-parse", f"{parent}^{{tree}}")
        listing = await git(store, "ls-tree", base_tree)
        lines = [line for line in listing.splitlines() if not line.endswith("\t" + name)]
    lines.append(f"100644 blob {blob}\t{name}")
    tree = await git(store, "mktree", input_text="\n".join(lines) + "\n")
    args = ["-c", "user.name=t", "-c", "user.email=t@t", "commit-tree", tree, "-m", name]
    if parent:
        args += ["-p", parent]
    return await git(store, *args)


@pytest.fixture
async def store(tmp_path):
    emitter = RecordingEmitter()
    hub_store = HubStore(tmp_path, emitter=emitter)
    await hub_store.open()
    await hub_store.add_project(PROJECT)
    await git(
        hub_store,
        "update-ref",
        protocol.HEADS_REF_PREFIX + BASE,
        await commit(hub_store, None, "a.txt", "base"),
    )
    yield hub_store, emitter
    await hub_store.close()


def plan(count=2):
    return [
        {
            "title": f"шаг {i}",
            "goal": f"# шаг {i}",
            "bounds": "b",
            "model": MODEL,
            "paths": [f"src/m{i}.py", f"tests/unit/test_m{i}.py"],
            "depends_on": [i - 1] if i else [],
        }
        for i in range(count)
    ]


async def finish_tester(store, job_id, tests):
    items = "".join(f"\n- {test}" for test in tests)
    summary = "готово\n\n" + protocol.RED_TESTS_MARKER + items
    job = await store.queue.lookup.get_job(job_id)
    parent = await git(store, "rev-parse", protocol.HEADS_REF_PREFIX + job.base_branch)
    sha = await commit(store, parent, f"{job_id}.txt", "x")
    await git(store, "update-ref", protocol.HEADS_REF_PREFIX + protocol.AGENT_BRANCH_PREFIX + job_id, sha)
    await store.queue.post_from_executor(
        job_id, protocol.MSG_DONE, {protocol.PAYLOAD_SUMMARY: summary}, executor=EXECUTOR
    )


def stopped_events(emitter):
    return [
        data
        for event_type, data in emitter.events
        if event_type == protocol.EVENT_DEVLAB_JOB and data["kind"] == protocol.MSG_STOPPED
    ]


@pytest.mark.parametrize(
    ("bind_host", "address_command", "expected"),
    [
        ("10.0.0.7", ["false"], "10.0.0.7"),
        ("", ["printf", "\\n10.1.2.3 fd00::1\\n10.9.9.9\\n"], "10.1.2.3"),
    ],
)
async def test_resolve_bind_address(bind_host, address_command, expected):
    assert await resolve_bind_address(bind_host, address_command) == expected


@pytest.mark.parametrize(
    "address_command",
    [[], ["false"], ["printf", ""], ["devlab-test-missing-program"]],
)
async def test_resolve_bind_address_without_address_raises(address_command):
    with pytest.raises(RuntimeError):
        await resolve_bind_address("", address_command)


@pytest.mark.parametrize("config_class", [DevlabHubConfig, DevlabModelsConfig])
def test_sections_accept_address_command(config_class):
    config = config_class.model_validate({"address_command": ["printf", "10.0.0.1"]})
    assert config.address_command == ["printf", "10.0.0.1"]
    assert config_class.model_validate({}).address_command == []


async def test_models_service_starts_and_stops(tmp_path, monkeypatch):
    from sa_home_devlab.models import app as models_app

    async def shutdown_at_once() -> None:
        return None

    monkeypatch.setattr(models_app, "_wait_for_shutdown", shutdown_at_once)
    config = DevlabModelsConfig.model_validate(
        {
            "hub_url": f"http://{LOOPBACK}:{free_port()}",
            "hub_token": "token",
            "port": free_port(),
            "address_command": ["printf", LOOPBACK],
            "data_dir": str(tmp_path / "models"),
            "remote-model": {"base_url": f"http://{LOOPBACK}:{free_port()}", "model": "m"},
        }
    )
    await asyncio.wait_for(
        models_app.run_models(SimpleNamespace(sections={"devlab_models": config})), 10
    )


async def test_hub_service_starts_and_stops(tmp_path):
    from sa_home_devlab.hub.app import run_hub

    port = free_port()
    config = DevlabHubConfig.model_validate(
        {
            "port": port,
            "bind_host": LOOPBACK,
            "data_dir": str(tmp_path / "hub"),
            "socket": str(tmp_path / "hub.sock"),
        }
    )
    context = SimpleNamespace(
        sections={"devlab_hub": config}, node_socket="", swarm_token="token", node_id="node"
    )
    service = asyncio.create_task(run_hub(context))
    try:
        for _attempt in range(100):
            if await port_open(port):
                break
            assert not service.done(), service.exception()
            await asyncio.sleep(0.05)
        assert await port_open(port)
    finally:
        service.cancel()
        with pytest.raises(asyncio.CancelledError):
            await service


async def test_stop_queued_emits_stopped_once(store):
    hub_store, emitter = store
    job = await hub_store.queue.submit(CLIENT, PROJECT, MODEL, "task")
    assert job.status == protocol.STATUS_QUEUED
    emitter.events.clear()
    await hub_store.queue.post_from_client(CLIENT, job.id, protocol.MSG_STOP, {})
    assert [event["job_id"] for event in stopped_events(emitter)] == [job.id]


async def test_stop_running_emits_stopped_once(store):
    hub_store, emitter = store
    job = await hub_store.queue.submit(CLIENT, PROJECT, MODEL, "task")
    await hub_store.queue.dispatch.claim(EXECUTOR, [MODEL])
    emitter.events.clear()
    await hub_store.queue.post_from_client(CLIENT, job.id, protocol.MSG_STOP, {})
    await hub_store.queue.post_from_executor(job.id, protocol.MSG_STOPPED, {}, executor=EXECUTOR)
    assert len(stopped_events(emitter)) == 1


async def test_replacing_epic_carries_red_filtered_by_tester_files(store):
    hub_store, _emitter = store
    context = Context(hub_store, CLIENT)
    old_tasks = plan(2)
    old_tasks[0]["profile"] = protocol.PROFILE_TESTER
    old_epic_id = (await epic_submit(context, PROJECT, BASE, old_tasks))["epic"]["id"]
    old_tester = await hub_store.queue.dispatch.claim(EXECUTOR, [MODEL])
    await finish_tester(
        hub_store, old_tester.id, ["tests/a.py::t1", "tests/a.py::t2", "tests/b.py::t3"]
    )

    new_tasks = plan(2)
    new_tasks[0]["profile"] = protocol.PROFILE_TESTER
    new_tasks[0]["paths"] = ["tests/a.py"]
    new_result = await epic_submit(context, PROJECT, BASE, new_tasks, replaces=old_epic_id)
    new_tester = await hub_store.queue.dispatch.claim(EXECUTOR, [MODEL])
    await finish_tester(hub_store, new_tester.id, ["tests/a.py::t1"])
    developer = await hub_store.queue.dispatch.claim(EXECUTOR, [MODEL])

    epic = await hub_store.epics._load(new_result["epic"]["id"])
    assert json.loads(epic.carried_red) == ["tests/a.py::t1", "tests/a.py::t2", "tests/b.py::t3"]
    developer_job = await hub_store.queue.lookup.get_job(developer.id)
    assert developer_job.params[protocol.PARAM_EPIC_RED_TESTS] == ["tests/a.py::t1", "tests/b.py::t3"]
