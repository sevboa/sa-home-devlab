from __future__ import annotations

import asyncio
import logging
import re
import shlex
import shutil
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from sa_home_devlab import protocol
from sa_home_devlab.executor import report as reporting
from sa_home_devlab.executor.ask import ASK_FIELDS_PARAM, AskAnswerer
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.flaky import JUNIT_FLAG, PYTEST_WORD, MergedRun, merge, rerun_plan
from sa_home_devlab.executor.hub import ExecutorHub, HubRequestError
from sa_home_devlab.executor.mirror import (
    ProjectMirror,
    check_project_name,
    remote_url,
)
from sa_home_devlab.executor.park import ParkMode
from sa_home_devlab.executor.runner import JUNIT_FILE, RunRequest, RunResult, TestRunner
from sa_home_devlab.executor.spec import SPEC_FILE, TestSection, load_project_spec
from sa_home_devlab.executor.state_io import load_model, save_model
from sa_home_devlab.wire import Job

log = logging.getLogger(__name__)

TIMEOUT_EXIT_CODE = 124
STATE_FILE = "state.json"
MIRRORS_DIR = "mirrors"
JOBS_DIR = "jobs"
FAILED_TEXT_CHARS = 1000
DENIED_STATUS_RE = re.compile(r"переход (\w+) → |в статусе (\w+) невозможен")
ORPHAN_FAILED_TEXT = "исполнитель перезапущен во время прогона"


def denied_as_final(exc: HubRequestError) -> bool:
    status = exc.denied_status
    if status is None:
        match = DENIED_STATUS_RE.search(str(exc))
        if match:
            status = match.group(1) or match.group(2)
    return status in protocol.TERMINAL_STATUSES


class ExecutorState(BaseModel):
    cursor: int = 0
    current: str | None = None
    project: str | None = None
    ref: str | None = None
    pending_failed: str | None = None


@dataclass(frozen=True)
class WorkerSettings:
    hub_url: str
    token: str
    work_dir: Path
    poll_interval_s: float
    heartbeat_interval_s: float
    specs_dir: Path | None = None
    park: ParkMode = field(default_factory=ParkMode)
    ask_runner: AskAnswerer | None = None


def heartbeat_body(
    jobs: Sequence[str],
    progress: Mapping[str, int] | None = None,
    live: Mapping[str, Mapping[str, Any]] | None = None,
    models: Sequence[Mapping[str, Any]] | None = None,
    limits: Mapping[str, Mapping[str, Any]] | None = None,
    held: Collection[str] | None = None,
) -> dict:
    body: dict = {protocol.FIELD_BUSY: bool(jobs), protocol.FIELD_JOBS: list(jobs)}
    if progress:
        body[protocol.FIELD_PROGRESS] = dict(progress)
    if live:
        body[protocol.FIELD_LIVE] = {job_id: dict(entry) for job_id, entry in live.items()}
    if models:
        body[protocol.FIELD_MODELS] = [dict(entry) for entry in models]
    if limits:
        body[protocol.FIELD_LIMITS] = {name: dict(entry) for name, entry in limits.items()}
    if held is not None:
        body[protocol.FIELD_HELD_JOBS] = sorted(set(held))
    return body


async def send_heartbeat(
    hub: ExecutorHub,
    busy: BusyTracker,
    jobs: Sequence[str],
    progress: Mapping[str, int] | None = None,
    live: Mapping[str, Mapping[str, Any]] | None = None,
    models: Sequence[Mapping[str, Any]] | None = None,
    limits: Mapping[str, Mapping[str, Any]] | None = None,
    held: Collection[str] | None = None,
) -> dict[str, Any]:
    reply = await hub.heartbeat(
        heartbeat_body(jobs, progress, live, models, limits, held=held)
    )
    busy.set_queued(int(reply.get(protocol.FIELD_QUEUED, 0)))
    return reply


