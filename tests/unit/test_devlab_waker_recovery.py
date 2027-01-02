from __future__ import annotations

import html
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sa_home_node.proto.wire import Address, make_event
from sa_home_node.time import utc_now
from sa_home_node.wake.ready import READY, UNREACHABLE
from sa_home_telegram.book import SubscriptionBook
from sa_home_telegram.subs import Subscription

from sa_home_devlab import protocol
from sa_home_devlab.bot.spec import BOT
from sa_home_devlab.hub import store as store_module
from sa_home_devlab.hub.store import HEARTBEAT_FRESH_S, HubStore, Principal
from sa_home_devlab.hub.waker import WAKE_BACKOFF_S

CLIENT = "claude-laptop"
EXECUTOR = "node-executor"
MODEL = "test-model"
PROJECT = "demo"
S = protocol


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    await hub_store.queue.projects.add(PROJECT)
    yield hub_store
    await hub_store.close()


async def submit(store):
    return await store.queue.submit(CLIENT, PROJECT, MODEL, "# цель")


async def running(store):
    job = await submit(store)
    await store.queue.dispatch.claim(EXECUTOR, [MODEL])
    return job


async def waiting(store):
    job = await running(store)
    await store.queue.post_from_executor(job.id, S.MSG_QUESTION, executor=EXECUTOR)
    return job


async def beat(store):
    await store.heartbeat(Principal(EXECUTOR, S.ROLE_EXECUTOR), {S.FIELD_BUSY: False})


@pytest.fixture
def clock():
    class Clock:
        def __init__(self, start: float):
            self.time = start

        def __call__(self) -> float:
            return self.time

        def advance(self, seconds: float):
            self.time += seconds

    return Clock(1000.0)


@pytest.fixture
async def silence():
    from sa_home_devlab.silence import MemoryStateStore, SilenceService

    return SilenceService(MemoryStateStore())


@pytest.fixture
def heartbeat_clock(monkeypatch):
    now = utc_now()
    state = {"now": now}
    monkeypatch.setattr(store_module, "utc_now", lambda: state["now"])
    return state


def make_heartbeat_stale(heartbeat_clock):
    heartbeat_clock["now"] = heartbeat_clock["now"] + timedelta(seconds=HEARTBEAT_FRESH_S + 1)


class FakeEnsure:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.outcome = READY

    async def __call__(self, node_link, wake_store, node_id, service):
        self.calls.append((node_id, service))
        return self.outcome


class NoticeRecorder:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[str] = []
        self.error = error

    async def __call__(self, node_id: str) -> None:
        self.calls.append(node_id)
        if self.error is not None:
            raise self.error


@pytest.fixture
def ensure(monkeypatch):
    from sa_home_devlab.hub import waker as waker_module

    fake = FakeEnsure()
    monkeypatch.setattr(waker_module, "ensure_service_ready", fake)
    return fake


@pytest.fixture
def make_waker(store, clock, silence):
    from sa_home_devlab.hub.waker import ExecutorWaker

    def make(on_unreachable=None):
        if on_unreachable is None:
            return ExecutorWaker(store, object(), object(), EXECUTOR, clock, silence=silence)
        return ExecutorWaker(
            store, object(), object(), EXECUTOR, clock, silence=silence, on_unreachable=on_unreachable
        )

    return make


@pytest.fixture
def waker(make_waker):
    return make_waker()


async def scenario_none(store, silence):
    return None


async def scenario_running_beat(store, silence):
    await running(store)
    await beat(store)


async def scenario_running_never_seen(store, silence):
    await running(store)


async def scenario_running_silence(store, silence):
    await running(store)
    await beat(store)
    await silence.start(30)


async def scenario_waiting_owner(store, silence):
    await waiting(store)
    await beat(store)


async def scenario_done(store, silence):
    job = await running(store)
    await store.queue.post_from_executor(job.id, S.MSG_DONE, executor=EXECUTOR)
    await beat(store)


@pytest.mark.parametrize(
    ("scenario", "stale", "outcome"),
    [
        (scenario_none, True, None),
        (scenario_running_beat, True, READY),
        (scenario_running_beat, False, None),
        (scenario_running_never_seen, False, READY),
        (scenario_running_silence, True, None),
        (scenario_waiting_owner, True, None),
        (scenario_done, True, None),
    ],
)
async def test_step_wakes_on_running_work(
    store, waker, ensure, heartbeat_clock, silence, scenario, stale, outcome
):
    await scenario(store, silence)
    if stale:
        make_heartbeat_stale(heartbeat_clock)
    assert await waker.step() == outcome


