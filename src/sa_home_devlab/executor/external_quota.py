from __future__ import annotations

import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabExternalConfig, DevlabExternalDefaultsConfig
from sa_home_devlab.executor.external_ledger import ExternalLedger

log = logging.getLogger(__name__)

WINDOW_WEEKLY = "weekly"
WINDOW_FIVE_HOURS = "5h"
PERCENT_SCALE = 100.0
RESET_RISE_PCT = 3.0
LATE_USAGE_WINDOW_S = 900.0
USAGE_COMMAND = ("usage", "--json")

UsageRunner = Callable[[Sequence[str]], Awaitable[tuple[int, str, str]]]


def fraction_to_percent(fraction: float) -> float:
    return fraction * PERCENT_SCALE


def drop_below_floor(floor_pct: float | None, current_pct: float) -> tuple[float, float]:
    # WHY: the service answers late and from stale copies, a small rise is noise, not a refund
    if floor_pct is None or current_pct - floor_pct >= RESET_RISE_PCT:
        return 0.0, current_pct
    if current_pct < floor_pct:
        return floor_pct - current_pct, current_pct
    return 0.0, floor_pct


def _local_today() -> str:
    return date.today().isoformat()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


@dataclass(frozen=True)
class QuotaBucket:
    window: str
    remaining_pct: float
    reset_time: str = ""


@dataclass(frozen=True)
class QuotaStatus:
    quota_ok: bool
    reason: str
    buckets: tuple[QuotaBucket, ...]
    daily_spent_pct: float
    daily_limit_pct: float
    daily_unlocked: bool
    polled_at: float = 0.0

    def bucket(self, window: str) -> QuotaBucket | None:
        for item in self.buckets:
            if item.window == window:
                return item
        return None

    def to_heartbeat_limits(self) -> dict[str, Any]:
        return {
            protocol.LIMIT_QUOTA_OK: self.quota_ok,
            protocol.LIMIT_REASON: self.reason,
            protocol.LIMIT_BUCKETS: [
                {
                    "window": bucket.window,
                    "remaining_pct": round(bucket.remaining_pct, 2),
                    "reset_time": bucket.reset_time,
                }
                for bucket in self.buckets
            ],
            protocol.LIMIT_DAILY_SPENT_PCT: round(self.daily_spent_pct, 2),
            protocol.LIMIT_DAILY_LIMIT_PCT: self.daily_limit_pct,
            protocol.LIMIT_DAILY_UNLOCKED: self.daily_unlocked,
        }


class JobQuotaTracker:
    def __init__(
        self,
        max_job_weekly_pct: float,
        initial_weekly_pct: float | None = None,
        initial_five_h_pct: float | None = None,
        spent_weekly_pct: float = 0.0,
        spent_five_h_pct: float = 0.0,
    ) -> None:
        self._max_job_weekly_pct = max_job_weekly_pct
        self._weekly_floor_pct = initial_weekly_pct
        self._five_h_floor_pct = initial_five_h_pct
        self.spent_weekly_pct = spent_weekly_pct
        self.spent_five_h_pct = spent_five_h_pct

    def record(self, weekly_pct: float, five_h_pct: float | None = None) -> None:
        drop, self._weekly_floor_pct = drop_below_floor(self._weekly_floor_pct, weekly_pct)
        self.spent_weekly_pct += drop
        if five_h_pct is not None:
            drop, self._five_h_floor_pct = drop_below_floor(self._five_h_floor_pct, five_h_pct)
            self.spent_five_h_pct += drop

    def limit_check(self) -> str | None:
        if self.spent_weekly_pct >= self._max_job_weekly_pct:
            return (
                f"исчерпан лимит задачи: {self.spent_weekly_pct:.1f}% "
                f"из {self._max_job_weekly_pct:.1f}% недели"
            )
        return None


