from __future__ import annotations

import argparse
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sa_home_node.plugins import CtlCommand, CtlContext
from sa_home_node.proto.endpoints import UnixEndpoint

JOB_ID = "job-abc"
PROJECT = "myproj"
REF = "abc123"
BRANCH_NAME = "main"
BRANCHES = ["agent/one", "base/two"]
CLIENT = "node1"
MODEL = "gpt-4"
SINCE = "2025-01-01"
KINDS = "question,done"
INTERVAL = 5.0
TIMEOUT = 60.0


@pytest.fixture
def ctl_commands():
    from sa_home_devlab.ctl import CTL_COMMANDS

    return CTL_COMMANDS


@pytest.fixture
def command_map(ctl_commands):
    return {cmd.name: cmd for cmd in ctl_commands}


@pytest.fixture
def ctx():
    call = AsyncMock(return_value={})
    return CtlContext(
        config=MagicMock(),
        endpoint=UnixEndpoint(path=Path("/tmp/test.sock")),
        token="test-token",
        call=call,
    )


def test_ctl_commands_is_tuple_of_ctl_command(ctl_commands):
    assert isinstance(ctl_commands, tuple)
    for cmd in ctl_commands:
        assert isinstance(cmd, CtlCommand)


def test_ctl_commands_has_single_devlab_command(ctl_commands):
    assert len(ctl_commands) == 1
    assert ctl_commands[0].name == "devlab"


def test_each_command_has_run_callable(command_map):
    cmd = command_map["devlab"]
    assert callable(cmd.run)


def test_each_command_has_help_string(command_map):
    cmd = command_map["devlab"]
    assert isinstance(cmd.help, str) and cmd.help


def test_add_arguments_accepts_all_subcommands():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    for subcmd in (
        "connect",
        "snapshot",
        "wait",
        "watch",
        "reviews",
        "drain",
        "quota-unlock",
        "base",
        "fetch",
        "drop",
    ):
        args = parser.parse_args([subcmd])
        assert args.devlab_command == subcmd


def test_add_arguments_wait_parses_id_and_flags():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["wait", JOB_ID, "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    assert args.devlab_command == "wait"
    assert args.devlab_names == [JOB_ID]
    assert args.interval == INTERVAL
    assert args.timeout == TIMEOUT


def test_add_arguments_base_parses_name_and_flags():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["base", BRANCH_NAME, "--project", PROJECT, "--ref", REF])
    assert args.devlab_command == "base"
    assert args.devlab_names == [BRANCH_NAME]
    assert args.project == PROJECT
    assert args.ref == REF


def test_add_arguments_fetch_parses_id():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["fetch", JOB_ID, "--project", PROJECT])
    assert args.devlab_command == "fetch"
    assert args.devlab_names == [JOB_ID]
    assert args.project == PROJECT


def test_add_arguments_drop_parses_branches():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["drop"] + BRANCHES + ["--project", PROJECT])
    assert args.devlab_command == "drop"
    assert args.devlab_names == BRANCHES
    assert args.project == PROJECT


def test_add_arguments_snapshot_parses_flags():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["snapshot", "--project", PROJECT, "--client", CLIENT])
    assert args.devlab_command == "snapshot"
    assert args.project == PROJECT
    assert args.client == CLIENT


def test_add_arguments_watch_parses_flags():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["watch", "--interval", "3", "--timeout", "120", "--kinds", KINDS])
    assert args.devlab_command == "watch"
    assert args.interval == 3.0
    assert args.timeout == 120.0
    assert args.kinds == KINDS


def test_add_arguments_reviews_parses_flags():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["reviews", "--model", MODEL, "--since", SINCE])
    assert args.devlab_command == "reviews"
    assert args.model == MODEL
    assert args.since == SINCE


def test_add_arguments_drain_parses_flags():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["drain", "--interval", "10", "--timeout", "300"])
    assert args.devlab_command == "drain"
    assert args.interval == 10.0
    assert args.timeout == 300.0


def test_add_arguments_connect_no_extra_args():
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["connect"])
    assert args.devlab_command == "connect"


@pytest.mark.asyncio
async def test_run_wait_calls_wait_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["wait", JOB_ID, "--interval", str(INTERVAL), "--timeout", str(TIMEOUT)])
    with patch("sa_home_devlab.ctl.snapshot.wait_command", return_value=0) as mock_wait:
        await cmd.run(ctx, args)
    mock_wait.assert_called_once()
    call_kwargs = mock_wait.call_args
    assert call_kwargs[0][1] == [JOB_ID]
    assert call_kwargs[1]["interval"] == INTERVAL
    assert call_kwargs[1]["timeout"] == TIMEOUT


@pytest.mark.asyncio
async def test_run_snapshot_calls_snapshot(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["snapshot", "--project", PROJECT, "--client", CLIENT])
    with patch("sa_home_devlab.ctl.snapshot.snapshot", return_value=0) as mock_snap:
        await cmd.run(ctx, args)
    mock_snap.assert_called_once()
    call_kwargs = mock_snap.call_args
    assert call_kwargs[1]["project"] == PROJECT
    assert call_kwargs[1]["client"] == CLIENT


