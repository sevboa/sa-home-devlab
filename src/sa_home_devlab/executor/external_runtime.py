from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.agent.dialog import Dialog
from sa_home_devlab.agent.external_agy import AgyAgent, build_agy_settings
from sa_home_devlab.agent.external_contract import ExternalAgent
from sa_home_devlab.agent.external_loop import ExternalAgentLoop
from sa_home_devlab.agent.external_prompt import build_external_prompt
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop_state import AgentLimits, AgentResult, ChangeListener
from sa_home_devlab.agent.sandbox import ManagedSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.spend import JobSpend
from sa_home_devlab.agent.trace import TraceSink
from sa_home_devlab.config import DevlabConfig, DevlabExternalConfig, proxy_socket_of
from sa_home_devlab.executor.external_ledger import ExternalLedger, JobUsageRecord
from sa_home_devlab.executor.external_proxy import ExternalConnectProxy
from sa_home_devlab.executor.external_quota import (
    ExternalQuotaMonitor,
    JobQuotaTracker,
    QuotaStatus,
)
from sa_home_devlab.executor.wrapper import WrapperClient
from sa_home_devlab.wire import Job

log = logging.getLogger(__name__)

CONTAINER_WORK_DIR = "/work"
STALE_QUOTA_FACTOR = 2.0
UNPOLLED_QUOTA_REASON = "квота ещё не опрошена"
STALE_QUOTA_REASON = "данные квоты устарели"

AgentBuilder = Callable[[str, str, str, AgentSpec], ExternalAgent]


def enabled_externals(cfg: DevlabConfig) -> dict[str, DevlabExternalConfig]:
    return {alias: ext for alias, ext in cfg.external.items() if ext.enabled}


def _container_exact_paths(patterns: Sequence[str]) -> list[str]:
    result: list[str] = []
    for raw in patterns:
        cleaned = raw.strip().lstrip("/").rstrip("/")
        if not cleaned or "*" in cleaned:
            continue
        result.append(f"{CONTAINER_WORK_DIR}/{cleaned}")
    return result


