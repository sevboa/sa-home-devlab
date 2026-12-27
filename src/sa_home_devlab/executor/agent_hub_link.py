from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.agent.trace import StepTrace
from sa_home_devlab.executor.agent_state import STEPS_FILE, AgentStateStore, OutboxItem
from sa_home_devlab.executor.hub import ExecutorHub, HubRequestError
from sa_home_devlab.executor.worker import denied_as_final
from sa_home_devlab.wire import Message

log = logging.getLogger(__name__)


class AgentHubLink:
    def __init__(
        self,
        hub: ExecutorHub,
        store: AgentStateStore,
        scrub: Callable[[str], str],
        on_closed_on_hub: Callable[[str], None],
    ) -> None:
        self._hub = hub
        self._store = store
        self._scrub = scrub
        self._on_closed_on_hub = on_closed_on_hub
        self._drain_lock = asyncio.Lock()

    async def send(self, job_id: str, kind: str, payload: dict[str, Any]) -> None:
        self._store.outbox.items.append(OutboxItem(job_id=job_id, kind=kind, payload=payload))
        self._store.save_outbox()
        await self.drain()

    async def drain(self) -> None:
        async with self._drain_lock:
            while self._store.outbox.items:
                item = self._store.outbox.items[0]
                try:
                    await self._hub.post(item.job_id, item.kind, item.payload)
                except HubRequestError as exc:
                    text = self._scrub(str(exc))
                    if not exc.permanent:
                        log.info(
                            "Сообщение %s по заданию %s задержано: %s", item.kind, item.job_id, text
                        )
                        return
                    log.warning(
                        "Сообщение %s по заданию %s отвергнуто: %s", item.kind, item.job_id, text
                    )
                    if denied_as_final(exc):
                        self._on_closed_on_hub(item.job_id)
                self._store.outbox.items.pop(0)
                self._store.save_outbox()

    async def poll_once(self, handle_message: Callable[[Message], Awaitable[None]]) -> None:
        messages, cursor = await self._hub.poll(self._store.state.cursor)
        for message in messages:
            await handle_message(message)
        if cursor != self._store.state.cursor:
            self._store.save(cursor=cursor)

    def steps_trace(self, root: Path) -> StepTrace:
        return StepTrace(root / STEPS_FILE, scrub=self._scrub)

    async def upload_steps(self, job_id: str, root: Path) -> None:
        try:
            data = self.steps_trace(root).tail(protocol.STEPS_MAX_BYTES)
            if data:
                await self._hub.upload_log(job_id, protocol.LOG_FILE_STEPS, data)
        except (HubRequestError, OSError) as exc:
            log.warning("Журнал шагов задания %s не выгружен: %s", job_id, self._scrub(str(exc)))
