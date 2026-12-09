from __future__ import annotations

import asyncio
import fcntl
import logging
import socket
from pathlib import Path

from sa_home_node.proto.server import ProtoServer

from sa_home_devlab.config import DevlabConfig
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.park import ParkMode
from sa_home_devlab.executor.podman import PodmanTestRunner
from sa_home_devlab.executor.routing import (
    GatewayModels,
    ModelCatalog,
)
from sa_home_devlab.executor.runner import TestRunner
from sa_home_devlab.executor.service import ExecutorService
from sa_home_devlab.executor.worker import (
    TestWorker,
    WorkerSettings,
)
from sa_home_devlab.executor.wrapper import PauseClock, WrapperClient
from sa_home_devlab.models.neighbor import NeighborGate, start_following, stop_following

log = logging.getLogger(__name__)

EXECUTOR_DIR = "executor"
RUNNER_CLOSE_TIMEOUT_S = 20.0
LOCK_FILE = "executor.lock"
LOCK_LOG_INTERVAL_S = 30.0
LOCK_POLL_INTERVAL_S = 1.0


def build_runner(cfg: DevlabConfig, pause: PauseClock | None = None) -> TestRunner:
    return PodmanTestRunner(cfg, pause=pause)


def work_dir_of(cfg: DevlabConfig) -> Path:
    return Path(cfg.work_dir) if cfg.work_dir else Path(cfg.root) / EXECUTOR_DIR


async def acquire_work_lock(work_dir: Path):
    handle = (work_dir / LOCK_FILE).open("a")
    waited = 0.0
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if waited % LOCK_LOG_INTERVAL_S < LOCK_POLL_INTERVAL_S:
                log.warning(
                    "Каталог %s занят другим исполнителем, жду замок (%.0f с)", work_dir, waited
                )
            await asyncio.sleep(LOCK_POLL_INTERVAL_S)
            waited += LOCK_POLL_INTERVAL_S


def agent_limits(cfg: DevlabConfig):
    from sa_home_devlab.executor.agent_worker import AgentLimits
    return AgentLimits(
        max_steps=cfg.agent_max_steps,
        max_wall_s=cfg.agent_max_wall_s,
        max_red_runs=cfg.agent_max_red_runs,
        max_cost_usd=cfg.agent_max_cost_usd,
        max_tokens=cfg.agent_max_tokens,
        context_tokens=cfg.agent_context_tokens,
        reply_tokens=cfg.agent_reply_tokens,
    )


MEMORY_UNITS_MB = {"k": 1 / 1024, "m": 1, "g": 1024}
MIN_SLOT_MEMORY_MB = 2048


def split_memory(memory: str, slots: int) -> str:
    if slots == 1:
        return memory
    total_mb = int(memory[:-1]) * MEMORY_UNITS_MB[memory[-1]]
    return f"{max(MIN_SLOT_MEMORY_MB, int(total_mb // slots))}m"


def slot_dir(work_dir: Path, index: int) -> Path:
    return work_dir if index == 0 else work_dir / f"agent-{index}"


async def run_executor(ctx) -> None:
    cfg = ctx.config
    if not cfg.hub_url or not cfg.hub_token:
        raise RuntimeError("devlab: нужны hub_url и hub_token (роль executor)")
    containers = WrapperClient(cfg)
    gate = NeighborGate(
        freeze=containers.pause, thaw=containers.unpause, freeze_max_s=cfg.freeze_max_s
    )
    runner = build_runner(cfg, gate)
    work_dir = work_dir_of(cfg)
    work_dir.mkdir(parents=True, exist_ok=True)
    work_lock = await acquire_work_lock(work_dir)
    hub = ExecutorHub(cfg.hub_url, cfg.hub_token)
    catalog = ModelCatalog(hub)
    gateways = GatewayModels(catalog, cfg.hub_token)
    park = ParkMode()
    busy = BusyTracker(cfg.owner_wait_s, park=park)
    worker_settings = WorkerSettings(
        hub_url=cfg.hub_url,
        token=cfg.hub_token,
        work_dir=work_dir,
        poll_interval_s=cfg.poll_interval_s,
        heartbeat_interval_s=cfg.heartbeat_interval_s,
        specs_dir=Path(cfg.specs_dir).expanduser() if cfg.specs_dir else None,
        park=park,
    )
    tester = TestWorker(hub, runner, worker_settings, busy)
    service = ExecutorService(ctx.node_id or socket.gethostname(), busy, park=park)
    server = ProtoServer(cfg.socket, service, token=ctx.swarm_token)
    await server.start()
    log.info(
        "Служба devlab (исполнитель) запущена: хаб %s, каталог %s",
        hub.url,
        work_dir,
    )
    neighbor = start_following(gate, cfg.neighbor_socket or ctx.node_socket)
    tasks = [
        asyncio.create_task(tester.run_loops(heartbeat=False)),
    ]
    try:
        await asyncio.Event().wait()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        try:
            await asyncio.wait_for(runner.aclose(), RUNNER_CLOSE_TIMEOUT_S)
        except TimeoutError:
            log.warning("Уборка контейнеров не закончилась за %g с", RUNNER_CLOSE_TIMEOUT_S)
        await stop_following(neighbor, gate)
        log.info("Останов службы devlab...")
        await gateways.close()
        await server.stop()
        await hub.close()
        log.info("Служба devlab остановлена чисто")
        work_lock.close()