class ExternalRuntime:
    def __init__(
        self,
        cfg: DevlabConfig,
        wrapper: WrapperClient,
        work_dir: Path,
        *,
        cpus: float,
        memory: str,
        clock: Callable[[], float] = time.monotonic,
        today_fn: Callable[[], str] = lambda: date.today().isoformat(),
        agent_builder: AgentBuilder | None = None,
    ) -> None:
        self._cfg = cfg
        self._wrapper = wrapper
        self._cpus = cpus
        self._memory = memory
        self._clock = clock
        self._today_fn = today_fn
        self._agent_builder = agent_builder
        self._enabled = enabled_externals(cfg)
        self._proxy = ExternalConnectProxy(
            proxy_socket_of(cfg),
            cfg.external_defaults.proxy_allow_hosts,
        )
        self._ledger = ExternalLedger(work_dir)
        self._unlocked: dict[str, str] = {}
        self._poll_locks: dict[str, asyncio.Lock] = {
            alias: asyncio.Lock() for alias in self._enabled
        }
        self._monitors: dict[str, ExternalQuotaMonitor] = {
            alias: ExternalQuotaMonitor(
                alias,
                ext_cfg,
                cfg.external_defaults,
                self._ledger,
                self._make_usage_runner(alias, ext_cfg.image),
                today_fn=today_fn,
                clock=clock,
            )
            for alias, ext_cfg in self._enabled.items()
        }

    def _make_usage_runner(self, alias: str, image: str):
        async def run_usage(argv: Sequence[str]) -> tuple[int, str, str]:
            result = await self._wrapper.cli_query(alias, image, argv)
            return result.returncode, result.stdout_text, result.stderr_text

        return run_usage

    async def start(self) -> None:
        await self._ledger.open()
        await self._proxy.start()

    async def aclose(self) -> None:
        await self._proxy.aclose()
        await self._ledger.close()

    def update_unlocked(self, unlocked: Mapping[str, str] | None) -> None:
        if isinstance(unlocked, Mapping):
            self._unlocked = {
                str(k): str(v)
                for k, v in unlocked.items()
                if isinstance(k, str) and isinstance(v, str)
            }

    async def poll_alias(self, alias: str) -> QuotaStatus | None:
        monitor = self._monitors.get(alias)
        lock = self._poll_locks.get(alias)
        if monitor is None or lock is None:
            return None
        async with lock:
            try:
                return await monitor.poll(self._unlocked)
            except Exception as exc:
                log.warning("Опрос квоты %s не удался: %s", alias, exc)
                return monitor.latest

    async def poll_all(self) -> None:
        for alias in list(self._monitors):
            await self.poll_alias(alias)

    def heartbeat_models(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        models: list[dict[str, Any]] = []
        limits: dict[str, Any] = {}
        stale_after = self._cfg.external_defaults.quota_poll_s * STALE_QUOTA_FACTOR
        now = self._clock()
        for alias in sorted(self._enabled):
            models.append(
                {
                    protocol.MODEL_NAME: alias,
                    protocol.MODEL_KIND: protocol.MODEL_KIND_EXTERNAL,
                    protocol.MODEL_REMOTE: True,
                }
            )
            status = self._monitors[alias].latest
            if status is None:
                limits[alias] = {
                    protocol.LIMIT_QUOTA_OK: False,
                    protocol.LIMIT_REASON: UNPOLLED_QUOTA_REASON,
                    protocol.LIMIT_BUCKETS: [],
                    protocol.LIMIT_DAILY_SPENT_PCT: 0.0,
                    protocol.LIMIT_DAILY_LIMIT_PCT: self._cfg.external_defaults.max_daily_weekly_pct,
                    protocol.LIMIT_DAILY_UNLOCKED: False,
                }
            elif now - status.polled_at > stale_after:
                limits[alias] = {
                    **status.to_heartbeat_limits(),
                    protocol.LIMIT_QUOTA_OK: False,
                    protocol.LIMIT_REASON: STALE_QUOTA_REASON,
                }
            else:
                limits[alias] = status.to_heartbeat_limits()
        return models, limits

    def build_agent(
        self, alias: str, job_id: str, profile: str, spec: AgentSpec
    ) -> ExternalAgent:
        if self._agent_builder is not None:
            return self._agent_builder(alias, job_id, profile, spec)
        ext_cfg = self._enabled[alias]
        cli_model = ext_cfg.model_for_profile(profile)
        deny_read = _container_exact_paths(spec.secret_paths)
        deny_write = _container_exact_paths(
            (*spec.forbidden_paths, *spec.locked_paths, *spec.secret_paths)
        )
        settings = build_agy_settings(
            deny_write_paths=deny_write,
            deny_read_paths=deny_read,
        )

        async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
            return await self._wrapper.cli_run(
                job_id, alias, ext_cfg.image, self._cpus, self._memory, argv
            )

        async def stop(sig: str) -> None:
            await self._wrapper.cli_stop(job_id, sig)

        return AgyAgent(cli_model, settings, spawn, stop)

    async def _record_usage(
        self,
        *,
        job: Job,
        profile_name: str,
        cli_model: str,
        tokens: tuple[int, int, int, int, int],
        weekly_pct: float,
        five_h_pct: float,
        duration_s: float,
        status: str,
    ) -> None:
        existing = await self._ledger.get_job(job.id)
        t_in, t_cache, t_out, t_think, t_turns = tokens
        in_tok = t_in + (existing.input_tokens if existing else 0)
        cache_tok = t_cache + (existing.cache_read_tokens if existing else 0)
        out_tok = t_out + (existing.output_tokens if existing else 0)
        think_tok = t_think + (existing.thinking_tokens if existing else 0)
        turns = t_turns + (existing.turns if existing else 0)
        total_dur = duration_s + (existing.duration_s if existing else 0.0)
        await self._ledger.record_job(
            JobUsageRecord(
                job_id=job.id,
                day=self._today_fn(),
                alias=job.model,
                cli_model=cli_model,
                profile=profile_name,
                project=job.project,
                input_tokens=in_tok,
                cache_read_tokens=cache_tok,
                output_tokens=out_tok,
                thinking_tokens=think_tok,
                weekly_pct=weekly_pct,
                five_h_pct=five_h_pct,
                turns=turns,
                duration_s=round(total_dur, 3),
                status=status,
            )
        )

    async def run_external_job(
        self,
        *,
        job: Job,
        profile_name: str,
        spec: AgentSpec,
        sandbox: ManagedSandbox,
        guard: FinishGuard,
        limits: AgentLimits,
        spend: JobSpend,
        rules: Sequence[tuple[str, str]],
        role_text: str | None,
        resources: str,
        task_text: str,
        dialog: Dialog | None,
        on_change: ChangeListener,
        trace: TraceSink,
        park: Callable[[], bool],
    ) -> AgentResult:
        alias = job.model
        ext_cfg = self._enabled.get(alias)
        monitor = self._monitors.get(alias)
        if ext_cfg is None or monitor is None:
            raise RuntimeError(f"внешний логин {alias!r} не настроен на исполнителе")
        started = self._clock()
        tracker: JobQuotaTracker | None = None
        loop: ExternalAgentLoop | None = None
        result: AgentResult | None = None
        outcome_status = "error"
        try:
            await self.poll_alias(alias)
            tracker = await monitor.start_job_tracker(job.id, extensions=spend.extensions)
            agent = self.build_agent(alias, job.id, profile_name, spec)
            # WHY: external CLI reports cumulative/cached tokens; quota tracker enforces budget instead
            ext_limits = replace(limits, max_tokens=0)
            loop = ExternalAgentLoop(
                agent,
                guard,
                ext_limits,
                on_change=on_change,
                spend=spend,
                trace=trace,
                clock=self._clock,
                park=park,
                limit_check=lambda: monitor.active_limit_check(tracker),
                delete_file=sandbox.delete_file,
                allow_ask_owner=spec.ask_owner_enabled,
                push_changes=sandbox.push_changes,
                pull_changes=sandbox.pull_changes,
                settle_changes=sandbox.settle_changes,
            )
            prompt = (
                ""
                if dialog is not None
                else build_external_prompt(
                    rules,
                    role_text,
                    task_text,
                    allow_ask_owner=spec.ask_owner_enabled,
                    resources=resources,
                )
            )
            result = await loop.run(prompt, resume=dialog)
            outcome_status = result.status.value
            return result
        except asyncio.CancelledError:
            outcome_status = "cancelled"
            raise
        finally:
            await self._cleanup_job(
                job=job,
                alias=alias,
                profile_name=profile_name,
                cli_model=ext_cfg.model_for_profile(profile_name),
                monitor=monitor,
                tracker=tracker,
                loop=loop,
                result=result,
                started=started,
                outcome_status=outcome_status,
            )

    async def _cleanup_job(
        self,
        *,
        job: Job,
        alias: str,
        profile_name: str,
        cli_model: str,
        monitor: ExternalQuotaMonitor,
        tracker: JobQuotaTracker | None,
        loop: ExternalAgentLoop | None,
        result: AgentResult | None,
        started: float,
        outcome_status: str,
    ) -> None:
        async def _finish() -> None:
            try:
                await self._wrapper.cli_stop(job.id, "TERM")
            except Exception as exc:
                log.warning("Остановка CLI %s не удалась: %s", job.id, exc)
            try:
                await self.poll_alias(alias)
            except Exception as exc:
                log.warning("Опрос квоты после %s не удался: %s", job.id, exc)
            if tracker is None:
                return
            monitor.finish_job_tracker(job.id, tracker)
            tokens = (
                (
                    result.tokens_in,
                    result.cache_read_tokens,
                    result.tokens_out,
                    result.thinking_tokens,
                    result.turns,
                )
                if result is not None
                else (loop.last_usage if loop is not None else (0, 0, 0, 0, 0))
            )
            duration_s = result.duration_s if result is not None else max(0.0, self._clock() - started)
            try:
                await self._record_usage(
                    job=job,
                    profile_name=profile_name,
                    cli_model=cli_model,
                    tokens=tokens,
                    weekly_pct=tracker.spent_weekly_pct,
                    five_h_pct=tracker.spent_five_h_pct,
                    duration_s=duration_s,
                    status=outcome_status,
                )
            except Exception as exc:
                log.warning("Запись расхода %s не удалась: %s", job.id, exc)

        task = asyncio.ensure_future(_finish())
        cancelled = False
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError
