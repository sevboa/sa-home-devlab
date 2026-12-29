from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sa_home_node.db import Database

from sa_home_devlab import protocol
from sa_home_devlab.hub.queue_rows import load_job
from sa_home_devlab.hub.watch import HubWatch
from sa_home_devlab.hub.watch_push import ChatSender, HubWatchPush
from sa_home_devlab.wire import Job

log = logging.getLogger(__name__)


class QueueEvents:
    def __init__(
        self,
        db: Database,
        emitter: Callable[[str, dict[str, Any]], Awaitable[None]] | None,
    ) -> None:
        self.observers: list[Callable[[str], Awaitable[None]]] = []
        self.chat_sender: HubWatchPush | None = None
        self._db = db
        self._emitter = emitter
        self._finish_events: dict[str, asyncio.Event] = {}

    def attach_chat_sender(self, sender: ChatSender) -> None:
        self.chat_sender = HubWatchPush(HubWatch(self._db), sender)

    async def push_watch(self, job_id: str, status: str, reason: str) -> None:
        if self.chat_sender is None:
            return
        try:
            await self.chat_sender.on_job(job_id, status, reason)
        except Exception:
            log.exception("Статус %s задания %s не дошёл до чатов", status, job_id)

    async def push_limit_warning(
        self, job_id: str, message_no: int, resource: str, used: int, maximum: int
    ) -> None:
        if self.chat_sender is None:
            return
        try:
            await self.chat_sender.on_limit_warning(job_id, message_no, resource, used, maximum)
        except Exception:
            log.exception("Предупреждение о лимите %s задания %s не дошло до чатов", resource, job_id)

    async def push_review(self, job_id: str, verdict: str) -> None:
        if self.chat_sender is None:
            return
        try:
            await self.chat_sender.on_review(job_id, verdict)
        except Exception:
            log.exception("Ревью %s задания %s не дошло до чатов", verdict, job_id)

    async def wait_terminal(self, job_id: str, timeout: float) -> Job:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            event = self._finish_events.setdefault(job_id, asyncio.Event())
            job = await load_job(self._db.conn, job_id)
            remaining = deadline - loop.time()
            if job.status in protocol.TERMINAL_STATUSES or remaining <= 0:
                return job
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(event.wait(), remaining)

    def wake_waiters(self, job_id: str) -> None:
        event = self._finish_events.pop(job_id, None)
        if event is not None:
            event.set()

    async def observe(self, job_id: str) -> None:
        for observer in self.observers:
            try:
                await observer(job_id)
            except Exception:
                log.exception("Наблюдатель задания %s упал", job_id)

    async def emit_job(self, job: Job, kind: str, text: str = "") -> None:
        if self._emitter is None:
            return
        epic = ""
        if job.id:
            cur = await self._db.conn.execute(
                "SELECT epic_id FROM epic_tasks WHERE job_id = ? LIMIT 1", (job.id,)
            )
            row = await cur.fetchone()
            if row:
                epic = row["epic_id"]
        session = job.params.get(protocol.PARAM_SESSION, "")
        low_kinds = {
            protocol.MSG_QUESTION,
            protocol.MSG_STALLED,
            protocol.MSG_LIMIT_WARNING,
            protocol.MSG_EXECUTOR_OFFLINE,
            protocol.MSG_EPIC_WAITING,
            protocol.MSG_FAILED,
            protocol.MSG_STOPPED,
        }
        level = protocol.LEVEL_HIGH
        if kind in low_kinds or kind == protocol.MSG_DONE and not epic:
            level = protocol.LEVEL_LOW
        elif kind == protocol.MSG_DONE and epic:
            cur = await self._db.conn.execute(
                "SELECT idx FROM epic_tasks WHERE epic_id = ? AND outcome = ?"
                " ORDER BY idx DESC LIMIT 1",
                (epic, "done"),
            )
            last_done = await cur.fetchone()
            cur = await self._db.conn.execute(
                "SELECT idx FROM epic_tasks WHERE epic_id = ? ORDER BY idx DESC LIMIT 1",
                (epic,),
            )
            last_task = await cur.fetchone()
            if last_done and last_task and last_done["idx"] == last_task["idx"]:
                level = protocol.LEVEL_LOW
        await self._emitter(protocol.EVENT_DEVLAB_JOB, {
            "job_id": job.id,
            "kind": kind,
            "project": job.project,
            "epic": epic,
            "profile": job.params.get(protocol.PARAM_PROFILE, ""),
            "text": text[:300],
            "session": session,
            "level": level,
        })
