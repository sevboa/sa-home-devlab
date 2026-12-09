from __future__ import annotations

import asyncio
import contextlib
import logging
import socket

from aiohttp import web
from sa_home_node.proto.server import ProtoServer
from sa_home_node.proto.servicelink import ServiceLink
from sa_home_node.wake.peers import NodeLink  # noqa: F401

from sa_home_devlab import protocol
from sa_home_devlab.db.connection import Database
from sa_home_devlab.hub import connect_http, executor_api, git_http, mcp_http
from sa_home_devlab.hub.http import build_app
from sa_home_devlab.hub.nodes import NodeDirectory, SwarmNodes
from sa_home_devlab.hub.queue import HubQueue
from sa_home_devlab.hub.service import HubService
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.waker import WAKE_STEP_INTERVAL_S, ExecutorWaker
from sa_home_devlab.silence import MemoryStateStore, SilenceService
from sa_home_devlab.utils.process import run

log = logging.getLogger(__name__)

VPN_IP_TIMEOUT_S = 10.0
PURGE_INTERVAL_S = 24 * 3600.0
WAKE_DB_NAME = "wake.sqlite"


class _ServerEmitter:
    def __init__(self) -> None:
        self._server: ProtoServer | None = None

    def bind(self, server: ProtoServer) -> None:
        self._server = server

    async def __call__(self, event_type: str, data: dict) -> None:
        if self._server is not None:
            await self._server.broadcast_event(event_type, data)


async def purge_loop(
    hub_queue: HubQueue, retention_days: int, interval_s: float = PURGE_INTERVAL_S
) -> None:
    while True:
        try:
            removed = await hub_queue.purge(retention_days)
            log.info("Очистка ящика: удалено сообщений %d", removed)
        except Exception:
            log.exception("Очистка ящика не удалась")
        await asyncio.sleep(interval_s)


async def stall_loop(store: HubStore, threshold_s: float, interval_s: float) -> None:
    while True:
        try:
            alive = await store.executor_alive()
            flagged = await store.queue.flag_stalled(threshold_s, alive)
            for message in flagged:
                log.warning("Задание %s без вестей: %s", message.job_id, message.payload)
            models = await store.models()
            live_models = [m[protocol.MODEL_NAME] for m in models]
            waiting = await store.queue.flag_waiting(threshold_s, alive, live_models)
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


async def vpn_address() -> str:
    try:
        result = await run(["vpn", "ip", "-4"], timeout=VPN_IP_TIMEOUT_S)
    except (OSError, TimeoutError) as exc:
        raise RuntimeError(f"не удалось спросить адрес vpn0: {exc}") from exc
    words = result.stdout_text.split()
    if result.returncode != 0 or not words:
        raise RuntimeError(f"vpn ip -4 не дал адреса: {result.stderr_text}")
    return words[0]


def build_hub_app(
    store: HubStore,
    nodes: NodeDirectory,
    swarm_token: str = "",
    silence: SilenceService | None = None,
) -> web.Application:
    app = build_app(store, nodes, swarm_token, silence)
    connect_http.add_routes(app)
    git_http.add_routes(app)
    executor_api.add_routes(app)
    mcp_http.add_routes(app)
    return app


async def run_hub(ctx) -> None:
    cfg = ctx.sections["devlab_hub"]
    host = cfg.bind_host or await vpn_address()
    emitter = _ServerEmitter()
    store = HubStore(cfg.data_dir, cfg.bench_windows, emitter=emitter)
    await store.open()
    await store.epics.resume_all()
    wake_db = Database(cfg.data_dir / WAKE_DB_NAME)
    await wake_db.open()
    node_link = None
    if ctx.node_socket:
        node_link = ServiceLink(
            ctx.node_socket, token=ctx.swarm_token, display_name="нода (devlab_hub)"
        )
        await node_link.start()
    silence = SilenceService(MemoryStateStore())
    waker = ExecutorWaker(store, node_link, None, cfg.executor_node, silence=silence)
    nodes = SwarmNodes(node_link.get_state if node_link else dict, ctx.node_id or socket.gethostname(), host)
    server = ProtoServer(cfg.socket, HubService(store, nodes), token=ctx.swarm_token)
    await server.start()
    emitter.bind(server)
    runner = web.AppRunner(build_hub_app(store, nodes, ctx.swarm_token, silence))
    await runner.setup()
    await web.TCPSite(runner, host, cfg.port).start()
    log.info("Служба devlab_hub запущена: http://%s:%d, данные %s", host, cfg.port, cfg.data_dir)
    purge_task = asyncio.create_task(purge_loop(store.queue, cfg.mailbox_retention_days))
    wake_task = asyncio.create_task(wake_loop(waker))
    stall_task = asyncio.create_task(
        stall_loop(store, cfg.stalled_after_min * 60.0, cfg.stall_check_s)
    )
    try:
        await asyncio.Event().wait()
    finally:
        for task in (purge_task, wake_task, stall_task):
            task.cancel()
        for task in (purge_task, wake_task, stall_task):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if node_link:
            await node_link.stop()
        await wake_db.close()
        log.info("Останов службы devlab_hub...")
        await runner.cleanup()
        await server.stop()
        await store.close()
        log.info("Служба devlab_hub остановлена чисто")
