from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.park import ParkMode

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AgentSettings:
    hub_url: str
    token: str
    work_dir: Path
    poll_interval_s: float
    heartbeat_interval_s: float
    specs_dir: Path | None = None
    park: ParkMode = field(default_factory=ParkMode)


class AgentWorker:
    def __init__(
        self,
        hub: ExecutorHub,
        models: Any,
        sandbox_factory: Any,
        settings: AgentSettings,
        catalog: Any,
        busy: BusyTracker | None = None,
    ) -> None:
        self._hub = hub
        self._models = models
        self._sandbox_factory = sandbox_factory
        self._settings = settings
        self._catalog = catalog
        self._busy = busy or BusyTracker()
        self._pending: list[dict[str, Any]] = []

    @property
    def pending_messages(self) -> list[dict[str, Any]]:
        return self._pending

    async def recover(self) -> bool:
        return True

    async def claim_once(self) -> bool:
        if self._settings.park.active:
            return False
        job = await self._hub.claim([protocol.JOB_KIND_AGENT])
        return job is not None
