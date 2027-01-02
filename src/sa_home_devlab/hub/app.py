from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import sqlite3
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from aiohttp import web
from sa_home_node.proto.describe import ServiceDescription, ServiceInfo
from sa_home_node.proto.server import ProtoServer
from sa_home_node.proto.servicelink import ServiceLink
from sa_home_node.proto.wire import ERR_UNKNOWN_ACTION, ProtoError
from sa_home_node.wake.peers import MemoryWakeCache

from sa_home_devlab import protocol
from sa_home_devlab.address import resolve_bind_address
from sa_home_devlab.hub import connect_http, executor_api, git_http, mcp_http, repos
from sa_home_devlab.hub.backup import backup_loop
from sa_home_devlab.hub.http import build_app
from sa_home_devlab.hub.nodes import NodeDirectory, SwarmNodes
from sa_home_devlab.hub.queue import HubQueue
from sa_home_devlab.hub.service import HubService
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_advisor import TaskAdvisor
from sa_home_devlab.hub.tool_texts import DEFAULT_TOOLS_LANG
from sa_home_devlab.hub.waker import WAKE_STEP_INTERVAL_S, ExecutorWaker
from sa_home_devlab.hub.webui import WebUiClient
from sa_home_devlab.silence import SilenceService
from sa_home_devlab.sqlite_backup import (
    HubBusyError,
    HubLock,
    backup_dir_for,
    clear_corrupt_marker,
    corrupt_marker_path,
    write_corrupt_marker,
)

log = logging.getLogger(__name__)

PURGE_INTERVAL_S = 24 * 3600.0
FSCK_INTERVAL_S = 24 * 3600.0
FSCK_INITIAL_DELAY_S = 300.0
FSCK_STAMP_NAME = "git.fsck.last"
ALERT_CONNECT_TIMEOUT_S = 5.0
ALERT_POLL_S = 0.05
RECOVERY_CMD = "nodectl stop devlab_hub && nodectl devlab restore-backup && nodectl start devlab_hub"


class _CorruptHubHandler:
    def __init__(self, node: str, error: str) -> None:
        self._node = node
        self._error = error

    def describe(self) -> ServiceDescription:
        return ServiceDescription(
            info=ServiceInfo(node=self._node, service=protocol.SERVICE_NAME, version="0")
        )

    async def get_state(self) -> dict[str, Any]:
        return {"status": "corrupt", "error": self._error}

    async def run_command(self, action: str, args: dict[str, Any]) -> dict[str, Any]:
        raise ProtoError(ERR_UNKNOWN_ACTION, f"БД повреждена: {self._error}")


async def _notify_corrupt_db(
    ctx: Any,
    cfg: Any,
    db_path: Path,
    backup_dir: Path,
    error: Exception,
    *,
    connect_timeout_s: float = ALERT_CONNECT_TIMEOUT_S,
) -> bool:
    marker = corrupt_marker_path(cfg.data_dir)
    if marker.exists():
        log.error("Повторное оповещение о битой БД подавлено маркером %s", marker)
        return False
    payload = {
        "db": str(db_path),
        "backup_dir": str(backup_dir),
        "error": str(error),
        "recovery": RECOVERY_CMD,
    }
    sent = 0
    if ctx.broadcast is not None:
        sent = await ctx.broadcast(protocol.EVENT_HUB_DB_CORRUPT, payload)
    elif ctx.node_socket:
        node = ctx.node_id or socket.gethostname()
        server = ProtoServer(
            cfg.socket,
            _CorruptHubHandler(node, str(error)),
            token=ctx.swarm_token,
        )
        await server.start()
        try:
            deadline = time.monotonic() + connect_timeout_s
            while server.connection_count == 0 and time.monotonic() < deadline:  # noqa: ASYNC110
                await asyncio.sleep(ALERT_POLL_S)
            if server.connection_count > 0:
                sent = await server.broadcast_event(protocol.EVENT_HUB_DB_CORRUPT, payload)
        finally:
            await server.stop()
    if sent > 0:
        write_corrupt_marker(cfg.data_dir, str(error))
        return True
    return False


class _ServerEmitter:
    def __init__(self) -> None:
        self._server: ProtoServer | None = None

    def bind(self, server: ProtoServer) -> None:
        self._server = server

    async def __call__(self, event_type: str, data: dict) -> None:
        if self._server is not None:
            await self._server.broadcast_event(event_type, data)


