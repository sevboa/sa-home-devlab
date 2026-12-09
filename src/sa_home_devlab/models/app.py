from __future__ import annotations

import asyncio
import contextlib
import logging

from aiohttp import web

from sa_home_devlab import protocol
from sa_home_devlab.models.backends import build_backend
from sa_home_devlab.models.gateway import Gateway
from sa_home_devlab.models.hubclient import HEARTBEAT_INTERVAL_S, HubClient
from sa_home_devlab.models.ledger import Ledger
from sa_home_devlab.models.limits import RateWindow
from sa_home_devlab.models.neighbor import NeighborGate, start_following, stop_following
from sa_home_devlab.models.slice import SliceControl
from sa_home_devlab.utils.process import run as _run_process

log = logging.getLogger(__name__)

VPN_IP_TIMEOUT_S = 10.0
PROVIDER_QUOTA_INTERVAL_S = 3600.0
FALLBACK_NEIGHBOR_SOCKET = "./data/llm.sock"


async def vpn_address() -> str:
    try:
        result = await _run_process(["vpn", "ip", "-4"], timeout=VPN_IP_TIMEOUT_S)
    except (OSError, TimeoutError) as exc:
        raise RuntimeError(f"не удалось спросить адрес vpn0: {exc}") from exc
    words = result.stdout_text.split()
    if result.returncode != 0 or not words:
        raise RuntimeError(f"vpn ip -4 не дал адреса: {result.stderr_text}")
    return words[0]


async def heartbeat_loop(
    gateway: Gateway, hub: HubClient, interval_s: float = HEARTBEAT_INTERVAL_S
) -> None:
    while True:
        try:
            reply = await hub.heartbeat(await gateway.heartbeat_body())
            gateway.note_shared(reply)
        except Exception:
            log.exception("Heartbeat шлюза не удался")
        await asyncio.sleep(interval_s)


async def provider_quota_loop(
    gateway: Gateway, interval_s: float = PROVIDER_QUOTA_INTERVAL_S
) -> None:
    while True:
        try:
            await gateway.refresh_provider_quota()
        except Exception:
            log.exception("Обновление provider_quota не удалось")
        await asyncio.sleep(interval_s)


async def run_models(ctx) -> None:
    sections = getattr(ctx, "sections", None)
    cfg = sections["devlab_models"] if sections and "devlab_models" in sections else ctx.devlab_models
    if not cfg.hub_url or not cfg.hub_token or not cfg.entries:
        raise RuntimeError(
            "devlab_models: нужны hub_url, hub_token и хотя бы одна [devlab_models.<имя>]"
        )
    host = cfg.bind_host or await vpn_address()
    control = SliceControl()
    backends = {
        name: build_backend(name, spec, cfg, control) for name, spec in cfg.entries.items()
    }
    local = any(spec.kind == protocol.MODEL_KIND_LLAMACPP for spec in cfg.entries.values())
    gate = NeighborGate(
        freeze=control.freeze,
        thaw=control.thaw,
        freeze_max_s=cfg.freeze_max_s,
        on_night=control.set_night,
    )
    neighbor = (
        start_following(gate, cfg.neighbor_socket or FALLBACK_NEIGHBOR_SOCKET) if local else None
    )
    windows = {name: RateWindow(spec.rpm) for name, spec in cfg.entries.items()}
    ledger = Ledger(cfg.data_dir)
    await ledger.open()
    hub = HubClient(cfg.hub_url, cfg.hub_token)
    gateway = Gateway(backends, ledger, hub, windows, url=f"http://{host}:{cfg.port}")
    runner = web.AppRunner(gateway.build_app())
    await runner.setup()
    await web.TCPSite(runner, host, cfg.port).start()
    log.info(
        "Служба devlab_models запущена: http://%s:%d, моделей %d", host, cfg.port, len(backends)
    )
    beat = asyncio.create_task(heartbeat_loop(gateway, hub))
    quota = asyncio.create_task(provider_quota_loop(gateway))
    try:
        await _wait_for_shutdown()
    finally:
        beat.cancel()
        quota.cancel()
        for task in (beat, quota):
            with contextlib.suppress(asyncio.CancelledError):
                await task
        if neighbor is not None:
            await stop_following(neighbor, gate)
        log.info("Останов службы devlab_models...")
        await runner.cleanup()
        for backend in backends.values():
            await backend.close()
        await hub.close()
        await ledger.close()
        log.info("Служба devlab_models остановлена чисто")


async def _wait_for_shutdown() -> None:
    stop = asyncio.Event()
    import signal
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    await stop.wait()
