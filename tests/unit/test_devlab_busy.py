from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.executor.busy import BusyTracker
from sa_home_devlab.executor.service import ExecutorService
from sa_home_node.proto.describe import ServiceInfo

OWNER_WAIT_S = 100.0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def tracker(clock):
    return BusyTracker(OWNER_WAIT_S, clock)


def test_idle_by_default(tracker):
    assert not tracker.busy()


def test_running_job_is_busy_until_finished(tracker):
    tracker.started("a")
    assert tracker.busy()
    tracker.finished("a")
    assert not tracker.busy()


def test_waiting_owner_holds_within_owner_wait_and_not_after(tracker, clock):
    tracker.started("a")
    tracker.waiting_owner("a")
    assert tracker.busy()
    clock.now += OWNER_WAIT_S - 1
    assert tracker.busy()
    clock.now += 1
    assert not tracker.busy()


def test_release_stops_holding(tracker):
    tracker.waiting_owner("a")
    tracker.released("a")
    assert not tracker.busy()


def test_one_released_job_does_not_free_another(tracker):
    tracker.waiting_owner("a")
    tracker.waiting_owner("b")
    tracker.released("a")
    assert tracker.holding_for_owner() == ["b"]


def test_queue_holds(tracker):
    tracker.set_queued(2)
    assert tracker.busy()
    tracker.set_queued(0)
    assert not tracker.busy()


def test_outbox_holds_even_after_release(tracker):
    pending = [1]
    tracker.outbox_size = lambda: len(pending)
    tracker.waiting_owner("a")
    tracker.released("a")
    assert tracker.busy()
    pending.clear()
    assert not tracker.busy()


def test_restore_keeps_original_question_time(tracker, clock):
    tracker.restore({"a": clock.now - OWNER_WAIT_S - 1, "b": clock.now - 1})
    assert tracker.holding_for_owner() == ["b"]


async def test_service_reports_busy_in_hello_and_state(tracker):
    service = ExecutorService("gpu1", tracker)
    assert not service.describe().info.busy
    tracker.started("a")
    payload = service.describe().info.to_payload()
    assert payload[protocol.FIELD_BUSY] is True
    state = await service.get_state()
    assert state[protocol.FIELD_BUSY] is True
    assert state[protocol.FIELD_JOBS] == ["a"]


def test_old_hello_without_busy_means_not_busy():
    payload = ServiceInfo(node="n", service="s", version="1").to_payload()
    assert protocol.FIELD_BUSY not in payload
    assert not ServiceInfo.from_payload(payload).busy
    assert ServiceInfo.from_payload({**payload, protocol.FIELD_BUSY: True}).busy