async def purge_loop(hub_queue: HubQueue, retention_days: int, interval_s: float = PURGE_INTERVAL_S) -> None:
    while True:
        try:
            removed = await hub_queue.observation.purge(retention_days)
            log.info("Очистка ящика: удалено сообщений %d", removed)
        except Exception:
            log.exception("Очистка ящика не удалась")
        await asyncio.sleep(interval_s)


async def stall_loop(store: HubStore, threshold_s: float, interval_s: float) -> None:
    while True:
        try:
            alive = await store.executor_alive()
            flagged = await store.queue.observation.flag_stalled(threshold_s, alive)
            for message in flagged:
                log.warning("Задание %s без вестей: %s", message.job_id, message.payload)
            models = await store.models()
            live_models = [m[protocol.MODEL_NAME] for m in models]
            waiting = await store.queue.observation.flag_waiting(threshold_s, alive, live_models)
            for message in waiting:
                log.warning(
                    "Задание %s ждёт в очереди: %s %s",
                    message.job_id,
                    message.kind,
                    message.payload,
                )
        except Exception:
            log.exception("Проверка застоя заданий не удалась")
        await asyncio.sleep(interval_s)


async def wake_loop(waker: ExecutorWaker, interval_s: float = WAKE_STEP_INTERVAL_S) -> None:
    while True:
        try:
            await waker.step()
        except Exception:
            log.exception("Шаг будильника исполнителя не удался")
        await asyncio.sleep(interval_s)


def build_hub_app(
    store: HubStore,
    nodes: NodeDirectory,
    swarm_token: str = "",
    silence: SilenceService | None = None,
    content_dir: Path | None = None,
    all_jobs_clients: frozenset[str] = frozenset(),
    upstreams: dict[str, str] | None = None,
    tools_lang: str = DEFAULT_TOOLS_LANG,
    advisor: TaskAdvisor | None = None,
) -> web.Application:
    silence_service = silence if silence is not None else SilenceService(store)
    app = build_app(
        store,
        nodes,
        swarm_token,
        silence_service,
        content_dir,
        all_jobs_clients,
        upstreams,
        tools_lang,
        advisor,
    )
    connect_http.add_routes(app)
    git_http.add_routes(app)
    executor_api.add_routes(app)
    mcp_http.add_routes(app)
    return app


