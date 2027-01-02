from __future__ import annotations

import asyncio
import contextlib
import fcntl
import logging
import socket
from dataclasses import replace
from pathlib import Path

from sa_home_node.proto.server import ProtoServer

from sa_home_devlab import protocol
from sa_home_devlab.agent.loop_state import AgentLimits
from sa_home_devlab.agent.model import ModelFactory
from sa_home_devlab.agent.prompt_texts import use_prompt_texts
from sa_home_devlab.config import DevlabConfig, executor_work_dir
from sa_home_devlab.executor.agent_sandbox import SandboxFactory, podman_sandbox_factory
from sa_home_devlab.executor.agent_state import SlotRegistry
from sa_home_devlab.executor.agent_worker import AgentSettings, AgentWorker
from sa_home_devlab.executor.ask import AskRunner
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.external_runtime import ExternalRuntime, enabled_externals
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.park import ParkMode
from sa_home_devlab.executor.podman import PodmanTestRunner
from sa_home_devlab.executor.routing import (
    MODELS_ANY,
    MODELS_EXTERNAL,
    GatewayModels,
    ModelCatalog,
)
from sa_home_devlab.executor.runner import TestRunner
from sa_home_devlab.executor.service import ExecutorService
from sa_home_devlab.executor.silence_relay import SilenceRelay
from sa_home_devlab.executor.worker import (
    TestWorker,
    WorkerLoops,
    WorkerSettings,
    forever,
    send_heartbeat,
)
from sa_home_devlab.executor.wrapper import PauseClock, WrapperClient
from sa_home_devlab.models.neighbor import NeighborGate, start_following, stop_following

log = logging.getLogger(__name__)

ASK_DIR = "ask"
RUNNER_CLOSE_TIMEOUT_S = 20.0
LOCK_FILE = "executor.lock"
LOCK_LOG_INTERVAL_S = 30.0
LOCK_POLL_INTERVAL_S = 1.0


def build_runner(cfg: DevlabConfig, pause: PauseClock | None = None) -> TestRunner:
    return PodmanTestRunner(cfg, pause=pause)


def work_dir_of(cfg: DevlabConfig) -> Path:
    return executor_work_dir(cfg)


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


