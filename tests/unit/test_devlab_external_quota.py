from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabExternalConfig, DevlabExternalDefaultsConfig
from sa_home_devlab.executor.external_ledger import ExternalLedger, JobUsageRecord
from sa_home_devlab.executor.external_quota import (
    ExternalQuotaMonitor,
    JobQuotaTracker,
)


def _usage_payload(
    weekly_fraction: float,
    five_h_fraction: float,
    group_name: str = "Group A",
    include_reset: bool = True,
) -> str:
    weekly_bucket: dict[str, Any] = {
        "id": "b-weekly",
        "window": "weekly",
        "remaining_fraction": weekly_fraction,
    }
    five_h_bucket: dict[str, Any] = {
        "id": "b-5h",
        "window": "5h",
        "remaining_fraction": five_h_fraction,
    }
    if include_reset:
        weekly_bucket["reset_time"] = "2027-01-06T12:00:00Z"
        five_h_bucket["reset_time"] = "2026-12-31T15:00:00Z"
    return json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": group_name,
                            "buckets": [weekly_bucket, five_h_bucket],
                        },
                        {
                            "name": "Group B",
                            "buckets": [
                                {"id": "o-w", "window": "weekly", "remaining_fraction": 1},
                                {"id": "o-5h", "window": "5h", "remaining_fraction": 1},
                            ],
                        },
                    ]
                },
            },
        }
    )


def _config(quota_group: str = "Group A") -> tuple[DevlabExternalConfig, DevlabExternalDefaultsConfig]:
    external = DevlabExternalConfig(
        driver="agy",
        enabled=True,
        image="ext-agy",
        default_model="model-alpha",
        quota_group=quota_group,
    )
    defaults = DevlabExternalDefaultsConfig(
        quota_min_5h=0.20,
        quota_min_weekly=0.15,
        max_daily_weekly_pct=10.0,
        max_job_weekly_pct=10.0,
    )
    return external, defaults


async def test_quota_poll_success_and_heartbeat_view(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config()

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            assert list(argv) == ["usage", "--json"]
            return 0, _usage_payload(0.72, 0.77, include_reset=False), ""

        monitor = ExternalQuotaMonitor(
            "agy-1",
            external,
            defaults,
            ledger,
            runner,
            today_fn=lambda: "2026-12-31",
            clock=lambda: 10.0,
        )
        status = await monitor.poll()
        assert status.quota_ok is True
        assert status.reason == ""
        limits = status.to_heartbeat_limits()
        assert limits[protocol.LIMIT_QUOTA_OK] is True
        assert limits[protocol.LIMIT_DAILY_SPENT_PCT] == 0.0
        assert limits[protocol.LIMIT_DAILY_LIMIT_PCT] == 10.0
        assert limits[protocol.LIMIT_DAILY_UNLOCKED] is False
        assert limits[protocol.LIMIT_BUCKETS] == [
            {"window": "weekly", "remaining_pct": 72.0, "reset_time": ""},
            {"window": "5h", "remaining_pct": 77.0, "reset_time": ""},
        ]
    finally:
        await ledger.close()


@pytest.mark.parametrize(
    ("responses", "quota_group"),
    [
        ([(0, _usage_payload(0.50, 0.19), "")], "Group A"),
        ([(0, _usage_payload(0.14, 0.80), "")], "Group A"),
        ([(0, _usage_payload(0.80, 0.80), ""), (0, _usage_payload(0.70, 0.70), "")], "Group A"),
        ([(0, _usage_payload(0.80, 0.80), "")], "Missing Group"),
        ([(1, "", "usage failed")], "Group A"),
        ([(0, "not-json", "")], "Group A"),
    ],
)
async def test_quota_poll_unhealthy_reasons(
    tmp_path: Path,
    responses: list[tuple[int, str, str]],
    quota_group: str,
) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config(quota_group=quota_group)
        queue = list(responses)

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            return queue.pop(0)

        monitor = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger, runner, today_fn=lambda: "2026-12-31"
        )
        status = await monitor.poll()
        while queue:
            status = await monitor.poll()
        assert status.quota_ok is False
        assert status.reason
    finally:
        await ledger.close()


