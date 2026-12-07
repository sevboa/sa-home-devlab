from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.park import ParkMode
from sa_home_devlab.executor.runner import TestRunner

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class WorkerSettings:
    hub_url: str
    token: str
    work_dir: Path
    poll_interval_s: float
    heartbeat_interval_s: float
    specs_dir: Path | None = None
    park: ParkMode = field(default_factory=ParkMode)


async def send_heartbeat(
    hub: ExecutorHub,
    busy: BusyTracker,
    jobs: Sequence[str],
    progress: dict[str, int] | None = None,
    live: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    body: dict = {protocol.FIELD_BUSY: bool(jobs), protocol.FIELD_JOBS: list(jobs)}
    if progress:
        body[protocol.FIELD_PROGRESS] = dict(progress)
    if live:
        body[protocol.FIELD_LIVE] = {job_id: dict(entry) for job_id, entry in live.items()}
    reply = await hub.heartbeat(body)
    busy.set_queued(int(reply.get(protocol.FIELD_QUEUED, 0)))
    return reply


class WorkerLoops:
    def __init__(
        self, hub: ExecutorHub, settings: WorkerSettings, busy: BusyTracker | None = None
    ) -> None:
        self._hub = hub
        self._settings = settings
        self._busy = busy or BusyTracker()
        self._current: str | None = None

    def scrub(self, text: str) -> str:
        token = self._settings.token
        return text.replace(token, "***") if token else text

    @property
    def jobs(self) -> list[str]:
        return [self._current] if self._current is not None else []

    @property
    def progress(self) -> dict[str, int]:
        return {}

    @property
    def live(self) -> dict[str, dict[str, Any]]:
        return {}

    async def beat(self) -> None:
        await send_heartbeat(self._hub, self._busy, self.jobs, self.progress, self.live)

    async def poll_once(self) -> None:
        raise NotImplementedError

    async def claim_once(self) -> bool:
        raise NotImplementedError

    async def _claim_loop(self) -> None:
        while True:
            claimed = False
            try:
                claimed = await self.claim_once()
            except asyncio.CancelledError:
                raise
            except (OSError, RuntimeError, ValueError) as exc:
                log.warning("Запрос задания: %s", self.scrub(f"{type(exc).__name__}: {exc}"))
            if not claimed:
                await asyncio.sleep(self._settings.poll_interval_s)

    async def run_loops(
        self, extra: Sequence[tuple[Callable, str]] = (), heartbeat: bool = True
    ) -> None:
        tasks = [
            *(
                [
                    asyncio.create_task(self.beat())
                ]
                if heartbeat
                else []
            ),
            asyncio.create_task(self.poll_once()),
            asyncio.create_task(self._claim_loop()),
            *(
                asyncio.create_task(step())
                for step, what in extra
            ),
        ]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


class TestWorker(WorkerLoops):
    __test__ = False

    def __init__(
        self,
        hub: ExecutorHub,
        runner: TestRunner,
        settings: WorkerSettings,
        busy: BusyTracker | None = None,
    ) -> None:
        super().__init__(hub, settings, busy)
        self._runner = runner
        self._cursor = 0

    @property
    def cursor(self) -> int:
        return self._cursor

    async def recover(self) -> bool:
        return True

    async def poll_once(self) -> None:
        _messages, cursor = await self._hub.poll(self._cursor)
        self._cursor = cursor

    async def claim_once(self) -> bool:
        if self._settings.park.active:
            return False
        job = await self._hub.claim([protocol.JOB_KIND_TEST])
        return job is not None
