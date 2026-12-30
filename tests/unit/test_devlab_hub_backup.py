from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import sqlite3
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from sa_home_node.config import NodeConfig, NodeSection
from sa_home_node.content import ContentStore
from sa_home_node.plugins import CtlContext, ServiceContext
from sa_home_node.proto.client import ProtoClient
from sa_home_node.proto.endpoints import parse_endpoint
from sa_home_node.proto.wire import Address, make_event
from sa_home_telegram.book import SubscriptionBook
from sa_home_telegram.subs import Subscription

from sa_home_devlab import protocol
from sa_home_devlab.bot.spec import BOT
from sa_home_devlab.config import DevlabHubConfig
from sa_home_devlab.ctl import CTL_COMMANDS
from sa_home_devlab.hub import repos
from sa_home_devlab.hub.app import FSCK_STAMP_NAME, _notify_corrupt_db, fsck_loop, run_hub
from sa_home_devlab.hub.backup import take_backup
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.sqlite_backup import (
    DEFAULT_BACKUP_KEEP,
    HUB_DB_NAME,
    backup_dir_for,
    corrupt_marker_path,
    create_sqlite_backup,
    hub_lock_path,
    latest_valid_backup,
    restore_sqlite_backup,
    verify_sqlite_file,
)


def _make_hub_config(data_dir: Path, sock_path: Path, backup_dir: Path, port: int) -> DevlabHubConfig:
    return DevlabHubConfig(
        socket=str(sock_path),
        data_dir=data_dir,
        backup_dir=backup_dir,
        backup_interval_s=0,
        backup_keep=3,
        port=port,
        bind_host="127.0.0.1",
    )


def _make_ctx(
    tmp_path: Path,
    cfg: DevlabHubConfig,
    *,
    broadcast=None,
    node_socket: str = "",
) -> ServiceContext:
    return ServiceContext(
        node_id="test-node",
        data_dir=tmp_path,
        config=cfg,
        content=Mock(spec=ContentStore),
        sections={"devlab_hub": cfg},
        broadcast=broadcast,
        node_socket=node_socket,
    )


def test_default_backup_keep_is_48():
    assert DEFAULT_BACKUP_KEEP == 48
    assert DevlabHubConfig().backup_keep == 48


async def test_hub_store_sets_full_synchronous_and_rejects_corrupt_db(tmp_path: Path):
    store = HubStore(tmp_path)
    await store.open()
    async with store._db.conn.execute("PRAGMA synchronous") as cur:
        row = await cur.fetchone()
    assert row is not None and int(row[0]) == 2
    await store.close()

    corrupt_dir = tmp_path / "corrupt"
    corrupt_dir.mkdir()
    (corrupt_dir / HUB_DB_NAME).write_bytes(b"not a sqlite database" * 64)
    broken = HubStore(corrupt_dir)
    with pytest.raises(RuntimeError, match="quick_check"):
        await broken.open()


async def test_backup_rotation_and_latest_valid_skip_corrupt(tmp_path: Path):
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    store = HubStore(data_dir)
    await store.open()
    await store.update_state("marker", lambda _old: "v1")
    await store.close()

    created: list[Path] = []
    for _ in range(4):
        created.append(await take_backup(store.db_path, backup_dir, keep=3))
        await asyncio.sleep(0.002)

    kept = sorted(backup_dir.glob("hub-*.sqlite"))
    assert len(kept) == 3
    assert kept == created[-3:]
    assert list(backup_dir.glob("*.tmp")) == []
    assert latest_valid_backup(backup_dir) == created[-1]

    newest = backup_dir / "hub-99999999T999999999999Z.sqlite"
    newest.write_bytes(b"corrupt snapshot")
    assert latest_valid_backup(backup_dir) == created[-1]