async def test_quota_restart_persistence_no_loss_no_double_count(tmp_path: Path) -> None:
    external, defaults = _config()
    samples = iter([0.80, 0.77, 0.77, 0.74])

    async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
        return 0, _usage_payload(next(samples), 0.90), ""

    ledger1 = ExternalLedger(tmp_path)
    await ledger1.open()
    monitor1 = ExternalQuotaMonitor(
        "agy-1", external, defaults, ledger1, runner, today_fn=lambda: "2026-12-31"
    )
    await monitor1.poll()
    status2 = await monitor1.poll()
    assert status2.daily_spent_pct == pytest.approx(3.0)
    await ledger1.close()

    ledger2 = ExternalLedger(tmp_path)
    await ledger2.open()
    try:
        monitor2 = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger2, runner, today_fn=lambda: "2026-12-31"
        )
        status3 = await monitor2.poll()
        assert status3.daily_spent_pct == pytest.approx(3.0)
        status4 = await monitor2.poll()
        assert status4.daily_spent_pct == pytest.approx(6.0)
    finally:
        await ledger2.close()


async def test_quota_weekly_reset_and_slight_rise(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config()
        samples = iter([0.80, 0.75, 1.00, 0.96, 0.969, 0.94])

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            return 0, _usage_payload(next(samples), 0.90), ""

        monitor = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger, runner, today_fn=lambda: "2026-12-31"
        )
        await monitor.poll()
        assert (await monitor.poll()).daily_spent_pct == pytest.approx(5.0)
        assert (await monitor.poll()).daily_spent_pct == pytest.approx(5.0)
        assert (await monitor.poll()).daily_spent_pct == pytest.approx(9.0)
        assert (await monitor.poll()).daily_spent_pct == pytest.approx(9.0)
        last = await monitor.poll()
        assert last.daily_spent_pct == pytest.approx(11.0)
        assert last.quota_ok is False
    finally:
        await ledger.close()


async def test_quota_above_full_is_not_charged_when_it_returns(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config()
        samples = iter([0.60, 1.071, 0.999])

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            return 0, _usage_payload(next(samples), 1.02), ""

        monitor = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger, runner, today_fn=lambda: "2026-12-31"
        )
        await monitor.poll()
        tracker = await monitor.start_job_tracker("job-peak")
        peak = await monitor.poll()
        assert [bucket.remaining_pct for bucket in peak.buckets] == [100.0, 100.0]
        assert (await monitor.poll()).daily_spent_pct == pytest.approx(0.1)
        assert tracker.spent_weekly_pct == pytest.approx(0.1)
    finally:
        await ledger.close()


@pytest.mark.parametrize(
    ("five_h_fraction", "expected_ok"),
    [
        (0.80, True),
        (0.10, False),
    ],
)
async def test_quota_unlocked_disables_only_daily_limit(
    tmp_path: Path,
    five_h_fraction: float,
    expected_ok: bool,
) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config()
        samples = iter([(0.80, 0.80), (0.68, five_h_fraction)])

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            weekly, five_h = next(samples)
            return 0, _usage_payload(weekly, five_h), ""

        monitor = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger, runner, today_fn=lambda: "2026-12-31"
        )
        await monitor.poll()
        status = await monitor.poll(quota_unlocked={"agy-1": "2026-12-31"})
        assert status.daily_unlocked is True
        assert status.daily_spent_pct == pytest.approx(12.0)
        assert status.quota_ok is expected_ok
    finally:
        await ledger.close()


