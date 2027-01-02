from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.agent.adapters import AdapterChat
from sa_home_devlab.agent.dialog import Dialog
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import AgentLoop
from sa_home_devlab.agent.loop_state import AgentLimits, AgentResult
from sa_home_devlab.agent.model import ModelFactory
from sa_home_devlab.agent.notes import NOTES_SUFFIX, AgentNotes, prune_notes
from sa_home_devlab.agent.paths import tracked_but_closed
from sa_home_devlab.agent.prompt import build_system, build_task, prompt_language
from sa_home_devlab.agent.remote import REMOTE_R1
from sa_home_devlab.agent.repo import PUSH_INTERVAL_S
from sa_home_devlab.agent.resources import resources_text
from sa_home_devlab.agent.sandbox import ManagedSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.spend import MeteredChat
from sa_home_devlab.agent.task_code import task_code_section
from sa_home_devlab.agent.task_paths import draft_path, free_read_paths
from sa_home_devlab.agent.tools import ToolBox, read_max_lines
from sa_home_devlab.config import DevlabProfileConfig
from sa_home_devlab.executor import agent_job_setup as job_setup
from sa_home_devlab.executor.agent_finish import ABANDON_ATTEMPTS, JobFinisher
from sa_home_devlab.executor.agent_hub_link import AgentHubLink
from sa_home_devlab.executor.agent_sandbox import SandboxFactory, SandboxRequest
from sa_home_devlab.executor.agent_state import (
    BASE_DIR,
    DIALOG_FILE,
    AgentStateStore,
    JobRun,
    OutboxItem,
    SlotRegistry,
    SpendBook,
)
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.external_runtime import ExternalRuntime
from sa_home_devlab.executor.hub import ExecutorHub, HubRequestError
from sa_home_devlab.executor.routing import MODELS_ANY, Catalog, resolve_passport
from sa_home_devlab.executor.spec import SPEC_FILE, load_project_spec
from sa_home_devlab.executor.state_io import load_model, save_model
from sa_home_devlab.executor.worker import WorkerLoops, WorkerSettings
from sa_home_devlab.git_mirror import GitError
from sa_home_devlab.wire import Job, Message

log = logging.getLogger(__name__)

NOTES_DIR = "agent-notes"
NOTES_KEEP_S = 14 * 86400.0
RETRY_INTERVAL_S = 5.0
STEPS_UPLOAD_INTERVAL_S = 60.0
FAILED_TEXT_CHARS = 1000
STOPPED_REASON = "остановлено владельцем"
CLOSED_TRACKED_SHOWN = 5
CLOSED_TRACKED_WARNING = (
    "secret_paths закрывает {count} файлов, отслеживаемых в git базы (агент их не видит, "
    "тесты в песочнице могут падать): {paths}"
)
LOST_DIALOG_REASON = "диалог агента потерян, ответ владельца некуда вернуть"


@dataclass(frozen=True)
class AgentSettings(WorkerSettings):
    limits: AgentLimits = AgentLimits()
    profiles: dict[str, DevlabProfileConfig] = field(default_factory=dict)
    push_interval_s: float = PUSH_INTERVAL_S
    retry_interval_s: float = RETRY_INTERVAL_S
    steps_upload_interval_s: float = STEPS_UPLOAD_INTERVAL_S
    slots: SlotRegistry = field(default_factory=SlotRegistry)
    models_kind: str = MODELS_ANY
    external_runtime: ExternalRuntime | None = None