@pytest.mark.asyncio
async def test_run_watch_calls_watch_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["watch", "--interval", "3", "--timeout", "120", "--kinds", KINDS])
    with patch("sa_home_devlab.ctl.snapshot.watch_command", return_value=0) as mock_watch:
        await cmd.run(ctx, args)
    mock_watch.assert_called_once()
    call_kwargs = mock_watch.call_args
    assert call_kwargs[1]["interval"] == 3.0
    assert call_kwargs[1]["timeout"] == 120.0
    assert call_kwargs[1]["kinds"] == ["question", "done"]


@pytest.mark.asyncio
async def test_run_reviews_calls_reviews_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["reviews", "--model", MODEL, "--since", SINCE])
    with patch("sa_home_devlab.ctl.snapshot.reviews_command", return_value=0) as mock_reviews:
        await cmd.run(ctx, args)
    mock_reviews.assert_called_once()
    call_kwargs = mock_reviews.call_args
    assert call_kwargs[1]["model"] == MODEL
    assert call_kwargs[1]["since"] == SINCE


@pytest.mark.asyncio
async def test_run_base_calls_branch_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["base", BRANCH_NAME, "--project", PROJECT, "--ref", REF])
    with patch("sa_home_devlab.ctl.snapshot.branch_command", return_value=0) as mock_branch:
        await cmd.run(ctx, args)
    mock_branch.assert_called_once()
    call_args = mock_branch.call_args
    assert call_args[0][1] == "base"
    assert call_args[0][2] == [BRANCH_NAME]
    assert call_args[1]["project"] == PROJECT
    assert call_args[1]["ref"] == REF


@pytest.mark.asyncio
async def test_run_fetch_calls_branch_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["fetch", JOB_ID, "--project", PROJECT])
    with patch("sa_home_devlab.ctl.snapshot.branch_command", return_value=0) as mock_branch:
        await cmd.run(ctx, args)
    mock_branch.assert_called_once()
    call_args = mock_branch.call_args
    assert call_args[0][1] == "fetch"
    assert call_args[0][2] == [JOB_ID]
    assert call_args[1]["project"] == PROJECT


@pytest.mark.asyncio
async def test_run_drop_calls_branch_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["drop"] + BRANCHES + ["--project", PROJECT])
    with patch("sa_home_devlab.ctl.snapshot.branch_command", return_value=0) as mock_branch:
        await cmd.run(ctx, args)
    mock_branch.assert_called_once()
    call_args = mock_branch.call_args
    assert call_args[0][1] == "drop"
    assert call_args[0][2] == BRANCHES
    assert call_args[1]["project"] == PROJECT


@pytest.mark.asyncio
async def test_run_drain_calls_drain_command(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["drain", "--interval", "10", "--timeout", "300"])
    with patch("sa_home_devlab.ctl.drain_command", return_value=0) as mock_drain:
        await cmd.run(ctx, args)
    mock_drain.assert_called_once()
    call_kwargs = mock_drain.call_args[1]
    assert call_kwargs["interval"] == 10.0
    assert call_kwargs["timeout"] == 300.0
    assert callable(call_kwargs["park"])
    assert callable(call_kwargs["state"])
    assert callable(call_kwargs["restart"])


@pytest.mark.asyncio
async def test_run_connect_calls_connect(ctx):
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["connect"])
    with patch("sa_home_devlab.ctl.connect_mod.connect", return_value=0) as mock_connect:
        await cmd.run(ctx, args)
    mock_connect.assert_called_once()


@pytest.mark.asyncio
async def test_run_quota_unlock_sends_hub_command(ctx, capsys):
    from sa_home_devlab import protocol
    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["quota-unlock", "cli-one"])

    client = MagicMock()
    client.connect = AsyncMock()
    client.close = AsyncMock()
    client.command = AsyncMock(
        return_value={protocol.FIELD_MODEL: "cli-one", protocol.FIELD_DAY: "2026-06-15"}
    )

    with patch("sa_home_devlab.ctl.ProtoClient", return_value=client):
        code = await cmd.run(ctx, args)

    assert code == 0
    client.command.assert_awaited_once()
    call_args = client.command.call_args
    assert call_args[0][0] == protocol.ACTION_QUOTA_UNLOCK
    assert call_args[0][1] == {protocol.FIELD_MODEL: "cli-one"}
    assert call_args[1]["dst"].service == protocol.SERVICE_NAME
    assert "cli-one" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_run_quota_unlock_rejects_missing_name_and_proto_error(ctx, capsys):
    from sa_home_node.proto.wire import ERR_UNKNOWN_ACTION, ProtoError

    from sa_home_devlab.ctl import CTL_COMMANDS

    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)

    assert await cmd.run(ctx, parser.parse_args(["quota-unlock"])) == 1
    assert capsys.readouterr().err

    client = MagicMock()
    client.connect = AsyncMock()
    client.close = AsyncMock()
    client.command = AsyncMock(side_effect=ProtoError(ERR_UNKNOWN_ACTION, "неизвестная модель"))

    with patch("sa_home_devlab.ctl.ProtoClient", return_value=client):
        code = await cmd.run(ctx, parser.parse_args(["quota-unlock", "missing-model"]))

    assert code == 1
    assert "неизвестная модель" in capsys.readouterr().err