def _find_quota_group(stdout: str, quota_group: str) -> list[Any]:
    if not quota_group.strip():
        raise ValueError("не задана группа квоты quota_group")
    try:
        payload = json.loads(stdout)
    except ValueError as exc:
        raise ValueError(f"невалидный JSON usage: {exc}") from exc
    if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
        status = payload.get("status") if isinstance(payload, dict) else None
        raise ValueError(f"неуспешный статус usage: {status}")
    command = payload.get("command")
    data = command.get("data") if isinstance(command, dict) else None
    groups = data.get("groups") if isinstance(data, dict) else None
    if not isinstance(groups, list):
        raise ValueError("в ответе usage отсутствует список групп")
    matched = next(
        (group for group in groups if isinstance(group, dict) and group.get("name") == quota_group),
        None,
    )
    if matched is None:
        raise ValueError(f"группа квоты {quota_group!r} не найдена")
    raw_buckets = matched.get("buckets")
    if not isinstance(raw_buckets, list):
        raise ValueError(f"в группе {quota_group!r} отсутствуют корзины")
    return raw_buckets


def _parse_bucket(item: Any) -> QuotaBucket | None:
    if not isinstance(item, dict):
        return None
    window = item.get("window")
    fraction = item.get("remaining_fraction")
    if window not in (WINDOW_WEEKLY, WINDOW_FIVE_HOURS) or not _is_number(fraction):
        return None
    reset_time = item.get("reset_time")
    return QuotaBucket(
        window=window,
        # WHY: the service reports more than a full quota for a while, the way back is not usage
        remaining_pct=min(fraction_to_percent(float(fraction)), PERCENT_SCALE),
        reset_time=reset_time if isinstance(reset_time, str) else "",
    )


def parse_usage_buckets(stdout: str, quota_group: str) -> tuple[QuotaBucket, ...]:
    raw_buckets = _find_quota_group(stdout, quota_group)
    by_window: dict[str, QuotaBucket] = {}
    for item in raw_buckets:
        bucket = _parse_bucket(item)
        if bucket is not None:
            by_window[bucket.window] = bucket
    if WINDOW_WEEKLY not in by_window or WINDOW_FIVE_HOURS not in by_window:
        raise ValueError(
            f"в группе {quota_group!r} не хватает корзин {WINDOW_WEEKLY}/{WINDOW_FIVE_HOURS}"
        )
    return (by_window[WINDOW_WEEKLY], by_window[WINDOW_FIVE_HOURS])


@dataclass(frozen=True)
class FinishedJob:
    job_id: str
    tracker: JobQuotaTracker
    finished_at: float


