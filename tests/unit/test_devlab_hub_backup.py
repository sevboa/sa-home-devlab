from __future__ import annotations

import argparse
import asyncio
import contextlib
import socket
import sqlite3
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

from sa_home_devlab import protocol
from sa_home_devlab.bot.spec import BOT
from sa_home_devlab.config import DevlabHubConfig
from sa_home_devlab.ctl import CTL_COMMANDS
from sa_home_devlab.hub.app import _notify_corrupt_db, run_hub
from sa_home_devlab.hub.backup import restore_hub_backup, select_latest_valid_backup, take_backup
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.sqlite_backup import (
    HUB_DB_NAME,
    backup_dir_for,
    corrupt_marker_path,
    create_sqlite_backup,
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
    assert select_latest_valid_backup(backup_dir) == created[-1]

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

    restore_hub_backup(data_dir, backup_dir)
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


async def test_ctl_restore_backup_and_running_socket_denial(tmp_path: Path, capsys):
    data_dir = tmp_path / "data"
    backup_dir = backup_dir_for(data_dir)
    store = HubStore(data_dir)
    await store.open()
    await store.close()
    create_sqlite_backup(store.db_path, backup_dir, keep=3)
    store.db_path.write_bytes(b"corrupt")

    sock_path = tmp_path / "hub.sock"
    node_cfg = NodeConfig(
        path=tmp_path / "config.toml",
        node=NodeSection(id="test-node", plugins=["devlab"]),
        sections={"devlab_hub": {"data_dir": str(data_dir), "socket": str(sock_path)}},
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

    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(sock_path))
        listener.listen(1)
        assert await cmd.run(ctl_ctx, args) == 1
        assert "остановите" in capsys.readouterr().err
    finally:
        listener.close()
        sock_path.unlink(missing_ok=True)

    assert await cmd.run(ctl_ctx, args) == 0
    assert verify_sqlite_file(store.db_path)


async def test_bot_event_route_sends_corrupt_alert_to_owners_only():
    route = next(r for r in BOT.event_routes if protocol.EVENT_HUB_DB_CORRUPT in r.names)
    owner = SimpleNamespace(chat_id=101, is_owner=True)
    guest = SimpleNamespace(chat_id=202, is_owner=False)
    send_direct = AsyncMock()
    ctx = SimpleNamespace(
        book=SimpleNamespace(all=lambda: [owner, guest]),
        notifier=SimpleNamespace(send_direct=send_direct),
    )
    env = make_event(
        protocol.EVENT_HUB_DB_CORRUPT,
        {
            "db": "/data/hub.sqlite",
            "backup_dir": "/data/backups",
            "error": "malformed",
            "recovery": "nodectl devlab restore-backup",
        },
        src=Address(node="test-node", service=protocol.SERVICE_NAME),
    )
    await route.handle(ctx, env)
    send_direct.assert_awaited_once()
    call_args = send_direct.await_args
    assert call_args.args[0] == 101
    assert "malformed" in call_args.args[1]
    assert "restore-backup" in call_args.args[1]
