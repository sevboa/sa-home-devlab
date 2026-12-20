from __future__ import annotations

import argparse
import textwrap
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from sa_home_node.plugins import CtlContext
from sa_home_node.proto.endpoints import UnixEndpoint
from sa_home_node.proto.wire import Address

NODE_ID = "test-node-1"
HUB_NODE = "hub-host"
HUB_PORT = 9876
SWARM_TOKEN = "swarm-secret-token"
ENDPOINT_PATH = Path("/tmp/test-ctl.sock")
JOB_ID = "job-xyz"
PROJECT = "proj"
BRANCH = "base/main"
INTERVAL = 5.0
TIMEOUT = 60.0

TOML_CONTENT = textwrap.dedent(f"""\
[node]
id = "{NODE_ID}"

[devlab_hub]
hub_node = "{HUB_NODE}"
port = {HUB_PORT}

[swarm]
token = "{SWARM_TOKEN}"
""")


@pytest.fixture
def config_toml(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(TOML_CONTENT, "utf-8")
    return path


@pytest.fixture
def node_config(config_toml):
    from sa_home_node.config import load_config
    return load_config(config_toml)


@pytest.fixture
def ctx(node_config):
    return CtlContext(
        config=node_config,
        endpoint=UnixEndpoint(path=ENDPOINT_PATH),
        token="ctl-token",
        call=AsyncMock(return_value={}),
    )


def _parse_args(cmd, argv):
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    return parser.parse_args(argv)


@pytest.fixture
def devlab_cmd():
    from sa_home_devlab.ctl import CTL_COMMANDS
    return CTL_COMMANDS[0]


@pytest.fixture
def mock_proto_client():
    client = AsyncMock()
    client.command.return_value = {}
    client.get_state.return_value = {"busy": False}
    client.connect = AsyncMock()
    client.close = AsyncMock()
    return client


@pytest.mark.asyncio
async def test_wait_gets_settings_with_hub_url(ctx, devlab_cmd):
    args = _parse_args(devlab_cmd, ["wait", JOB_ID, "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    with patch("sa_home_devlab.ctl.snapshot.wait_command", return_value=0) as mock_wait:
        await devlab_cmd.run(ctx, args)
    mock_wait.assert_called_once()
    settings = mock_wait.call_args[0][0]
    from sa_home_devlab.connect import hub_url
    assert hub_url(settings) == f"http://{HUB_NODE}:{HUB_PORT}"


@pytest.mark.parametrize(
    ("hub_node", "node_id", "bind_host", "expected_host"),
    [
        ("", "node-a", "", "local-host"),
        ("", "", "", "local-host"),
        ("node-a", "node-a", "", "local-host"),
        ("", "node-a", "10.0.0.5", "10.0.0.5"),
        ("node-a", "node-a", "10.0.0.5", "10.0.0.5"),
        ("other-node", "node-a", "", "other-node"),
        ("other-node", "node-a", "10.0.0.5", "other-node"),
    ],
)
def test_hub_url_treats_empty_or_own_hub_node_as_this_node(
    monkeypatch, hub_node, node_id, bind_host, expected_host
):
    from sa_home_devlab.connect import hub_url

    monkeypatch.setattr("sa_home_devlab.connect.socket.gethostname", lambda: "local-host")
    settings = SimpleNamespace(
        node=SimpleNamespace(id=node_id), devlab_hub=SimpleNamespace(hub_node=hub_node, port=HUB_PORT, bind_host=bind_host),
    )
    assert hub_url(settings) == f"http://{expected_host}:{HUB_PORT}"


@pytest.mark.asyncio
async def test_base_gets_settings_with_hub_url(ctx, devlab_cmd):
    args = _parse_args(devlab_cmd, ["base", BRANCH, "--project", PROJECT])
    with patch("sa_home_devlab.ctl.snapshot.branch_command", return_value=0) as mock_branch:
        await devlab_cmd.run(ctx, args)
    mock_branch.assert_called_once()
    settings = mock_branch.call_args[0][0]
    from sa_home_devlab.connect import hub_url
    assert hub_url(settings) == f"http://{HUB_NODE}:{HUB_PORT}"


@pytest.mark.asyncio
async def test_snapshot_gets_settings_with_hub_url_and_client_name(ctx, devlab_cmd):
    args = _parse_args(devlab_cmd, ["snapshot", "--project", PROJECT])
    with patch("sa_home_devlab.ctl.snapshot.snapshot", return_value=0) as mock_snap:
        await devlab_cmd.run(ctx, args)
    mock_snap.assert_called_once()
    settings = mock_snap.call_args[0][0]
    from sa_home_devlab.connect import hub_url
    from sa_home_devlab.snapshot import client_name
    assert hub_url(settings) == f"http://{HUB_NODE}:{HUB_PORT}"
    assert client_name(settings) == NODE_ID


@pytest.mark.asyncio
async def test_connect_gets_settings_with_swarm_token(ctx, devlab_cmd):
    args = _parse_args(devlab_cmd, ["connect"])
    with patch("sa_home_devlab.ctl.connect_mod.connect", return_value=0) as mock_connect:
        await devlab_cmd.run(ctx, args)
    mock_connect.assert_called_once()
    settings = mock_connect.call_args[0][0]
    assert settings.swarm.token == SWARM_TOKEN


@pytest.mark.asyncio
async def test_drain_sends_park_to_executor(ctx, devlab_cmd, mock_proto_client):
    args = _parse_args(devlab_cmd, ["drain", "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    from sa_home_devlab import protocol
    with patch("sa_home_devlab.ctl.ProtoClient", return_value=mock_proto_client, create=True), patch("builtins.print"):
        await devlab_cmd.run(ctx, args)
    expected_dst = Address(service=protocol.EXECUTOR_SERVICE)
    mock_proto_client.command.assert_any_await(
        protocol.ACTION_PARK, {}, dst=expected_dst
    )


@pytest.mark.asyncio
async def test_drain_checks_state_on_executor(ctx, devlab_cmd, mock_proto_client):
    args = _parse_args(devlab_cmd, ["drain", "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    from sa_home_devlab import protocol
    with patch("sa_home_devlab.ctl.ProtoClient", return_value=mock_proto_client, create=True), patch("builtins.print"):
        await devlab_cmd.run(ctx, args)
    mock_proto_client.get_state.assert_awaited_once_with(
        dst=Address(service=protocol.EXECUTOR_SERVICE)
    )


@pytest.mark.asyncio
async def test_drain_restarts_node_service(ctx, devlab_cmd, mock_proto_client):
    from sa_home_devlab import protocol

    args = _parse_args(devlab_cmd, ["drain", "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    with patch("sa_home_devlab.ctl.ProtoClient", return_value=mock_proto_client, create=True), patch("builtins.print"):
        await devlab_cmd.run(ctx, args)
    mock_proto_client.command.assert_any_await(
        "restart", {"name": protocol.EXECUTOR_SERVICE}, dst=Address(service="node")
    )


@pytest.mark.asyncio
async def test_drain_prints_restarted_on_success(ctx, devlab_cmd, mock_proto_client, capsys):
    args = _parse_args(devlab_cmd, ["drain", "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    with patch("sa_home_devlab.ctl.ProtoClient", return_value=mock_proto_client, create=True):
        result = await devlab_cmd.run(ctx, args)
    captured = capsys.readouterr()
    assert result == 0
    assert "Перезапущено" in captured.out