async def test_restore_quarantines_db_and_removes_stale_wal(tmp_path: Path):
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    store = HubStore(data_dir)
    await store.open()
    await store.update_state("k", lambda _old: "good")
    await store.close()
    snap = create_sqlite_backup(store.db_path, backup_dir, keep=3)

    store.db_path.write_bytes(b"broken")
    wal = data_dir / f"{HUB_DB_NAME}-wal"
    shm = data_dir / f"{HUB_DB_NAME}-shm"
    wal.write_bytes(b"stale wal")
    shm.write_bytes(b"stale shm")
    marker = corrupt_marker_path(data_dir)
    marker.write_text("notified", encoding="utf-8")

    chosen, quarantined = restore_sqlite_backup(store.db_path, backup_dir)
    assert chosen == snap
    assert quarantined is not None and quarantined.read_bytes() == b"broken"
    assert not wal.exists()
    assert not shm.exists()
    assert not marker.exists()
    assert verify_sqlite_file(store.db_path)

    reopened = HubStore(data_dir)
    await reopened.open()
    assert await reopened.get_state("k") == "good"
    await reopened.close()


async def test_run_hub_corrupt_alerts_once_and_recovery_clears_marker(tmp_path: Path):
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    store = HubStore(data_dir)
    await store.open()
    await store.update_state("state_key", lambda _old: "saved")
    await store.close()
    await take_backup(store.db_path, backup_dir, keep=3)

    store.db_path.write_bytes(b"corrupted hub database bytes" * 32)
    alerts: list[tuple[str, dict]] = []

    async def broadcast(event_type: str, data: dict) -> int:
        alerts.append((event_type, data))
        return 1

    cfg = _make_hub_config(data_dir, tmp_path / "hub.sock", backup_dir, port=18725)
    ctx = _make_ctx(tmp_path, cfg, broadcast=broadcast)

    with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
        await run_hub(ctx)
    assert len(alerts) == 1
    assert alerts[0][0] == protocol.EVENT_HUB_DB_CORRUPT
    assert "restore-backup" in alerts[0][1]["recovery"]
    assert corrupt_marker_path(data_dir).exists()

    with pytest.raises((RuntimeError, sqlite3.DatabaseError)):
        await run_hub(ctx)
    assert len(alerts) == 1

    restore_sqlite_backup(data_dir / HUB_DB_NAME, backup_dir)
    assert not corrupt_marker_path(data_dir).exists()

    corrupt_marker_path(data_dir).write_text("stale", encoding="utf-8")
    task = asyncio.create_task(run_hub(ctx))
    await asyncio.sleep(0.3)
    assert not task.done(), task.exception()
    assert not corrupt_marker_path(data_dir).exists()
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def test_corrupt_alert_via_proto_server_and_no_marker_when_undelivered(tmp_path: Path):
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    data_dir.mkdir(parents=True)
    db_path = data_dir / HUB_DB_NAME
    db_path.write_bytes(b"bad")
    cfg = _make_hub_config(data_dir, tmp_path / "hub.sock", backup_dir, port=18726)

    undelivered_ctx = _make_ctx(tmp_path, cfg, broadcast=None, node_socket="")
    sent = await _notify_corrupt_db(
        undelivered_ctx,
        cfg,
        db_path,
        backup_dir,
        RuntimeError("boom"),
        connect_timeout_s=0.1,
    )
    assert sent is False
    assert not corrupt_marker_path(data_dir).exists()

    received: list = []
    client_done = asyncio.Event()

    async def on_event(env) -> None:
        received.append(env)
        client_done.set()

    async def connect_later() -> None:
        for _ in range(40):
            if await asyncio.to_thread(Path(cfg.socket).exists):
                client = ProtoClient(cfg.socket, on_event=on_event)
                try:
                    await client.connect()
                    await asyncio.wait_for(client_done.wait(), timeout=2.0)
                finally:
                    await client.close()
                return
            await asyncio.sleep(0.05)

    proto_ctx = _make_ctx(tmp_path, cfg, broadcast=None, node_socket=str(tmp_path / "node.sock"))
    connector = asyncio.create_task(connect_later())
    delivered = await _notify_corrupt_db(
        proto_ctx,
        cfg,
        db_path,
        backup_dir,
        RuntimeError("quick_check failed"),
        connect_timeout_s=2.0,
    )
    await connector
    assert delivered is True
    assert corrupt_marker_path(data_dir).exists()
    assert len(received) == 1
    assert received[0].payload["event"] == protocol.EVENT_HUB_DB_CORRUPT


