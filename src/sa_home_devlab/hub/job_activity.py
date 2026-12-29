from __future__ import annotations

from datetime import datetime
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.store import HEARTBEAT_FRESH_S

QUIET_S = 600

ACTIVITY_WORKING = "working"
ACTIVITY_EXECUTOR_SILENT = "executor_silent"
ACTIVITY_STALLED = protocol.MSG_STALLED
ACTIVITY_QUIET = "quiet"
FRESH_PHASES = (protocol.PHASE_MODEL_WAIT, protocol.PHASE_FINISH_TESTS)


def last_news_at(
    started: datetime | None, news: datetime | None, progress_changed: datetime | None
) -> datetime | None:
    stamps = [stamp for stamp in (started, news, progress_changed) if stamp]
    return max(stamps) if stamps else None


def stalled_after_last_news(stalled_at: datetime | None, last_news: datetime | None) -> bool:
    return stalled_at is not None and last_news is not None and stalled_at > last_news


def idle_seconds(last_news: datetime | None, now: datetime) -> int:
    if last_news is None:
        return 0
    return max(0, int((now - last_news).total_seconds()))


def executor_silent(started: datetime | None, live_changed_at: datetime | None, now: datetime) -> bool:
    stamps = [stamp for stamp in (started, live_changed_at) if stamp]
    if not stamps:
        return False
    return (now - max(stamps)).total_seconds() > HEARTBEAT_FRESH_S


def running_agent_activity(
    started: datetime | None,
    last_news: datetime | None,
    stalled_at: datetime | None,
    live_phase: Any,
    live_changed_at: datetime | None,
    idle_s: int,
    now: datetime,
) -> str:
    if executor_silent(started, live_changed_at, now):
        return ACTIVITY_EXECUTOR_SILENT
    if live_phase in FRESH_PHASES and fresh_phase(started, live_changed_at):
        return str(live_phase)
    if stalled_after_last_news(stalled_at, last_news):
        return ACTIVITY_STALLED
    if idle_s >= QUIET_S:
        return ACTIVITY_QUIET
    return ACTIVITY_WORKING


def fresh_phase(started: datetime | None, live_changed_at: datetime | None) -> bool:
    if live_changed_at is None:
        return False
    return started is None or live_changed_at >= started