@pytest.mark.parametrize(
    ("scenario", "expected"),
    [
        (scenario_none, False),
        (scenario_running_beat, True),
        (scenario_running_never_seen, True),
        (scenario_waiting_owner, False),
        (scenario_done, False),
    ],
)
async def test_running_work(store, scenario, silence, expected):
    await scenario(store, silence)
    assert await store.queue.dispatch.running_work() is expected


async def test_one_failed_attempt_gives_no_notice(store, make_waker, ensure, notice_factory):
    ensure.outcome = UNREACHABLE
    notice = notice_factory()
    await submit(store)
    assert await make_waker(on_unreachable=notice).step() == UNREACHABLE
    assert notice.calls == []


async def test_two_failed_attempts_give_one_notice(store, make_waker, ensure, clock, notice_factory):
    ensure.outcome = UNREACHABLE
    notice = notice_factory()
    waker = make_waker(on_unreachable=notice)
    await submit(store)
    await waker.step()
    clock.advance(WAKE_BACKOFF_S)
    assert await waker.step() == UNREACHABLE
    assert notice.calls == [EXECUTOR]


async def test_third_failed_attempt_gives_no_notice(store, make_waker, ensure, clock, notice_factory):
    ensure.outcome = UNREACHABLE
    notice = notice_factory()
    waker = make_waker(on_unreachable=notice)
    await submit(store)
    for _ in range(3):
        await waker.step()
        clock.advance(WAKE_BACKOFF_S)
    assert notice.calls == [EXECUTOR]


async def test_ready_ends_the_series_and_gives_a_new_notice(store, make_waker, ensure, clock, notice_factory):
    notice = notice_factory()
    waker = make_waker(on_unreachable=notice)
    ensure.outcome = UNREACHABLE
    await submit(store)
    await waker.step()
    clock.advance(WAKE_BACKOFF_S)
    await waker.step()
    assert notice.calls == [EXECUTOR]

    ensure.outcome = READY
    clock.advance(WAKE_BACKOFF_S)
    assert await waker.step() == READY
    ensure.outcome = UNREACHABLE
    clock.advance(WAKE_BACKOFF_S)
    await waker.step()
    clock.advance(WAKE_BACKOFF_S)
    assert await waker.step() == UNREACHABLE
    assert notice.calls == [EXECUTOR, EXECUTOR]


async def test_fresh_heartbeat_ends_the_series(
    store, make_waker, ensure, clock, notice_factory, heartbeat_clock
):
    ensure.outcome = UNREACHABLE
    notice = notice_factory()
    waker = make_waker(on_unreachable=notice)
    await submit(store)
    await waker.step()
    clock.advance(WAKE_BACKOFF_S)
    await beat(store)
    assert await waker.step() is None

    make_heartbeat_stale(heartbeat_clock)
    assert await waker.step() == UNREACHABLE
    clock.advance(WAKE_BACKOFF_S)
    assert await waker.step() == UNREACHABLE
    assert notice.calls == [EXECUTOR]


async def test_on_unreachable_exception_keeps_the_outcome(store, make_waker, ensure, clock, notice_factory):
    ensure.outcome = UNREACHABLE
    notice = notice_factory(error=RuntimeError("шина молчит"))
    waker = make_waker(on_unreachable=notice)
    await submit(store)
    await waker.step()
    clock.advance(WAKE_BACKOFF_S)
    assert await waker.step() == UNREACHABLE
    assert notice.calls == [EXECUTOR]


@pytest.fixture
def notice_factory():
    def make(error: Exception | None = None):
        return NoticeRecorder(error)

    return make


async def test_unreachable_route_reaches_only_accepting_chats():
    subscribed = Subscription(
        name="subscribed",
        chat_id=101,
        event_types=frozenset({protocol.EVENT_EXECUTOR_UNREACHABLE}),
    )
    other = Subscription(name="other", chat_id=202)
    send_direct = AsyncMock()
    ctx = SimpleNamespace(
        book=SubscriptionBook([subscribed, other]),
        notifier=SimpleNamespace(send_direct=send_direct),
    )
    route = next(r for r in BOT.event_routes if protocol.EVENT_EXECUTOR_UNREACHABLE in r.names)
    node = "node<&>"
    envelope = make_event(
        protocol.EVENT_EXECUTOR_UNREACHABLE,
        {"node": node},
        src=Address(node="test-node", service=protocol.SERVICE_NAME),
    )
    await route.handle(ctx, envelope)
    send_direct.assert_awaited_once()
    assert send_direct.await_args.args[0] == 101
    assert send_direct.await_args.kwargs["dedup_key"] == f"devlab-unreachable:{envelope.id}"
    text = send_direct.await_args.args[1]
    assert text == f"Исполнитель devlab «{html.escape(node)}» не просыпается, задания ждут"
