from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.bot.hub_call import call_hub
from sa_home_devlab.bot.notify import CURSOR_KEY, compose_text, notice_keyboard, wants_notice

log = logging.getLogger(__name__)

POLL_S = 30


class DevlabNotifier:
    def __init__(
        self,
        *,
        ctx: Any,
        owner_ids: list[int],
    ) -> None:
        self._ctx = ctx
        self._owner_ids = owner_ids
        self._task: asyncio.Task[None] | None = None
        self._kick = asyncio.Event()

    def kick(self) -> None:
        self._kick.set()

    async def start(self) -> None:
        self._task = asyncio.create_task(self._run(), name="devlab-notifier")

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await self._task
        self._task = None

    async def _run(self) -> None:
        while True:
            try:
                await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("devlab_notify: ошибка в проходе")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._kick.wait(), POLL_S)
            self._kick.clear()

    async def tick(self) -> int:
        raw = await self._ctx.app_state.get(CURSOR_KEY)
        reply = await call_hub(self._ctx, protocol.ACTION_OWNER_INBOX, {protocol.FIELD_SINCE: int(raw) if raw is not None else -1})
        if raw is None:
            await self._ctx.app_state.set(CURSOR_KEY, str(reply[protocol.FIELD_CURSOR]))
            return 0
        sent = 0
        cursor = int(raw) if raw is not None else -1
        max_chars = getattr(self._ctx.sections.get("devlab_notify"), "facts_max_chars", 1500)
        for message in reply[protocol.FIELD_MESSAGES]:
            seq = message[protocol.FIELD_SEQ]
            if seq > cursor and wants_notice(message):
                text = compose_text(message, max_chars)
                await self._send(text, message)
                sent += 1
            await self._ctx.app_state.set(CURSOR_KEY, str(seq))
        return sent

    async def _send(self, text: str, message: dict[str, Any]) -> None:
        seq = message[protocol.FIELD_SEQ]
        job = message.get(protocol.FIELD_JOB) or {}
        job_id = str(job.get(protocol.FIELD_ID, ""))
        payload = message.get(protocol.FIELD_PAYLOAD) or {}
        epic_id = str(payload.get(protocol.PARAM_EPIC) or "")
        keyboard = notice_keyboard(message[protocol.FIELD_KIND], job_id, epic_id)
        for owner_id in self._owner_ids:
            await self._ctx.notifier.send_direct(
                owner_id,
                text,
                reply_markup=keyboard,
                dedup_key=f"devlab:{seq}",
            )