class AgentWorker(WorkerLoops):
    def __init__(
        self,
        hub: ExecutorHub,
        models: ModelFactory,
        sandboxes: SandboxFactory,
        settings: AgentSettings,
        catalog: Catalog,
        busy: BusyTracker | None = None,
    ) -> None:
        super().__init__(hub, settings, busy)
        self._settings: AgentSettings = settings
        self._models = models
        self._sandboxes = sandboxes
        self._catalog = catalog
        prune_notes(settings.work_dir / NOTES_DIR, NOTES_KEEP_S)
        self._store = AgentStateStore(settings.work_dir)
        self._spend_book = SpendBook(self._store)
        self._resume = Job(**self._store.state.job) if self._store.state.job else None
        self._current = self._resume.id if self._resume else None
        self._busy.outbox_size = lambda: len(self._store.outbox.items)
        self._busy.restore(
            {
                key: entry.asked_at
                for key, entry in self._store.state.parked.items()
                if not entry.answered and not entry.released
            }
        )
        for key, entry in self._store.state.parked.items():
            if entry.answered and not entry.parked_for_restart:
                self._busy.started(key)
        if self._resume:
            self._busy.started(self._resume.id)
        self._task: asyncio.Task[None] | None = None
        self._stopped: set[str] = set()
        self._parked_sandboxes: dict[str, ManagedSandbox] = {}
        self._link = AgentHubLink(hub, self._store, self.scrub, self._cancel_closed_job)
        self._finisher = JobFinisher(
            self._store,
            self._busy,
            self._link,
            self._parked_sandboxes,
            self._spend_book.spend_of,
            self._notes_of,
            settings.retry_interval_s,
            self.scrub,
        )

    @property
    def cursor(self) -> int:
        return self._store.state.cursor

    @property
    def held_jobs(self) -> list[str]:
        return list(
            dict.fromkeys(
                [
                    *self.jobs,
                    *self._store.state.parked,
                    *(item.job_id for item in self._store.outbox.items),
                ]
            )
        )

    @property
    def parked_jobs(self) -> list[str]:
        return list(self._store.state.parked)

    @property
    def pending_messages(self) -> list[OutboxItem]:
        return list(self._store.outbox.items)

    async def poll_once(self) -> None:
        await self._link.poll_once(self._on_message)

    def _cancel_closed_job(self, job_id: str) -> None:
        if job_id == self._current and job_id not in self._stopped:
            log.warning("Задание %s закрыто на хабе, снимаю", job_id)
            self._stopped.add(job_id)
            if self._task is not None:
                self._task.cancel()

    async def _on_message(self, message: Message) -> None:
        job_id = message.job_id
        text = message.payload.get(protocol.PAYLOAD_TEXT)
        text = text if isinstance(text, str) else ""
        if message.kind == protocol.MSG_STOP:
            if job_id == self._current:
                self._stopped.add(job_id)
                if self._task is not None:
                    self._task.cancel()
            elif job_id in self._store.state.parked:
                await self._close_parked(job_id, protocol.MSG_STOPPED, STOPPED_REASON)
        elif message.kind == protocol.MSG_ANSWER and job_id in self._store.state.parked:
            await self._accept_answer(job_id, text)
        elif message.kind == protocol.MSG_RELEASE and job_id in self._store.state.parked:
            self._release_hold(job_id)
        elif message.kind == protocol.MSG_RESUME:
            if job_id in self._store.state.parked:
                await self._forget(job_id)

    def _release_hold(self, job_id: str) -> None:
        entry = self._store.state.parked[job_id].model_copy(update={"released": True})
        self._store.save(parked={**self._store.state.parked, job_id: entry})
        self._busy.released(job_id)

    async def _accept_answer(self, job_id: str, text: str) -> None:
        path = job_setup.job_root(self._settings.work_dir, job_id) / DIALOG_FILE
        if not path.exists():
            await self._close_parked(job_id, protocol.MSG_FAILED, LOST_DIALOG_REASON)
            return
        dialog = load_model(Dialog, path)
        save_model(dialog.model_copy(update={"answer": text}), path)
        entry = self._store.state.parked[job_id].model_copy(update={"answered": True})
        self._busy.started(job_id)
        self._store.save(parked={**self._store.state.parked, job_id: entry})

    @property
    def progress(self) -> dict[str, int]:
        return self._spend_book.progress(self.jobs)

    @property
    def live(self) -> dict[str, dict[str, Any]]:
        return self._spend_book.live(self.jobs)

    async def _forget(self, job_id: str) -> None:
        self._busy.finished(job_id)
        self._spend_book.drop(job_id)
        self._store.save(parked=self._store.without_parked(job_id))
        sandbox = self._parked_sandboxes.pop(job_id, None)
        if sandbox is not None:
            with contextlib.suppress(Exception):
                await asyncio.shield(sandbox.aclose())
        shutil.rmtree(job_setup.job_root(self._settings.work_dir, job_id), ignore_errors=True)

    async def _close_parked(self, job_id: str, kind: str, text: str) -> None:
        job = Job(**self._store.state.parked[job_id].job)
        self._store.save(parked=self._store.without_parked(job_id))
        root = job_setup.job_root(self._settings.work_dir, job_id)
        mirror = job_setup.make_mirror(job, root, self._settings.hub_url, self._settings.token)
        run = JobRun(job, root, mirror)
        run.repo = job_setup.make_repo(run, self._settings.push_interval_s)
        try:
            await run.repo.open()
            await self._finisher.abandon(run, text)
        except (GitError, HubRequestError, OSError) as exc:
            log.warning("wip задания %s не закрыта: %s", job_id, self.scrub(str(exc)))
        finally:
            await run.repo.aclose()
        await self._link.upload_steps(job_id, root)
        await self._forget(job_id)
        payload = {protocol.PAYLOAD_TEXT: text} if kind == protocol.MSG_FAILED else {}
        await self._link.send(job_id, kind, payload)

    async def claim_once(self) -> bool:
        if self._settings.park.active:
            return False
        resumed, self._resume = self._resume, None
        if resumed is None:
            ready = next(
                (
                    key
                    for key, entry in self._store.state.parked.items()
                    if entry.answered or entry.parked_for_restart
                ),
                None,
            )
            if ready is not None:
                resumed = Job(**self._store.state.parked[ready].job)
        available: list[str] = []
        if resumed is None:
            try:
                available = await self._catalog.names(self._settings.models_kind)
            except HubRequestError as exc:
                log.info("Каталог моделей недоступен: %s", self.scrub(str(exc)))
                return False
        if resumed is not None:
            self._settings.slots.occupy(resumed.base_branch)
            job = resumed
        else:
            job = await self._settings.slots.claim(
                lambda busy: self._hub.claim([protocol.JOB_KIND_AGENT], available, busy)
            )
        if job is None:
            return False
        await self.handle(job, resumed=resumed is not None)
        return True

    async def handle(self, job: Job, resumed: bool = False) -> None:
        self._current = job.id
        self._store.save(job=asdict(job), parked=self._store.without_parked(job.id))
        root = job_setup.job_root(self._settings.work_dir, job.id)
        if not resumed:
            await self._forget(job.id)
        self._busy.started(job.id)
        await self._link.send(job.id, protocol.MSG_STARTED, {protocol.PAYLOAD_MODEL: job.model})
        try:
            if job.id in self._stopped:
                await self._link.send(job.id, protocol.MSG_STOPPED, {})
            else:
                self._task = asyncio.create_task(self._work(job, root))
                try:
                    await self._task
                finally:
                    self._task = None
        finally:
            self._settings.slots.release(job.base_branch)
        if job.id not in self._store.state.parked:
            self._busy.finished(job.id)
            shutil.rmtree(root, ignore_errors=True)
            self._spend_book.drop(job.id)
        self._stopped.discard(job.id)
        self._current = None
        self._store.save(job=None)

    async def _work(self, job: Job, root: Path) -> None:
        mirror = job_setup.make_mirror(job, root, self._settings.hub_url, self._settings.token)
        run = JobRun(job, root, mirror)
        try:
            result = await self._execute(run)
            await self._finisher.conclude(run, result)
        except asyncio.CancelledError:
            if job.id not in self._stopped:
                await asyncio.shield(self._finisher.suspend(run))
                raise
            await self._finisher.fail_or_stop(run, protocol.MSG_STOPPED, STOPPED_REASON)
        except job_setup.ModelUnavailable as exc:
            await self._finisher.fail_or_stop(run, protocol.MSG_FAILED, str(exc))
        except Exception as exc:
            text = self.scrub(f"{type(exc).__name__}: {exc}")[:FAILED_TEXT_CHARS]
            log.warning("Задание %s не выполнено: %s", job.id, text)
            await self._finisher.fail_or_stop(run, protocol.MSG_FAILED, text)
        finally:
            await self._finisher.release(run)

    async def _execute(self, run: JobRun) -> AgentResult:
        job = run.job
        repo = job_setup.make_repo(run, self._settings.push_interval_s)
        run.repo = repo
        await repo.open()
        project, external = await load_project_spec(
            self._settings.specs_dir,
            job.project,
            lambda: run.mirror.read_file(repo.base, SPEC_FILE),
        )
        spec = AgentSpec.from_project(project)
        profile_name, profile = job_setup.profile_of(self._settings.profiles, job)
        checked_entries = await job_setup.check_model(
            self._catalog, job, project, code_mode=bool(profile and profile.code_mode)
        )
        passport = resolve_passport(checked_entries)
        adapter_name = job_setup.effective_call_adapter(profile, passport)
        adapter = job_setup.resolve_adapter(job.model, adapter_name)
        if profile is not None:
            spec = replace(
                spec,
                write_prefixes=tuple(profile.write_prefixes),
                allow_no_changes=profile.allow_no_changes,
                allow_ask_owner=profile.allow_ask_owner,
                expect_red=profile.expect_red,
                write_new_only=profile.write_new_only,
                plan_check=profile.plan_check,
                draft_after_reads=profile.draft_after_reads,
                require_verdict=profile.require_verdict,
                required_text=tuple(profile.required_text),
                code_mode=profile.code_mode,
                prompt_lang=profile.prompt_lang,
                prompt_style=profile.prompt_style,
                remote_style=REMOTE_R1 if passport.use_prompt_style else profile.remote_style,
            )
        spec = replace(
            spec,
            prompt_set=passport.prompt_set,
            include_setting=passport.include_setting,
            use_prompt_style=passport.use_prompt_style,
            call_adapter=adapter.name,
            locked_paths=tuple(job.params.get(protocol.PARAM_EPIC_LOCKED) or ()),
            answers_question=protocol.PARAM_ARCHITECT_ANSWERS in job.params,
            skip_tests=tuple(job.params.get(protocol.PARAM_EPIC_SKIP_TESTS) or ()),
            free_reads=tuple(sorted(free_read_paths(job.task))),
            draft_path=draft_path(job.task, spec.write_prefixes),
        )
        role_text = job_setup.role_text(profile_name, profile)
        intro_text, reminder_text = job_setup.code_mode_overrides(profile_name, profile)
        await self._warn_closed_tracked(run, repo.base, spec)
        baseline = await job_setup.baseline(run, repo.base)
        base_dir = run.root / BASE_DIR
        resumed = job.id in self._parked_sandboxes or (run.root / DIALOG_FILE).exists()
        review_diff = await job_setup.prepare_review_diff(
            run, repo, base_dir, baseline, resumed=resumed
        )
        if review_diff:
            spec = replace(spec, free_reads=tuple(sorted({*spec.free_reads, review_diff})))
        held = self._parked_sandboxes.pop(job.id, None)
        sandbox = held or self._sandboxes(
            SandboxRequest(job.id, repo.workdir, project, spec, baseline, base_dir)
        )
        run.sandbox = sandbox
        await (sandbox.resume() if held else sandbox.start())
        spend = self._spend_book.spend_of(job)
        spend.switch_model(job.model)
        entries = await self._catalog.entries(job.model)
        rules = await job_setup.read_rules(
            run, project, repo.base, external, self._settings.specs_dir, passport.family
        )
        limits = job_setup.limits_for(self._settings.limits, spend, entries, profile)
        spend.set_context_limit(limits.context_tokens)
        spend.set_segment(0, limits.max_steps, limits.max_tokens)
        guard = FinishGuard(
            sandbox,
            spec,
            self._settings.slots.heavy,
            lambda active: self._spend_book.set_phase(
                job.id, protocol.PHASE_FINISH_TESTS if active else None
            ),
            task=job.task,
        )
        resources = resources_text(spec.resources, spec.prompt_lang)
        dialog = self._answered_dialog(run)
        is_external = any(e.kind == protocol.MODEL_KIND_EXTERNAL for e in checked_entries)
        uploads = asyncio.create_task(self._upload_steps_while_running(job.id, run.root))
        try:
            if is_external:
                runtime = self._settings.external_runtime
                if runtime is None:
                    raise job_setup.ModelUnavailable(
                        f"внешняя модель {job.model!r}: не настроен ExternalRuntime"
                    )
                task_text = (
                    ""
                    if dialog is not None
                    else build_task(
                        job.task,
                        await sandbox.changed_paths(),
                        await repo.milestones(),
                        job.params.get(protocol.PARAM_REMARKS, ""),
                        review_diff=review_diff,
                        task_code="",
                    )
                )
                return await runtime.run_external_job(
                    job=job,
                    profile_name=profile_name,
                    spec=spec,
                    sandbox=sandbox,
                    guard=guard,
                    limits=limits,
                    spend=spend,
                    rules=rules,
                    role_text=role_text,
                    resources=resources,
                    task_text=task_text,
                    dialog=dialog,
                    on_change=repo.on_change,
                    trace=self._link.steps_trace(run.root).record,
                    park=lambda: self._settings.park.active,
                )
            chat = self._models(
                job.model,
                job.id,
                spec.chat_style,
                reminder_text,
                lambda active: self._spend_book.set_phase(
                    job.id, protocol.PHASE_MODEL_WAIT if active else None
                ),
                spec.prompt_set,
                spec.use_prompt_style,
            )
            if spec.code_mode:
                chat = AdapterChat(chat, adapter)
            loop = AgentLoop(
                MeteredChat(chat, spend),
                ToolBox(
                    sandbox,
                    spec,
                    read_max_lines(limits.context_tokens),
                    self._notes_of(job.id),
                    limits.context_tokens,
                ),
                guard,
                limits,
                on_change=repo.on_change,
                on_step=lambda title: self._step_done(run, title),
                spend=spend.total_cost,
                tokens=spend.segment_tokens,
                trace=self._link.steps_trace(run.root).record,
                overflow_hint=job_setup.rules_hint(rules),
                on_fold=spend.note_fold,
                on_segment=spend.set_segment,
                park=lambda: self._settings.park.active,
            )
            system = build_system(
                rules,
                spec.allowed_commands,
                code_mode=spec.code_mode,
                lang=spec.prompt_lang,
                style=spec.chat_style,
                intro=intro_text,
                prompt_set=spec.prompt_set,
                include_setting=spec.include_setting,
                use_prompt_style=spec.use_prompt_style,
                call_format=adapter.format_hint(spec.prompt_lang) if spec.code_mode else "",
            )
            if role_text is not None:
                system = system + "\n\n" + role_text
            if resources:
                system = system + "\n\n" + resources
            if dialog is not None:
                return await loop.run(system, job.task, resume=dialog)
            task = build_task(
                job.task,
                await sandbox.changed_paths(),
                await repo.milestones(),
                job.params.get(protocol.PARAM_REMARKS, ""),
                review_diff=review_diff,
                task_code=await task_code_section(
                    job.task,
                    sandbox,
                    repo.workdir,
                    spec.secret_paths,
                    limits.context_tokens,
                    code_mode=spec.code_mode,
                    lang=prompt_language(spec.code_mode, spec.prompt_lang, spec.chat_style),
                ),
            )
            return await loop.run(system, task)
        finally:
            uploads.cancel()

    def _notes_of(self, job_id: str) -> AgentNotes:
        return AgentNotes(self._settings.work_dir / NOTES_DIR / f"{job_id}{NOTES_SUFFIX}")

    async def _upload_steps_while_running(self, job_id: str, root: Path) -> None:
        while True:
            await asyncio.sleep(self._settings.steps_upload_interval_s)
            await self._link.upload_steps(job_id, root)

    def _answered_dialog(self, run: JobRun) -> Dialog | None:
        path = run.root / DIALOG_FILE
        if not path.exists():
            return None
        dialog = load_model(Dialog, path)
        return dialog if dialog.answer is not None or dialog.parked else None

    async def _warn_closed_tracked(self, run: JobRun, base: str, spec: AgentSpec) -> None:
        if not spec.secret_paths or (run.root / DIALOG_FILE).exists():
            return
        closed = tracked_but_closed(await run.mirror.tracked_files(base), spec.secret_paths)
        if not closed:
            return
        shown = ", ".join(closed[:CLOSED_TRACKED_SHOWN])
        text = CLOSED_TRACKED_WARNING.format(count=len(closed), paths=shown)
        log.warning("Задание %s: %s", run.job.id, text)
        self._link.steps_trace(run.root).record({"event": "warning", "text": text})
        await self._link.send(run.job.id, protocol.MSG_STEP_DONE, {protocol.PAYLOAD_TEXT: text})

    async def _step_done(self, run: JobRun, title: str) -> None:
        repo = run.repo
        assert repo is not None
        await self._finisher.retry(lambda: repo.milestone(title), ABANDON_ATTEMPTS)
        report = self._spend_book.spend_of(run.job).take_report()
        await self._link.send(
            run.job.id, protocol.MSG_STEP_DONE, {protocol.PAYLOAD_TEXT: title, **report}
        )

    async def run(self, heartbeat: bool = True) -> None:
        await self._link.drain()
        await self.run_loops(extra=[(self._link.drain, "Исходящие сообщения")], heartbeat=heartbeat)