def _read_fsck_stamp(data_dir: Path) -> float | None:
    stamp_path = data_dir / FSCK_STAMP_NAME
    if not stamp_path.is_file():
        return None
    try:
        return float(stamp_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_fsck_stamp(data_dir: Path, timestamp: float) -> None:
    data_dir.mkdir(parents=True, exist_ok=True)
    stamp_path = data_dir / FSCK_STAMP_NAME
    tmp_path = stamp_path.with_name(f"{stamp_path.name}.tmp")
    try:
        tmp_path.write_text(f"{timestamp:.3f}\n", encoding="utf-8")
        os.replace(tmp_path, stamp_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


async def _check_git_repos(ctx: Any, server: ProtoServer, git_root: Path) -> None:
    broken_repos = await repos.fsck_all(git_root)
    if not broken_repos:
        return
    summary = "; ".join(f"{name}: {detail}" for name, detail in sorted(broken_repos.items()))
    log.error("git fsck выявил повреждения bare-репозиториев: %s", summary)
    git_payload = {"git_root": str(git_root), "repos": broken_repos}
    try:
        if ctx.broadcast is not None:
            await ctx.broadcast(protocol.EVENT_HUB_GIT_CORRUPT, git_payload)
        else:
            await server.broadcast_event(protocol.EVENT_HUB_GIT_CORRUPT, git_payload)
    except Exception:
        log.exception("Не удалось отправить оповещение о повреждённых git-репозиториях")


async def fsck_loop(
    ctx: Any,
    server: ProtoServer,
    data_dir: Path,
    git_root: Path,
    *,
    interval_s: float = FSCK_INTERVAL_S,
    initial_delay_s: float = FSCK_INITIAL_DELAY_S,
    now_fn: Callable[[], float] = time.time,
) -> None:
    if initial_delay_s > 0:
        await asyncio.sleep(initial_delay_s)
    while True:
        try:
            last = await asyncio.to_thread(_read_fsck_stamp, data_dir)
            now = now_fn()
            if last is not None and now - last < interval_s:
                await asyncio.sleep(max(1.0, interval_s - (now - last)))
                continue
            await _check_git_repos(ctx, server, git_root)
            await asyncio.to_thread(_write_fsck_stamp, data_dir, now_fn())
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Фоновая проверка git fsck не удалась")
        await asyncio.sleep(interval_s)


async def run_hub(ctx) -> None:
    cfg = ctx.sections["devlab_hub"]
    host = await resolve_bind_address(cfg.bind_host, cfg.address_command)
    backup_dir = backup_dir_for(cfg.data_dir, cfg.backup_dir)
    hub_lock = HubLock(cfg.data_dir)
    if not await asyncio.to_thread(hub_lock.acquire):
        raise HubBusyError("Служба devlab_hub уже запущена — сначала остановите её (nodectl stop devlab_hub)")
    try:
        emitter = _ServerEmitter()
        store = HubStore(
            cfg.data_dir,
            cfg.bench_windows,
            emitter=emitter,
            architect_model=cfg.architect_model,
        )
        try:
            await store.open()
        except (RuntimeError, sqlite3.DatabaseError) as exc:
            log.critical("БД хаба %s не открылась: %s", store.db_path, exc)
            try:
                await _notify_corrupt_db(ctx, cfg, store.db_path, backup_dir, exc)
            except Exception:
                log.exception("Не удалось отправить оповещение о повреждённой БД")
            raise
        clear_corrupt_marker(cfg.data_dir)
        webui = WebUiClient(cfg.webui_url, cfg.webui_token, cfg.webui_model)
        store.queue.events.attach_chat_sender(webui)
        refreshed_hooks = repos.refresh_hooks(store.git_root)
        if refreshed_hooks:
            log.warning("Хуки pre-receive переписаны под текущий python: %s", ", ".join(refreshed_hooks))
        updated_repos = await repos.ensure_repo_config(store.git_root)
        if updated_repos:
            log.info("Настройки git (включая core.fsync) обновлены: %s", ", ".join(updated_repos))
        await store.epics.resume_all()
        node_link = None
        if ctx.node_socket:
            node_link = ServiceLink(
                ctx.node_socket, token=ctx.swarm_token, display_name="нода (devlab_hub)"
            )
            await node_link.start()
        silence = SilenceService(store)

        async def on_executor_unreachable(node: str) -> None:
            payload = {"node": node}
            try:
                if ctx.broadcast is not None:
                    await ctx.broadcast(protocol.EVENT_EXECUTOR_UNREACHABLE, payload)
                else:
                    await server.broadcast_event(protocol.EVENT_EXECUTOR_UNREACHABLE, payload)
            except Exception:
                log.exception("Не удалось отправить оповещение о недостижимом исполнителе «%s»", node)

        waker = ExecutorWaker(
            store,
            node_link,  # type: ignore
            MemoryWakeCache(),
            cfg.executor_node,
            silence=silence,
            on_unreachable=on_executor_unreachable,
        )
        nodes = SwarmNodes(
            node_link.get_state if node_link else dict,  # type: ignore
            ctx.node_id or socket.gethostname(),
            host,
        )
        server = ProtoServer(cfg.socket, HubService(store, nodes), token=ctx.swarm_token)
        await server.start()
        emitter.bind(server)
        content_dir = Path(cfg.content_dir) if cfg.content_dir else None
        runner = web.AppRunner(
            build_hub_app(
                store,
                nodes,
                ctx.swarm_token,
                silence,
                content_dir,
                frozenset(cfg.all_jobs_clients),
                cfg.upstreams,
                cfg.tools_lang,
                TaskAdvisor(cfg.advisor, store),
            )
        )
        await runner.setup()
        await web.TCPSite(runner, host, cfg.port).start()
        log.info("Служба devlab_hub запущена: http://%s:%d, данные %s", host, cfg.port, cfg.data_dir)
        purge_task = asyncio.create_task(purge_loop(store.queue, cfg.mailbox_retention_days))
        wake_task = asyncio.create_task(wake_loop(waker))
        stall_task = asyncio.create_task(stall_loop(store, cfg.stalled_after_min * 60.0, cfg.stall_check_s))
        fsck_task = asyncio.create_task(fsck_loop(ctx, server, cfg.data_dir, store.git_root))
        tasks = [purge_task, wake_task, stall_task, fsck_task]
        if cfg.backup_interval_s > 0:
            tasks.append(
                asyncio.create_task(
                    backup_loop(store.db_path, backup_dir, cfg.backup_interval_s, cfg.backup_keep)
                )
            )
        try:
            await asyncio.Event().wait()
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with contextlib.suppress(asyncio.CancelledError):
                    await task
            await webui.close()
            if node_link:
                await node_link.stop()
            log.info("Останов службы devlab_hub...")
            await runner.cleanup()
            await server.stop()
            await store.close()
            log.info("Служба devlab_hub остановлена чисто")
    finally:
        await asyncio.to_thread(hub_lock.release)
