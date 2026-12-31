from __future__ import annotations

import logging
import time
from collections.abc import Callable

from sa_home_node.wake.peers import NodeLink, WakeCache
from sa_home_node.wake.ready import ensure_service_ready

from sa_home_devlab import protocol
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.silence import SilenceService

log = logging.getLogger(__name__)

WAKE_STEP_INTERVAL_S = 60.0
WAKE_BACKOFF_S = 600.0


class ExecutorWaker:
    def __init__(
        self,
        store: HubStore,
        node_link: NodeLink,
        wake_store: WakeCache,
        executor_node: str,
        clock: Callable[[], float] = time.monotonic,
        silence: SilenceService | None = None,
    ) -> None:
        self._store = store
        self._node_link = node_link
        self._wake_store = wake_store
        self._executor_node = executor_node
        self._clock = clock
        self._last_attempt: float | None = None
        self._silence = silence

    async def step(self) -> str | None:
        if not self._executor_node:
            return None
        if not await self._store.queue.dispatch.pending_work():
            return None
        if await self._store.executor_alive():
            return None
        if self._silence is not None and await self._silence.load() is not None:
            return None
        now = self._clock()
        if self._last_attempt is not None and now - self._last_attempt < WAKE_BACKOFF_S:
            return None
        self._last_attempt = now
        outcome = await ensure_service_ready(
            self._node_link, self._wake_store, self._executor_node, protocol.EXECUTOR_SERVICE
        )
        log.info("Будим исполнителя «%s»: %s", self._executor_node, outcome)
        return outcome