def agent_limits(cfg: DevlabConfig) -> AgentLimits:
    return AgentLimits(
        max_steps=cfg.agent_max_steps,
        max_wall_s=cfg.agent_max_wall_s,
        max_red_runs=cfg.agent_max_red_runs,
        max_cost_usd=cfg.agent_max_cost_usd,
        max_tokens=cfg.agent_max_tokens,
        context_tokens=cfg.agent_context_tokens,
        reply_tokens=cfg.agent_reply_tokens,
        finish_nudge_after=cfg.agent_finish_nudge_after,
        reply_cap_tokens=cfg.agent_reply_cap_tokens,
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


async def run_executor(
    ctx,
    runner: TestRunner | None = None,
    sandboxes: SandboxFactory | None = None,
    models: ModelFactory | None = None,
) -> None:
    cfg = ctx.config
    if not cfg.hub_url or not cfg.hub_token:
        raise RuntimeError("devlab: нужны hub_url и hub_token (роль executor)")
    containers = WrapperClient(cfg)
    gate = NeighborGate(
        freeze=containers.pause, thaw=containers.unpause, freeze_max_s=cfg.freeze_max_s
    )
    runner = runner or build_runner(cfg, gate)
    work_dir = work_dir_of(cfg)
    work_dir.mkdir(parents=True, exist_ok=True)
    work_lock = await acquire_work_lock(work_dir)
    hub = ExecutorHub(cfg.hub_url, cfg.hub_token)
    catalog = ModelCatalog(hub)
    gateways = GatewayModels(catalog, cfg.hub_token)
    park = ParkMode()
    busy = BusyTracker(cfg.owner_wait_s, park=park)
    specs_dir = await asyncio.to_thread(Path(cfg.specs_dir).expanduser) if cfg.specs_dir else None
    worker_settings = WorkerSettings(
        hub_url=cfg.hub_url,
        token=cfg.hub_token,
        work_dir=work_dir,
        poll_interval_s=cfg.poll_interval_s,
        heartbeat_interval_s=cfg.heartbeat_interval_s,
        specs_dir=specs_dir,
        park=park,
        ask_runner=AskRunner(models or gateways),
    )
    use_prompt_texts(ctx.content.file_text)
    tester = TestWorker(hub, runner, worker_settings, busy, kinds=(protocol.JOB_KIND_TEST,))
    ask_dir = work_dir / ASK_DIR
    ask_dir.mkdir(exist_ok=True)
    ask_settings = replace(worker_settings, work_dir=ask_dir)
    asker = TestWorker(hub, runner, ask_settings, busy, kinds=(protocol.JOB_KIND_ASK,))
    slots = SlotRegistry()
    kinds = cfg.agent_slot_models or [MODELS_ANY] * cfg.agent_slots
    slot_dirs = [slot_dir(work_dir, index) for index in range(len(kinds))]
    slot_cpus = cfg.agent_cpus / len(kinds)
    slot_memory = split_memory(cfg.agent_memory, len(kinds))
    sandbox_factory = sandboxes or podman_sandbox_factory(
        cfg,
        pause=gate,
        cpus=slot_cpus,
        memory=slot_memory,
    )
    external_runtime: ExternalRuntime | None = None
    enabled_ext = enabled_externals(cfg)
    if enabled_ext:
        if MODELS_EXTERNAL not in kinds:
            log.warning(
                "Внешние логины настроены (%s), но в agent_slot_models нет слота 'external'",
                ", ".join(sorted(enabled_ext)),
            )
        external_runtime = ExternalRuntime(
            cfg,
            containers,
            work_dir,
            cpus=slot_cpus,
            memory=slot_memory,
        )
        try:
            await external_runtime.start()
        except Exception as exc:
            log.error("Запуск ExternalRuntime не удался, служба продолжит без внешних моделей: %s", exc)
            with contextlib.suppress(Exception):
                await external_runtime.aclose()
            external_runtime = None
    agents: list[AgentWorker] = []
    for index, directory in enumerate(slot_dirs):
        directory.mkdir(parents=True, exist_ok=True)
        agents.append(
            AgentWorker(
                hub,
                models or gateways,
                sandbox_factory,
                AgentSettings(
                    hub_url=worker_settings.hub_url,
                    token=worker_settings.token,
                    work_dir=directory,
                    poll_interval_s=worker_settings.poll_interval_s,
                    heartbeat_interval_s=worker_settings.heartbeat_interval_s,
                    specs_dir=worker_settings.specs_dir,
                    park=worker_settings.park,
                    ask_runner=worker_settings.ask_runner,
                    limits=agent_limits(cfg),
                    profiles=cfg.agent_profiles,
                    slots=slots,
                    models_kind=kinds[index],
                    external_runtime=external_runtime,
                ),
                catalog,
                busy,
            )
        )
    service = ExecutorService(ctx.node_id or socket.gethostname(), busy, park=park)
    relay = SilenceRelay(cfg.switch_url) if cfg.switch_url else None
    server = ProtoServer(cfg.socket, service, token=ctx.swarm_token)
    await server.start()
    log.info(
        "Служба devlab (исполнитель) запущена: хаб %s, каталог %s, агентских слотов %d (%s)",
        hub.url,
        work_dir,
        len(kinds),
        ", ".join(kinds),
    )
    neighbor_socket = cfg.neighbor_socket or ctx.node_socket
    neighbor = start_following(gate, neighbor_socket) if neighbor_socket else None
    tasks = [
        asyncio.create_task(tester.run(heartbeat=False)),
        asyncio.create_task(asker.run(heartbeat=False)),
        *(asyncio.create_task(agent.run(heartbeat=False)) for agent in agents),
        asyncio.create_task(
            beat_forever(
                hub,
                busy,
                (tester, asker, *agents),
                cfg.heartbeat_interval_s,
                agents[0],
                relay=relay,
                external_runtime=external_runtime,
            )
        ),
    ]
    if external_runtime is not None:
        tasks.append(
            asyncio.create_task(
                forever(
                    external_runtime.poll_all,
                    cfg.external_defaults.quota_poll_s,
                    "Опрос квоты",
                    agents[0].scrub,
                )
            )
        )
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
        if external_runtime is not None:
            await external_runtime.aclose()
        if neighbor is not None:
            await stop_following(neighbor, gate)
        log.info("Останов службы devlab...")
        await gateways.close()
        if relay is not None:
            await relay.close()
        await server.stop()
        await hub.close()
        log.info("Служба devlab остановлена чисто")
        work_lock.close()


async def beat_forever(
    hub: ExecutorHub,
    busy: BusyTracker,
    workers: tuple[WorkerLoops, ...],
    interval_s: float,
    scrubber: WorkerLoops,
    relay: SilenceRelay | None = None,
    external_runtime: ExternalRuntime | None = None,
) -> None:
    async def beat() -> None:
        jobs = [job for worker in workers for job in worker.jobs]
        held = [job for worker in workers for job in worker.held_jobs]
        progress = {key: count for worker in workers for key, count in worker.progress.items()}
        live = {key: entry for worker in workers for key, entry in worker.live.items()}
        if external_runtime is not None:
            ext_models, ext_limits = external_runtime.heartbeat_models()
            reply = await send_heartbeat(
                hub, busy, jobs, progress, live, models=ext_models, limits=ext_limits, held=held
            )
            external_runtime.update_unlocked(reply.get(protocol.FIELD_QUOTA_UNLOCKED))
        else:
            reply = await send_heartbeat(hub, busy, jobs, progress, live, held=held)
        if relay is not None:
            await relay.push(reply)

    await forever(beat, interval_s, "Heartbeat", scrubber.scrub)