async def test_ctl_restore_backup_denies_running_hub_regardless_of_cwd(
    tmp_path: Path, monkeypatch, capsys
):
    data_dir = tmp_path / "data"
    backup_dir = backup_dir_for(data_dir)
    other_dir = tmp_path / "elsewhere"
    other_dir.mkdir()
    store = HubStore(data_dir)
    await store.open()
    await store.close()
    create_sqlite_backup(store.db_path, backup_dir, keep=3)

    cfg = _make_hub_config(data_dir, tmp_path / "hub.sock", backup_dir, port=18727)
    hub_ctx = _make_ctx(tmp_path, cfg)
    hub_task = asyncio.create_task(run_hub(hub_ctx))
    for _ in range(40):
        if await asyncio.to_thread(hub_lock_path(data_dir).exists):
            break
        await asyncio.sleep(0.05)
    await asyncio.sleep(0.2)
    assert not hub_task.done(), hub_task.exception()

    node_cfg = NodeConfig(
        path=tmp_path / "config.toml",
        node=NodeSection(id="test-node", plugins=["devlab"]),
        sections={"devlab_hub": {"data_dir": str(data_dir), "socket": "relative/missing.sock"}},
    )
    ctl_ctx = CtlContext(
        config=node_cfg,
        endpoint=parse_endpoint(str(tmp_path / "node.sock")),
        token="",
        call=AsyncMock(),
    )
    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["restore-backup"])

    try:
        monkeypatch.chdir(other_dir)
        assert await cmd.run(ctl_ctx, args) == 1
        assert "остановите" in capsys.readouterr().err
    finally:
        hub_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await hub_task

    store.db_path.write_bytes(b"corrupt")
    monkeypatch.chdir(other_dir)
    assert await cmd.run(ctl_ctx, args) == 0
    assert verify_sqlite_file(store.db_path)