async def test_job_quota_tracker_resumes_from_ledger(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        await ledger.record_job(
            JobUsageRecord(
                job_id="job-resume",
                day="2026-12-31",
                alias="agy-1",
                cli_model="model-alpha",
                profile="executor",
                project="demo",
                input_tokens=100,
                cache_read_tokens=20,
                output_tokens=10,
                thinking_tokens=5,
                weekly_pct=4.0,
                five_h_pct=8.0,
                turns=1,
                duration_s=10.0,
                status="asked",
            )
        )
        external, defaults = _config()
        samples = iter([0.80, 0.74])

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            return 0, _usage_payload(next(samples), 0.90), ""

        monitor = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger, runner, today_fn=lambda: "2026-12-31"
        )
        await monitor.poll()
        tracker = await monitor.start_job_tracker("job-resume")
        assert tracker.spent_weekly_pct == pytest.approx(4.0)
        assert tracker.limit_check() is None
        await monitor.poll()
        assert tracker.spent_weekly_pct == pytest.approx(10.0)
        reason = tracker.limit_check()
        assert reason is not None
        assert "10.0%" in reason
    finally:
        await ledger.close()


async def test_quota_new_day_carries_previous_remaining(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config()
        days = iter(["2026-12-30", "2026-12-31"])
        samples = iter([0.80, 0.76])

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            return 0, _usage_payload(next(samples), 0.90), ""

        monitor = ExternalQuotaMonitor(
            "agy-1", external, defaults, ledger, runner, today_fn=lambda: next(days)
        )
        day1 = await monitor.poll()
        assert day1.daily_spent_pct == pytest.approx(0.0)
        day2 = await monitor.poll()
        assert day2.daily_spent_pct == pytest.approx(4.0)
    finally:
        await ledger.close()


async def test_late_usage_is_charged_to_the_finished_job_within_window(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        external, defaults = _config()
        samples = iter([0.80, 0.797, 0.78, 0.785, 0.70])
        now = [0.0]

        async def runner(argv: Sequence[str]) -> tuple[int, str, str]:
            return 0, _usage_payload(next(samples), 0.90), ""

        monitor = ExternalQuotaMonitor(
            "agy-1",
            external,
            defaults,
            ledger,
            runner,
            today_fn=lambda: "2026-12-31",
            clock=lambda: now[0],
        )
        await monitor.poll()
        tracker = await monitor.start_job_tracker("job-late")
        await monitor.poll()
        monitor.finish_job_tracker("job-late", tracker)
        await ledger.record_job(
            JobUsageRecord(
                job_id="job-late",
                day="2026-12-31",
                alias="agy-1",
                cli_model="model-alpha",
                profile="executor",
                project="demo",
                input_tokens=1,
                cache_read_tokens=0,
                output_tokens=1,
                thinking_tokens=0,
                weekly_pct=tracker.spent_weekly_pct,
                five_h_pct=0.0,
                turns=1,
                duration_s=1.0,
                status="finished",
            )
        )
        charged = []
        for moment in (300.0, 600.0, 2000.0):
            now[0] = moment
            await monitor.poll()
            record = await ledger.get_job("job-late")
            assert record is not None
            charged.append(record.weekly_pct)
        assert charged == pytest.approx([2.0, 2.0, 2.0])
    finally:
        await ledger.close()


def test_job_quota_tracker_limit_check() -> None:
    tracker = JobQuotaTracker(10.0, initial_weekly_pct=80.0, initial_five_h_pct=90.0)
    tracker.record(74.0, 82.0)
    assert tracker.limit_check() is None
    tracker.record(75.0, 83.0)
    assert tracker.limit_check() is None
    tracker.record(69.0, 77.0)
    assert tracker.spent_weekly_pct == pytest.approx(11.0)
    assert tracker.spent_five_h_pct == pytest.approx(13.0)
    reason = tracker.limit_check()
    assert reason is not None
    assert "11.0%" in reason


async def test_external_ledger_job_usage_roundtrip(tmp_path: Path) -> None:
    ledger = ExternalLedger(tmp_path)
    await ledger.open()
    try:
        record = JobUsageRecord(
            job_id="job-1",
            day="2026-12-31",
            alias="agy-1",
            cli_model="model-alpha",
            profile="executor",
            project="demo",
            input_tokens=1000,
            cache_read_tokens=500,
            output_tokens=200,
            thinking_tokens=50,
            weekly_pct=3.5,
            five_h_pct=6.0,
            turns=2,
            duration_s=42.5,
            status="finished",
        )
        await ledger.record_job(record)
        loaded = await ledger.get_job("job-1")
        assert loaded == record
    finally:
        await ledger.close()
