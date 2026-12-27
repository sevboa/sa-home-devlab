from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from typing import Any, TypeVar

from sa_home_devlab import protocol
from sa_home_devlab.agent.dialog import Dialog
from sa_home_devlab.agent.loop_state import AgentResult, AgentStatus, Crane
from sa_home_devlab.agent.notes import AgentNotes
from sa_home_devlab.agent.sandbox import ManagedSandbox
from sa_home_devlab.agent.spend import JobSpend
from sa_home_devlab.executor.agent_hub_link import AgentHubLink
from sa_home_devlab.executor.agent_state import (
    DIALOG_FILE,
    AgentStateStore,
    JobRun,
    ParkedEntry,
)
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.hub import HubRequestError
from sa_home_devlab.executor.state_io import save_model
from sa_home_devlab.git_mirror import GitError
from sa_home_devlab.wire import Job

log = logging.getLogger(__name__)

T = TypeVar("T")

SANDBOX_STOP_TIMEOUT_S = 120.0
ABANDON_ATTEMPTS = 3
SPEND_CRANES = (Crane.COST, Crane.TOKENS)
FAILURE_PREFIX = {
    AgentStatus.MODEL_FAILED: "модель",
    AgentStatus.CONTEXT_OVERFLOW: "контекст",
    AgentStatus.STUCK: "агент застрял",
}


class JobFinisher:
    def __init__(
        self,
        store: AgentStateStore,
        busy: BusyTracker,
        link: AgentHubLink,
        parked_sandboxes: dict[str, ManagedSandbox],
        spend_of: Callable[[Job], JobSpend],
        notes_of: Callable[[str], AgentNotes],
        retry_interval_s: float,
        scrub: Callable[[str], str],
    ) -> None:
        self._store = store
        self._busy = busy
        self._link = link
        self._parked_sandboxes = parked_sandboxes
        self._spend_of = spend_of
        self._notes_of = notes_of
        self._retry_interval_s = retry_interval_s
        self._scrub = scrub

    async def conclude(self, run: JobRun, result: AgentResult) -> None:
        job = run.job
        repo = run.repo
        assert repo is not None
        spend = self._spend_of(job)
        await self._link.upload_steps(job.id, run.root)
        if result.status is AgentStatus.ASKED:
            assert result.dialog is not None
            if result.crane in SPEND_CRANES:
                spend.extend()
            if result.crane is Crane.PARK:
                await self._park_for_restart(run, result.dialog)
            else:
                usage = {**spend.take_report(), protocol.PAYLOAD_MODEL: job.model}
                await self._park(run, result.dialog, usage, result.crane)
            return
        if result.status is AgentStatus.FINISHED:
            self._notes_of(job.id).discard()
            await self.retry(lambda: repo.finish(result.summary), None)
            usage = {**spend.take_report(), protocol.PAYLOAD_MODEL: job.model}
            await self._link.send(
                job.id, protocol.MSG_DONE, {protocol.PAYLOAD_SUMMARY: result.summary, **usage}
            )
            return
        usage = {**spend.take_report(), protocol.PAYLOAD_MODEL: job.model}
        reason = f"{FAILURE_PREFIX[result.status]}: {result.reason}"
        if result.status is AgentStatus.MODEL_FAILED:
            await self.retry(lambda: repo.flush(), None)
            await self._link.send(
                job.id, protocol.MSG_REQUEUE, {protocol.PAYLOAD_TEXT: reason, **usage}
            )
            return
        await self.abandon(run, reason)
        await self._link.send(job.id, protocol.MSG_FAILED, {protocol.PAYLOAD_TEXT: reason, **usage})

    async def _stop_parked_sandbox(self, run: JobRun) -> None:
        assert run.sandbox is not None
        try:
            await asyncio.wait_for(run.sandbox.stop(), SANDBOX_STOP_TIMEOUT_S)
        except TimeoutError:
            log.warning("Остановка песочницы задания %s не уложилась в предел", run.job.id)
        except Exception as exc:
            log.warning("Контейнер задания %s не остановлен: %s", run.job.id, self._scrub(str(exc)))

    async def _park(
        self, run: JobRun, dialog: Dialog, usage: dict[str, Any], result_crane: Crane | None = None
    ) -> None:
        job = run.job
        assert run.repo is not None and run.sandbox is not None
        save_model(dialog, run.root / DIALOG_FILE)
        await self._stop_parked_sandbox(run)
        await self.retry(run.repo.flush, None)
        self._parked_sandboxes[job.id] = run.sandbox
        run.parked = True
        self._busy.waiting_owner(job.id)
        asked_at = self._busy.waiting_since()[job.id]
        parked = {
            **self._store.state.parked,
            job.id: ParkedEntry(job=asdict(job), asked_at=asked_at),
        }
        self._store.save(job=None, parked=parked)
        crane_payload = {protocol.PAYLOAD_CRANE: True} if result_crane else {}
        await self._link.send(
            job.id,
            protocol.MSG_QUESTION,
            {protocol.PAYLOAD_TEXT: dialog.question, **usage, **crane_payload},
        )

    async def _park_for_restart(self, run: JobRun, dialog: Dialog) -> None:
        job = run.job
        repo = run.repo
        assert repo is not None and run.sandbox is not None
        save_model(dialog, run.root / DIALOG_FILE)
        await self._stop_parked_sandbox(run)
        await self.retry(lambda: repo.milestone("парковка перед рестартом"), None)
        self._parked_sandboxes[job.id] = run.sandbox
        run.parked = True
        parked = {
            **self._store.state.parked,
            job.id: ParkedEntry(job=asdict(job), answered=True, parked_for_restart=True),
        }
        self._store.save(job=None, parked=parked)
        self._busy.finished(job.id)

    async def fail_or_stop(self, run: JobRun, kind: str, text: str) -> None:
        await self._link.upload_steps(run.job.id, run.root)
        await self.abandon(run, text)
        payload = {protocol.PAYLOAD_TEXT: text} if kind == protocol.MSG_FAILED else {}
        payload.update(self._spend_of(run.job).take_report())
        await self._link.send(run.job.id, kind, payload)

    async def abandon(self, run: JobRun, reason: str) -> None:
        repo = run.repo
        if repo is None:
            return
        try:
            await self.retry(lambda: repo.abandon(reason), ABANDON_ATTEMPTS)
        except (GitError, HubRequestError, OSError) as exc:
            log.warning("wip задания %s не закрыта: %s", run.job.id, self._scrub(str(exc)))

    async def retry(self, operation: Callable[[], Awaitable[T]], attempts: int | None) -> T:
        tried = 0
        while True:
            tried += 1
            try:
                return await operation()
            except (GitError, HubRequestError, OSError) as exc:
                if attempts is not None and tried >= attempts:
                    raise
                log.warning(
                    "Повтор через %g с: %s", self._retry_interval_s, self._scrub(str(exc))
                )
            await asyncio.sleep(self._retry_interval_s)

    async def suspend(self, run: JobRun) -> None:
        if run.repo is not None:
            with contextlib.suppress(Exception):
                await run.repo.flush()

    async def release(self, run: JobRun) -> None:
        if run.repo is not None:
            await asyncio.shield(run.repo.aclose())
        if run.sandbox is not None and not run.parked:
            await asyncio.shield(run.sandbox.aclose())