async def test_run_hub_does_not_run_fsck_during_startup(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    backup_dir = tmp_path / "backups"
    called = False

    async def fail_if_called(_git_root):
        nonlocal called
        called = True
        raise AssertionError("fsck должен идти в фоне после старта")

    monkeypatch.setattr(repos, "fsck_all", fail_if_called)
    cfg = _make_hub_config(data_dir, tmp_path / "hub.sock", backup_dir, port=18728)
    ctx = _make_ctx(tmp_path, cfg)
    task = asyncio.create_task(run_hub(ctx))
    await asyncio.sleep(0.4)
    assert not task.done(), task.exception()
    assert called is False
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task


async def wait_for_file(path: Path) -> None:
    async with asyncio.timeout(20):
        while not await asyncio.to_thread(path.is_file):
            await asyncio.sleep(0.02)


async def test_fsck_loop_alerts_once_on_single_path_and_writes_stamp(tmp_path: Path, caplog):
    data_dir = tmp_path / "data"
    store = HubStore(data_dir)
    await store.open()
    repo = await repos.init_bare(store.git_root, "demo")
    await store.close()
    head = (
        await asyncio.to_thread(
            subprocess.run,
            ["git", "-C", str(repo), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    ).stdout.strip()
    commit_obj = repo / "objects" / head[:2] / head[2:]
    assert commit_obj.is_file()
    commit_obj.chmod(0o644)
    commit_obj.write_bytes(b"corrupted object bytes")

    broadcast_calls: list[tuple[str, dict]] = []

    async def broadcast(event_type: str, data: dict) -> int:
        broadcast_calls.append((event_type, data))
        return 1

    server = SimpleNamespace(broadcast_event=AsyncMock(return_value=1))
    ctx = SimpleNamespace(broadcast=broadcast)
    with caplog.at_level(logging.ERROR):
        task = asyncio.create_task(
            fsck_loop(ctx, server, data_dir, store.git_root, initial_delay_s=0.0, interval_s=3600.0)
        )
        await wait_for_file(data_dir / FSCK_STAMP_NAME)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    assert len(broadcast_calls) == 1
    assert broadcast_calls[0][0] == protocol.EVENT_HUB_GIT_CORRUPT
    assert "demo.git" in broadcast_calls[0][1]["repos"]
    server.broadcast_event.assert_not_awaited()
    assert (data_dir / FSCK_STAMP_NAME).is_file()
    assert "git fsck" in caplog.text

    (data_dir / FSCK_STAMP_NAME).unlink()
    ctx_no_broadcast = SimpleNamespace(broadcast=None)
    server_only = SimpleNamespace(broadcast_event=AsyncMock(return_value=1))
    task2 = asyncio.create_task(
        fsck_loop(
            ctx_no_broadcast,
            server_only,
            data_dir,
            store.git_root,
            initial_delay_s=0.0,
            interval_s=3600.0,
        )
    )
    await wait_for_file(data_dir / FSCK_STAMP_NAME)
    task2.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task2
    server_only.broadcast_event.assert_awaited_once()


async def test_fsck_loop_skips_when_stamp_is_fresh(tmp_path: Path, monkeypatch):
    data_dir = tmp_path / "data"
    git_root = data_dir / "git"
    data_dir.mkdir(parents=True)
    (data_dir / FSCK_STAMP_NAME).write_text("1000.000\n", encoding="utf-8")
    called = False

    async def fail_if_called(_git_root):
        nonlocal called
        called = True
        return {}

    monkeypatch.setattr(repos, "fsck_all", fail_if_called)
    server = SimpleNamespace(broadcast_event=AsyncMock(return_value=1))
    ctx = SimpleNamespace(broadcast=None)
    task = asyncio.create_task(
        fsck_loop(
            ctx,
            server,
            data_dir,
            git_root,
            initial_delay_s=0.0,
            interval_s=3600.0,
            now_fn=lambda: 1500.0,
        )
    )
    await asyncio.sleep(0.1)
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert called is False


async def test_bot_event_routes_send_alerts_to_subscribers_only():
    subscribed = Subscription(
        name="subscribed",
        chat_id=101,
        event_types=frozenset({protocol.EVENT_HUB_DB_CORRUPT, protocol.EVENT_HUB_GIT_CORRUPT}),
    )
    other = Subscription(name="other", chat_id=202)
    send_direct = AsyncMock()
    ctx = SimpleNamespace(
        book=SubscriptionBook([subscribed, other]),
        notifier=SimpleNamespace(send_direct=send_direct),
    )

    db_route = next(r for r in BOT.event_routes if protocol.EVENT_HUB_DB_CORRUPT in r.names)
    db_env = make_event(
        protocol.EVENT_HUB_DB_CORRUPT,
        {
            "db": "/data/hub.sqlite",
            "backup_dir": "/data/backups",
            "error": "malformed",
            "recovery": "nodectl devlab restore-backup",
        },
        src=Address(node="test-node", service=protocol.SERVICE_NAME),
    )
    await db_route.handle(ctx, db_env)
    send_direct.assert_awaited_once()
    assert send_direct.await_args.args[0] == 101
    assert "malformed" in send_direct.await_args.args[1]
    assert "restore-backup" in send_direct.await_args.args[1]

    send_direct.reset_mock()
    git_route = next(r for r in BOT.event_routes if protocol.EVENT_HUB_GIT_CORRUPT in r.names)
    git_env = make_event(
        protocol.EVENT_HUB_GIT_CORRUPT,
        {
            "git_root": "/data/git",
            "repos": {"demo.git": "missing blob"},
        },
        src=Address(node="test-node", service=protocol.SERVICE_NAME),
    )
    await git_route.handle(ctx, git_env)
    send_direct.assert_awaited_once()
    assert send_direct.await_args.args[0] == 101
    assert "demo.git" in send_direct.await_args.args[1]
    assert "missing blob" in send_direct.await_args.args[1]
