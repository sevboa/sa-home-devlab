from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Protocol

from sa_home_devlab import protocol
from sa_home_devlab.hub import limit_watch
from sa_home_devlab.hub.watch import HubWatch

log = logging.getLogger(__name__)

STATUS_HEADS = {
    protocol.STATUS_WAITING_OWNER: "вопрос",
    protocol.STATUS_FAILED: "упало",
    protocol.STATUS_STOPPED: "остановлено",
    protocol.STATUS_DONE: "готово",
}


class ChatSender(Protocol):
    async def send(self, chat_id: str, event_id: str, text: str) -> bool: ...


class HubWatchPush:
    def __init__(self, watch: HubWatch, sender: ChatSender) -> None:
        self._watch = watch
        self._sender = sender

    async def on_job(self, job_id: str, status: str, reason: str) -> None:
        head = STATUS_HEADS.get(status)
        if head is None:
            return
        note = reason.strip()
        message = f"{head} — {note}" if note else head
        await self._announce(job_id, f"job:{job_id}:{status}", message)

    async def on_limit_warning(
        self, job_id: str, message_no: int, resource: str, used: int, maximum: int
    ) -> None:
        text = limit_watch.bus_text(resource, used, maximum)
        epic_id = await self._watch.epic_of_job(job_id)
        await self._notify(
            [row["chat_id"] for row in await self._watch.watchers(job_id, epic_id)],
            f"limit:{job_id}:{message_no}",
            f"[devlab] {job_id}: близко к лимиту — {text}",
        )

    async def on_review(self, job_id: str, verdict: str) -> None:
        await self._announce(job_id, f"review:{job_id}:{verdict}", f"ревью — {verdict}")

    async def on_epic_done(self, epic_id: str) -> None:
        await self._notify(
            await self._watch.epic_watchers(epic_id),
            f"epic:{epic_id}:done",
            f"[devlab] {epic_id}: эпик готов",
        )

    async def _announce(self, job_id: str, event_id: str, message: str) -> None:
        epic_id = await self._watch.epic_of_job(job_id)
        await self._notify(
            [row["chat_id"] for row in await self._watch.watchers(job_id, epic_id)],
            event_id,
            f"[devlab] {job_id}: {message}",
        )

    async def _notify(self, chat_ids: Sequence[str], event_id: str, text: str) -> None:
        for chat_id in chat_ids:
            try:
                if not await self._sender.send(chat_id, event_id, text):
                    log.warning("Сообщение %s в чат %s не доставлено", event_id, chat_id)
            except Exception:
                log.exception("Сообщение %s в чат %s не отправлено", event_id, chat_id)