class ExternalQuotaMonitor:
    def __init__(
        self,
        alias: str,
        external_config: DevlabExternalConfig,
        defaults: DevlabExternalDefaultsConfig,
        ledger: ExternalLedger,
        runner: UsageRunner,
        command: Sequence[str] = USAGE_COMMAND,
        today_fn: Callable[[], str] = _local_today,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._alias = alias
        self._external_config = external_config
        self._defaults = defaults
        self._ledger = ledger
        self._runner = runner
        self._command = tuple(command)
        self._today_fn = today_fn
        self._clock = clock
        self._latest: QuotaStatus | None = None
        self._active_jobs: list[JobQuotaTracker] = []
        self._weekly_floor_pct: float | None = None
        self._last_finished: FinishedJob | None = None

    @property
    def latest(self) -> QuotaStatus | None:
        return self._latest

    async def start_job_tracker(self, job_id: str, *, extensions: int = 0) -> JobQuotaTracker:
        self._last_finished = None
        initial_five_h = None
        if self._latest is not None:
            five_h = self._latest.bucket(WINDOW_FIVE_HOURS)
            initial_five_h = five_h.remaining_pct if five_h is not None else None
        existing = await self._ledger.get_job(job_id)
        tracker = JobQuotaTracker(
            self._defaults.max_job_weekly_pct * (1 + extensions),
            initial_weekly_pct=self._weekly_floor_pct,
            initial_five_h_pct=initial_five_h,
            spent_weekly_pct=existing.weekly_pct if existing is not None else 0.0,
            spent_five_h_pct=existing.five_h_pct if existing is not None else 0.0,
        )
        self._active_jobs.append(tracker)
        return tracker

    def finish_job_tracker(self, job_id: str, tracker: JobQuotaTracker) -> None:
        if tracker in self._active_jobs:
            self._active_jobs.remove(tracker)
        if not self._active_jobs:
            self._last_finished = FinishedJob(job_id, tracker, self._clock())

    async def _charge_late_usage(self, weekly_pct: float, five_h_pct: float) -> None:
        finished = self._last_finished
        if finished is None:
            return
        if self._clock() - finished.finished_at > LATE_USAGE_WINDOW_S:
            self._last_finished = None
            return
        finished.tracker.record(weekly_pct, five_h_pct)
        await self._ledger.update_job_quota(
            finished.job_id, finished.tracker.spent_weekly_pct, finished.tracker.spent_five_h_pct
        )

    def active_limit_check(self, tracker: JobQuotaTracker) -> str | None:
        job_reason = tracker.limit_check()
        if job_reason is not None:
            return job_reason
        if self._latest is not None and self._latest.buckets and not self._latest.quota_ok:
            return self._latest.reason
        return None

    async def poll(self, quota_unlocked: Mapping[str, str] | None = None) -> QuotaStatus:
        day = self._today_fn()
        daily_unlocked = bool(quota_unlocked and quota_unlocked.get(self._alias) == day)
        existing = await self._ledger.get_daily_quota(day, self._alias)
        spent_pct = existing.spent_weekly_pct if existing is not None else 0.0
        polled_at = self._clock()
        try:
            exit_code, stdout, stderr = await self._runner(self._command)
            if exit_code != 0:
                detail = stderr.strip() or f"код {exit_code}"
                raise ValueError(f"ошибка команды usage: {detail}")
            buckets = parse_usage_buckets(stdout, self._external_config.quota_group)
        except (OSError, TimeoutError, ValueError) as exc:
            status = QuotaStatus(
                quota_ok=False,
                reason=f"опрос квоты не удался: {exc}",
                buckets=(),
                daily_spent_pct=spent_pct,
                daily_limit_pct=self._defaults.max_daily_weekly_pct,
                daily_unlocked=daily_unlocked,
                polled_at=polled_at,
            )
            self._latest = status
            return status

        weekly_bucket, five_h_bucket = buckets
        previous = existing or await self._ledger.get_latest_daily_quota(self._alias, day)
        previous_pct = previous.last_weekly_pct if previous is not None else None
        drop, self._weekly_floor_pct = drop_below_floor(previous_pct, weekly_bucket.remaining_pct)
        if previous_pct is not None and self._weekly_floor_pct > previous_pct:
            log.warning(
                "Недельный остаток %s вырос: %.2f%% → %.2f%%, сброс %s",
                self._alias,
                previous_pct,
                self._weekly_floor_pct,
                weekly_bucket.reset_time,
            )
        spent_pct += drop
        await self._ledger.upsert_daily_quota(day, self._alias, self._weekly_floor_pct, spent_pct)

        for tracker in self._active_jobs:
            tracker.record(weekly_bucket.remaining_pct, five_h_bucket.remaining_pct)
        await self._charge_late_usage(weekly_bucket.remaining_pct, five_h_bucket.remaining_pct)

        quota_ok, reason = self._evaluate(
            weekly_bucket.remaining_pct,
            five_h_bucket.remaining_pct,
            spent_pct,
            daily_unlocked,
        )
        status = QuotaStatus(
            quota_ok=quota_ok,
            reason=reason,
            buckets=buckets,
            daily_spent_pct=spent_pct,
            daily_limit_pct=self._defaults.max_daily_weekly_pct,
            daily_unlocked=daily_unlocked,
            polled_at=polled_at,
        )
        self._latest = status
        return status

    def _evaluate(
        self,
        weekly_pct: float,
        five_h_pct: float,
        daily_spent_pct: float,
        daily_unlocked: bool,
    ) -> tuple[bool, str]:
        min_five_h_pct = fraction_to_percent(self._defaults.quota_min_5h)
        if five_h_pct < min_five_h_pct:
            return False, f"остаток 5ч {five_h_pct:.1f}% ниже порога {min_five_h_pct:.1f}%"
        min_weekly_pct = fraction_to_percent(self._defaults.quota_min_weekly)
        if weekly_pct < min_weekly_pct:
            return False, f"недельный остаток {weekly_pct:.1f}% ниже порога {min_weekly_pct:.1f}%"
        if not daily_unlocked and daily_spent_pct >= self._defaults.max_daily_weekly_pct:
            return False, (
                f"исчерпан суточный предел {daily_spent_pct:.1f}% "
                f"из {self._defaults.max_daily_weekly_pct:.1f}%"
            )
        return True, ""