async def forever(
    step: Callable, interval_s: float, what: str, scrub: Callable[[str], str] = str
) -> None:
    while True:
        try:
            await step()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("%s: %s", what, scrub(f"{type(exc).__name__}: {exc}"))
        await asyncio.sleep(interval_s)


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
    def held_jobs(self) -> list[str]:
        return self.jobs

    @property
    def progress(self) -> dict[str, int]:
        return {}

    @property
    def live(self) -> dict[str, dict[str, Any]]:
        return {}

    async def beat(self) -> None:
        await send_heartbeat(
            self._hub, self._busy, self.jobs, self.progress, self.live, held=self.held_jobs
        )

    async def poll_once(self) -> None:
        raise NotImplementedError

    async def claim_once(self) -> bool:
        raise NotImplementedError

    def _forever(self, step: Callable, interval_s: float, what: str):
        return forever(step, interval_s, what, self.scrub)

    async def _claim_loop(self) -> None:
        while True:
            claimed = False
            try:
                claimed = await self.claim_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.warning("Запрос задания: %s", self.scrub(f"{type(exc).__name__}: {exc}"))
            if not claimed:
                await asyncio.sleep(self._settings.poll_interval_s)

    async def run_loops(
        self, extra: Sequence[tuple[Callable, str]] = (), heartbeat: bool = True
    ) -> None:
        settings = self._settings
        tasks = [
            *(
                [
                    asyncio.create_task(
                        self._forever(self.beat, settings.heartbeat_interval_s, "Heartbeat")
                    )
                ]
                if heartbeat
                else []
            ),
            asyncio.create_task(
                self._forever(self.poll_once, settings.poll_interval_s, "Опрос хаба")
            ),
            asyncio.create_task(self._claim_loop()),
            *(
                asyncio.create_task(self._forever(step, settings.poll_interval_s, what))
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
        ask_runner: AskAnswerer | None = None,
        kinds: Sequence[str] = (protocol.JOB_KIND_TEST, protocol.JOB_KIND_ASK),
    ) -> None:
        if ask_runner is not None:
            settings = replace(settings, ask_runner=ask_runner)
        super().__init__(hub, settings, busy)
        self._runner = runner
        self._kinds = list(kinds)
        self._state_path = settings.work_dir / STATE_FILE
        self._state = load_model(ExecutorState, self._state_path)
        self._stopped: set[str] = set()
        self._asking: asyncio.Future[str] | None = None
        self._delivered = False

    @property
    def cursor(self) -> int:
        return self._state.cursor

    @property
    def held_jobs(self) -> list[str]:
        held = list(self.jobs)
        if self._state.current is not None and self._state.current not in held:
            held.append(self._state.current)
        return held

    def _save(self, **changes: int | str | None) -> None:
        self._state = self._state.model_copy(update=changes)
        save_model(self._state, self._state_path)

    async def recover(self) -> bool:
        self._state = load_model(ExecutorState, self._state_path)
        return await self._settle_orphan()

    async def _settle_orphan(self) -> bool:
        orphan = self._state.current
        if orphan is None:
            return True
        pending = self._state.pending_failed
        if pending is not None:
            outcome, final = await self._send_orphan(orphan, [(protocol.MSG_FAILED, pending)])
        else:
            outcome, final = await self._send_orphan(
                orphan,
                [(protocol.MSG_REQUEUE, ""), (protocol.MSG_FAILED, ORPHAN_FAILED_TEXT)],
            )
        if not final:
            return False
        if outcome == protocol.MSG_FAILED:
            await self._drop_orphan_branch()
        self._save(current=None, project=None, ref=None, pending_failed=None)
        return True

    async def _send_orphan(
        self, orphan: str, attempts: list[tuple[str, str]]
    ) -> tuple[str | None, bool]:
        for kind, text in attempts:
            payload = {protocol.PAYLOAD_TEXT: text} if text else {}
            try:
                return await self._hub.post(orphan, kind, payload), True
            except HubRequestError as exc:
                log.warning(
                    "Осиротевшее задание %s: %s не принят: %s", orphan, kind, self.scrub(str(exc))
                )
                if not exc.permanent:
                    return None, False
                if denied_as_final(exc):
                    return protocol.MSG_FAILED, True
        return None, True

    async def _drop_orphan_branch(self) -> None:
        project, ref = self._state.project, self._state.ref
        if not project or not ref:
            return
        try:
            mirror = self._mirror(project)
        except Exception as exc:  # noqa: BLE001
            log.warning("Ветка %s осиротевшего задания не удалена: %s", ref, self.scrub(str(exc)))
            return
        await self._drop_branch(mirror, ref)

    async def poll_once(self) -> None:
        messages, cursor = await self._hub.poll(self._state.cursor)
        for message in messages:
            if message.kind == protocol.MSG_STOP and message.job_id == self._current:
                self._stopped.add(message.job_id)
                if self._asking is not None:
                    self._asking.cancel()
                    continue
                await self._runner.cancel(message.job_id)
        if cursor != self._state.cursor:
            self._save(cursor=cursor)

    async def claim_once(self) -> bool:
        if self._settings.park.active:
            return False
        if self._state.current is not None and not await self._settle_orphan():
            return False
        job = await self._hub.claim(self._kinds)
        if job is None:
            return False
        await self.handle(job)
        return True

    async def handle(self, job: Job) -> None:
        self._current = job.id
        self._busy.started(job.id)
        ref = str(job.params.get(protocol.FIELD_REF, ""))
        self._save(current=job.id, project=job.project, ref=ref)
        workdir = self._settings.work_dir / JOBS_DIR / job.id
        mirror: ProjectMirror | None = None
        self._delivered = False
        try:
            try:
                if job.kind == protocol.JOB_KIND_ASK:
                    await self._answer(job)
                else:
                    mirror = self._mirror(job.project)
                    await self._run_job(job, ref, mirror, workdir)
                self._delivered = True
            except Exception as exc:  # noqa: BLE001
                text = self.scrub(f"{type(exc).__name__}: {exc}")[:FAILED_TEXT_CHARS]
                log.warning("Задание %s не выполнено: %s", job.id, text)
                self._delivered = await self._post_quietly(
                    job.id, protocol.MSG_FAILED, {protocol.PAYLOAD_TEXT: text}
                )
                if not self._delivered:
                    self._save(pending_failed=text)
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
            if self._delivered:
                await self._drop_branch(mirror, ref)
        except asyncio.CancelledError:
            if self._delivered:
                await self._drop_branch(mirror, ref)
            raise
        finally:
            self._stopped.discard(job.id)
            self._current = None
            self._busy.finished(job.id)
            if self._delivered:
                self._save(current=None, project=None, ref=None, pending_failed=None)

    def _ask_fields(self, job: Job) -> dict[str, str]:
        fields = job.params.get(ASK_FIELDS_PARAM)
        return dict(fields) if isinstance(fields, dict) else {}

    async def _answer(self, job: Job) -> None:
        runner = self._settings.ask_runner
        assert runner is not None
        asking = asyncio.ensure_future(runner.complete(job, self._ask_fields(job)))
        self._asking = asking
        try:
            await asyncio.wait({asking})
        finally:
            self._asking = None
            asking.cancel()
        if job.id in self._stopped:
            await self._hub.post(job.id, protocol.MSG_STOPPED, {})
            return
        await self._hub.post(job.id, protocol.MSG_DONE, {protocol.PAYLOAD_TEXT: asking.result()})

    async def _drop_branch(self, mirror: ProjectMirror | None, ref: str) -> None:
        if mirror is None or not ref.startswith(protocol.TEST_BRANCH_PREFIX):
            return
        try:
            await mirror.delete_branch(ref)
        except Exception as exc:  # noqa: BLE001
            log.warning("Ветка %s на хабе не удалена: %s", ref, self.scrub(str(exc)))

    def _mirror(self, project: str) -> ProjectMirror:
        name = check_project_name(project)
        git_dir = self._settings.work_dir / MIRRORS_DIR / f"{name}{protocol.GIT_REPO_SUFFIX}"
        return ProjectMirror(
            git_dir, remote_url(self._settings.hub_url, name), self._settings.token
        )

    async def _run_job(self, job: Job, ref: str, mirror: ProjectMirror, workdir: Path) -> None:
        await mirror.fetch()
        sha = await mirror.resolve(ref)
        project, _ = await load_project_spec(
            self._settings.specs_dir, job.project, lambda: mirror.read_file(sha, SPEC_FILE)
        )
        spec = project.test
        cmd = str(job.params.get(protocol.FIELD_CMD, "")).strip() or spec.cmd.strip()
        if not cmd:
            raise ValueError(f"не задана команда: ни в задании, ни в [test] cmd файла {SPEC_FILE}")
        extra = list(job.params.get(protocol.FIELD_ARGS) or spec.args)
        argv = [*shlex.split(cmd), *extra]
        if any(PYTEST_WORD in word for word in argv[:3]):
            argv.append(JUNIT_FLAG)
        await mirror.export(sha, workdir)
        if job.id in self._stopped:
            await self._hub.post(job.id, protocol.MSG_STOPPED, {})
            return
        first, first_junit, duration = await self._attempt(job, tuple(argv), workdir, spec)
        if job.id in self._stopped:
            await self._hub.post(job.id, protocol.MSG_STOPPED, {})
            return
        plan = rerun_plan(argv, first, first_junit)
        rerun, rerun_junit, rerun_ids = None, None, ()
        if plan is not None:
            rerun_ids = plan.ids
            (workdir / JUNIT_FILE).unlink(missing_ok=True)
            try:
                rerun, rerun_junit, rerun_duration = await self._attempt(
                    job, plan.argv, workdir, spec
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("Перезапуск %s сорвался: %s", job.id, self.scrub(str(exc)))
            else:
                duration += rerun_duration
        if job.id in self._stopped:
            await self._hub.post(job.id, protocol.MSG_STOPPED, {})
            return
        run = merge(first, first_junit, rerun, rerun_junit, rerun_ids)
        delivery = asyncio.ensure_future(
            self._deliver(job, run, duration, spec.timeout_s)
        )
        try:
            await asyncio.shield(delivery)
        except asyncio.CancelledError:
            await asyncio.wait({delivery})
            failure = None if delivery.cancelled() else delivery.exception()
            if failure is not None:
                log.warning(
                    "Результат %s при отмене не доставлен: %s", job.id, self.scrub(str(failure))
                )
            elif not delivery.cancelled():
                self._delivered = True
            raise

    async def _attempt(
        self, job: Job, run_argv: tuple[str, ...], workdir: Path, spec: TestSection
    ) -> tuple[RunResult, bytes | None, float]:
        started = time.monotonic()
        result = await self._runner.run(
            RunRequest(
                job_id=job.id,
                argv=run_argv,
                workdir=workdir,
                timeout_s=spec.timeout_s,
                image=spec.image,
                setup=tuple(spec.setup),
                setup_files=tuple(spec.setup_files),
                env=tuple(spec.env.items()),
            )
        )
        junit_path = workdir / JUNIT_FILE
        junit = junit_path.read_bytes() if junit_path.is_file() else None
        return result, junit, time.monotonic() - started

    async def _deliver(self, job: Job, run: MergedRun, duration: float, timeout_s: float) -> None:
        junit = run.first_junit
        output = run.output[-protocol.LOG_MAX_BYTES :]
        await self._hub.upload_log(job.id, protocol.LOG_FILE_OUTPUT, output)
        if junit is not None:
            await self._hub.upload_log(
                job.id, protocol.LOG_FILE_JUNIT, junit[-protocol.LOG_MAX_BYTES :]
            )
        tail = reporting.tail_of(run.output)
        exit_code = run.exit_code
        if run.timed_out:
            exit_code = TIMEOUT_EXIT_CODE
            tail = f"[таймаут {timeout_s:g} с]\n{tail}"
        await self._hub.post(
            job.id,
            protocol.MSG_TEST_DONE,
            {
                protocol.PAYLOAD_EXIT_CODE: exit_code,
                protocol.PAYLOAD_DURATION_S: round(duration, 3),
                protocol.PAYLOAD_SUMMARY: run.summary,
                protocol.PAYLOAD_FAILURES: run.failures,
                protocol.PAYLOAD_FLAKY: run.flaky,
                protocol.PAYLOAD_TAIL: tail,
            },
        )

    async def _post_quietly(self, job_id: str, kind: str, payload: dict) -> bool:
        try:
            await self._hub.post(job_id, kind, payload)
        except HubRequestError as exc:
            log.warning(
                "Сообщение %s по заданию %s не доставлено: %s", kind, job_id, self.scrub(str(exc))
            )
            return False
        return True

    async def run(self, heartbeat: bool = True) -> None:
        await self.recover()
        await self.run_loops(heartbeat=heartbeat)
