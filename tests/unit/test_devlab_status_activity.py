from __future__ import annotations

import importlib
import json
import pkgutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import sa_home_node.time as time_module

import sa_home_devlab.hub as hub_package
from sa_home_devlab import protocol
from sa_home_devlab.hub.poll_memory import UNCHANGED_NOTE
from sa_home_devlab.hub.store import HEARTBEAT_FRESH_S
from sa_home_devlab.snapshot import HubUnavailable
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import BASE, MODEL, PROJECT, call, register, submit
from tests.unit.test_devlab_watch_wait import FakeSettings, SteadyClock

alice = hub_mcp_env.alice
client = hub_mcp_env.client
store = hub_mcp_env.store
TOKEN = "dlh_test_token_abc"


@pytest.fixture
def token_file(tmp_path: Path) -> str:
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n")
    return str(path)


T0 = datetime(2026, 12, 29, 10, 0, 0, tzinfo=UTC)
QUIET_S = 600


class FakeClock:
    def __init__(self) -> None:
        self.moment = T0

    def now(self) -> datetime:
        return self.moment

    def ago(self, seconds: float) -> datetime:
        return self.moment - timedelta(seconds=seconds)

    def advance(self, seconds: float) -> None:
        self.moment += timedelta(seconds=seconds)


@pytest.fixture
def clock(monkeypatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr(time_module, "utc_now", clock.now)
    for module_info in pkgutil.walk_packages(hub_package.__path__, hub_package.__name__ + "."):
        module = importlib.import_module(module_info.name)
        if hasattr(module, "utc_now"):
            monkeypatch.setattr(module, "utc_now", clock.now)
    yield clock


async def start_agent(client, headers, store) -> str:
    _, submitted = await submit(client, headers)
    job_id = submitted["job"]["id"]
    await store.queue.dispatch.claim("pc", [MODEL])
    await store.queue.post_from_executor(job_id, protocol.MSG_STARTED, executor="pc")
    return job_id


async def status_of(client, headers, store, job_id: str, **arguments):
    is_error, view = await call(client, headers, protocol.TOOL_STATUS, id=job_id, **arguments)
    assert not is_error
    return view


async def live_phase(store, job_id: str, clock: FakeClock, phase: str, age_s: float = 0.0) -> None:
    await store.queue.observation.note_live({job_id: {protocol.FIELD_PHASE: phase}}, now=clock.ago(age_s))


async def live_beat(store, job_id: str, clock: FakeClock) -> None:
    await store.queue.observation.note_live({job_id: {}}, now=clock.now())


async def grow_progress(store, job_id: str, clock: FakeClock, age_s: float = 0.0) -> None:
    await store.queue.observation.note_progress({job_id: 10}, now=clock.ago(age_s))


async def mark_stalled(store, job_id: str, clock: FakeClock, threshold_s: float = QUIET_S) -> None:
    await store.queue.observation.flag_stalled(threshold_s, False, now=clock.now())


async def step_done(store, job_id: str) -> None:
    await store.queue.post_from_executor(
        job_id, protocol.MSG_STEP_DONE, {protocol.PAYLOAD_TOKENS: 5}, executor="pc"
    )


@pytest.mark.parametrize(
    ("activity", "phase", "age_s", "idle_s"),
    [
        ("working", None, 0.0, 0),
        ("model_wait", protocol.PHASE_MODEL_WAIT, 0.0, 60),
        ("finish_tests", protocol.PHASE_FINISH_TESTS, 0.0, 120),
        ("executor_silent", None, 0.0, HEARTBEAT_FRESH_S * 15),
        ("stalled", None, 0.0, 600),
        ("quiet", None, 0.0, 600),
    ],
    ids=["working", "model_wait", "finish_tests", "executor_silent", "stalled", "quiet"],
)
async def test_activity_of_running_agent_job(client, store, alice, clock, activity, phase, age_s, idle_s):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    clock.advance(idle_s)
    if activity == "stalled":
        await mark_stalled(store, job_id, clock)
    if phase is not None:
        await live_phase(store, job_id, clock, phase, age_s)
    if activity in ("quiet", "stalled"):
        await live_beat(store, job_id, clock)
    view = await status_of(client, alice, store, job_id)
    assert view["status"] == protocol.STATUS_RUNNING
    assert view["activity"] == activity
    assert view["idle_s"] == idle_s


@pytest.mark.parametrize(
    ("kind", "with_activity"),
    [(protocol.JOB_KIND_AGENT, True), (protocol.JOB_KIND_TEST, False)],
    ids=["agent", "test"],
)
async def test_activity_fields_only_for_running_agent_job(client, store, alice, clock, kind, with_activity):
    await register(client, store, alice)
    if kind == protocol.JOB_KIND_AGENT:
        job_id = await start_agent(client, alice, store)
    else:
        _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
        job_id = queued["job"]["id"]
        await store.queue.dispatch.claim("pc", [], [protocol.JOB_KIND_TEST])
    view = await status_of(client, alice, store, job_id)
    assert view["status"] == protocol.STATUS_RUNNING
    assert view["kind"] == kind
    if with_activity:
        assert view["activity"] == "working"
        assert view["idle_s"] == 0
    else:
        assert "activity" not in view
        assert "idle_s" not in view


async def test_activity_fields_absent_for_done_agent_job(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await store.queue.post_from_executor(
        job_id, protocol.MSG_DONE, {protocol.PAYLOAD_TEXT: "готово"}, executor="pc"
    )
    view = await status_of(client, alice, store, job_id)
    assert view["status"] == protocol.STATUS_DONE
    assert "activity" not in view
    assert "idle_s" not in view


@pytest.mark.parametrize(
    ("news", "expected_idle_s"),
    [("start_only", 100), ("last_message", 10), ("progress_changed", 5), ("stalled_not_news", 10)],
    ids=["start_only", "last_message", "progress_changed", "stalled_not_news"],
)
async def test_idle_s_counts_from_last_news(client, store, alice, clock, news, expected_idle_s):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    if news == "start_only":
        clock.advance(100)
    elif news == "last_message":
        clock.advance(40)
        await step_done(store, job_id)
        clock.advance(10)
    elif news == "progress_changed":
        clock.advance(30)
        await grow_progress(store, job_id, clock, age_s=5.0)
    else:
        clock.advance(50)
        await step_done(store, job_id)
        clock.advance(10)
        await mark_stalled(store, job_id, clock, threshold_s=5.0)
    view = await status_of(client, alice, store, job_id)
    assert view["idle_s"] == expected_idle_s


async def test_stale_phase_from_previous_run_is_not_counted(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await live_phase(store, job_id, clock, protocol.PHASE_MODEL_WAIT, age_s=100.0)
    clock.advance(100)
    view = await status_of(client, alice, store, job_id)
    assert view["activity"] == "working"
    assert view["idle_s"] == 100


async def test_idle_s_is_zero_when_job_started_in_the_future(client, store, alice, clock):
    await register(client, store, alice)
    clock.advance(100)
    job_id = await start_agent(client, alice, store)
    clock.advance(-100)
    view = await status_of(client, alice, store, job_id)
    assert view["idle_s"] == 0
    assert view["activity"] == "working"


NOTE_TEMPLATE = (
    "Status unchanged, the job is {activity} (last step {idle_s} s ago). "
    "Do not poll again in this reply: wait for an event (devlab-monitor / nodectl devlab watch)."
)


async def start_test_job(client, alice, store) -> str:
    _, queued = await call(client, alice, protocol.TOOL_TEST, project=PROJECT, ref=BASE)
    job_id = queued["job"]["id"]
    await store.queue.dispatch.claim("pc", [], [protocol.JOB_KIND_TEST])
    return job_id


@pytest.mark.parametrize(
    ("kind", "phase", "activity", "idle_s"),
    [
        (protocol.JOB_KIND_AGENT, None, "working", 40),
        (protocol.JOB_KIND_AGENT, protocol.PHASE_MODEL_WAIT, "model_wait", 40),
        (protocol.JOB_KIND_TEST, None, None, 40),
    ],
    ids=["working", "other_activity", "not_agent"],
)
async def test_unchanged_note_of_running_job_mentions_activity(
    client, store, alice, clock, kind, phase, activity, idle_s
):
    await register(client, store, alice)
    job_id = (
        await start_agent(client, alice, store)
        if kind == protocol.JOB_KIND_AGENT
        else await start_test_job(client, alice, store)
    )
    clock.advance(idle_s)
    if phase is not None:
        await live_phase(store, job_id, clock, phase)
    first = await status_of(client, alice, store, job_id)
    assert first.get("activity") == activity
    _, second = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert second[protocol.FIELD_UNCHANGED] is True
    if kind == protocol.JOB_KIND_AGENT:
        assert second[protocol.FIELD_NOTE] == NOTE_TEMPLATE.format(activity=activity, idle_s=idle_s)
    else:
        assert second[protocol.FIELD_NOTE] == UNCHANGED_NOTE


async def test_executor_silent_wins_over_model_wait(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    clock.advance(5)
    await live_phase(store, job_id, clock, protocol.PHASE_MODEL_WAIT)
    clock.advance(HEARTBEAT_FRESH_S * 8)
    view = await status_of(client, alice, store, job_id)
    assert view["activity"] == "executor_silent"
    assert view["idle_s"] == 5 + HEARTBEAT_FRESH_S * 8


async def test_model_wait_wins_over_quiet(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    clock.advance(5)
    await live_phase(store, job_id, clock, protocol.PHASE_MODEL_WAIT)
    clock.advance(600)
    await live_phase(store, job_id, clock, protocol.PHASE_MODEL_WAIT)
    view = await status_of(client, alice, store, job_id)
    assert view["activity"] == "model_wait"
    assert view["idle_s"] == 605


async def test_activity_change_clears_unchanged_but_idle_s_does_not(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    clock.advance(50)
    first = await status_of(client, alice, store, job_id)
    assert first["activity"] == "working"
    clock.advance(30)
    idle_grew = await status_of(client, alice, store, job_id)
    assert idle_grew["idle_s"] == 80
    assert idle_grew[protocol.FIELD_UNCHANGED] is True
    await live_phase(store, job_id, clock, protocol.PHASE_MODEL_WAIT)
    after_phase = await status_of(client, alice, store, job_id)
    assert after_phase["activity"] == "model_wait"
    assert protocol.FIELD_UNCHANGED not in after_phase


async def test_status_peek_does_not_touch_poll_memory(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    first = await status_of(client, alice, store, job_id)
    assert protocol.FIELD_UNCHANGED not in first
    peeked = await status_of(client, alice, store, job_id, peek=True)
    assert peeked["activity"] == "working"
    assert protocol.FIELD_UNCHANGED not in peeked
    assert protocol.FIELD_NOTE not in peeked
    second = await status_of(client, alice, store, job_id)
    assert second[protocol.FIELD_UNCHANGED] is True


async def test_devlab_list_rows_have_no_activity_fields(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    clock.advance(120)
    await live_phase(store, job_id, clock, protocol.PHASE_MODEL_WAIT)
    _, listed = await call(client, alice, protocol.TOOL_LIST)
    [row] = [job for job in listed["jobs"] if job["id"] == job_id]
    assert row["status"] == protocol.STATUS_RUNNING
    assert "activity" not in row
    assert "idle_s" not in row


def stalled_view(idle_s: int = 2760) -> dict:
    return {"status": protocol.STATUS_RUNNING, "activity": "stalled", "idle_s": idle_s}


def working_view(idle_s: int = 5) -> dict:
    return {"status": protocol.STATUS_RUNNING, "activity": "working", "idle_s": idle_s}


def sequenced_poll(replies: list[dict]):
    polls = {"count": 0}

    def fake_poll(url, token, job_id):
        polls["count"] += 1
        return replies[min(polls["count"], len(replies)) - 1]

    return fake_poll


def test_wait_reports_stalled_event(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([working_view(), stalled_view()]),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line == {
        "id": "abc123",
        "status": protocol.STATUS_RUNNING,
        "event": "stalled",
        "detail": "no steps for 46 min",
    }


def test_wait_stalled_from_first_round_is_reported_once_and_keeps_waiting(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=25.0,
        token_path=token_file,
        poll=sequenced_poll([stalled_view()]),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 124
    assert wait_lines(captured) == [{"id": "abc123", "status": protocol.STATUS_RUNNING}]
    assert captured.err.count('"event": "stalled"') == 1


def test_wait_reports_stalled_again_after_state_change(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([stalled_view(), working_view(), stalled_view(idle_s=3000)]),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line == {
        "id": "abc123",
        "status": protocol.STATUS_RUNNING,
        "event": "stalled",
        "detail": "no steps for 50 min",
    }
    assert captured.err.count('"event": "stalled"') == 1


def test_wait_stalled_then_done_exits_with_done_event(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([stalled_view(), {"status": protocol.STATUS_DONE, "result": "ok"}]),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line == {
        "id": "abc123",
        "status": protocol.STATUS_DONE,
        "event": "done",
        "result": "ok",
    }
    assert captured.err.count('"event": "stalled"') == 1


@pytest.mark.parametrize("activity", ["working", "model_wait", "finish_tests", "quiet", "executor_silent"])
def test_wait_ignores_other_activities(capsys, token_file, activity):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=25.0,
        token_path=token_file,
        poll=lambda url, token, job_id: {
            "status": protocol.STATUS_RUNNING,
            "activity": activity,
            "idle_s": 10,
        },
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 124
    assert '"event": "stalled"' not in captured.out


def test_wait_without_activity_keeps_waiting_as_before(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=25.0,
        token_path=token_file,
        poll=lambda url, token, job_id: {"status": protocol.STATUS_RUNNING},
        sleep=clock.sleep,
        clock=clock,
    )
    assert code == 124


def hub_unavailable_then(replies: list):
    polls = {"count": 0}

    def fake_poll(url, token, job_id):
        polls["count"] += 1
        reply = replies[min(polls["count"], len(replies)) - 1]
        if isinstance(reply, HubUnavailable):
            raise reply
        return reply

    return fake_poll


def rounds_poll(rounds: list[dict[str, dict]]):
    seen: dict[str, int] = {}

    def fake_poll(url, token, job_id):
        index = seen.get(job_id, 0)
        seen[job_id] = index + 1
        return rounds[min(index, len(rounds) - 1)][job_id]

    return fake_poll


def wait_lines(captured) -> list[dict]:
    return [json.loads(item) for item in captured.out.splitlines() if item.strip()]


async def test_quiet_activity_change_clears_unchanged(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    first = await status_of(client, alice, store, job_id)
    assert first["activity"] == "working"
    clock.advance(QUIET_S)
    await live_beat(store, job_id, clock)
    quiet = await status_of(client, alice, store, job_id)
    assert quiet["activity"] == "quiet"
    assert quiet["idle_s"] == QUIET_S
    assert protocol.FIELD_UNCHANGED not in quiet


async def test_stalled_message_does_not_stall_job_after_new_progress(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    clock.advance(QUIET_S)
    await mark_stalled(store, job_id, clock)
    clock.advance(100)
    await grow_progress(store, job_id, clock)
    await live_beat(store, job_id, clock)
    view = await status_of(client, alice, store, job_id)
    assert view["activity"] == "working"
    assert view["idle_s"] == 0


def test_wait_two_stalled_jobs_in_one_round_report_both(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123", "def456"],
        interval=10.0,
        timeout=25.0,
        token_path=token_file,
        poll=rounds_poll(
            [
                {"abc123": working_view(), "def456": working_view()},
                {"abc123": stalled_view(), "def456": stalled_view(idle_s=3000)},
            ]
        ),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert wait_lines(captured) == [
        {"id": "abc123", "status": protocol.STATUS_RUNNING, "event": "stalled", "detail": "no steps for 46 min"},
        {"id": "def456", "status": protocol.STATUS_RUNNING, "event": "stalled", "detail": "no steps for 50 min"},
    ]
    assert captured.err.count('"event": "stalled"') == 0


def test_wait_reports_done_and_stalled_in_same_round(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123", "def456"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=rounds_poll(
            [
                {"abc123": working_view(), "def456": working_view()},
                {
                    "abc123": {"status": protocol.STATUS_DONE, "result": "ok"},
                    "def456": stalled_view(idle_s=2760),
                },
            ]
        ),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert wait_lines(captured) == [
        {"id": "abc123", "status": protocol.STATUS_DONE, "event": "done", "result": "ok"},
        {"id": "def456", "status": protocol.STATUS_RUNNING, "event": "stalled", "detail": "no steps for 46 min"},
    ]


def test_wait_first_round_hub_unavailable_still_treats_stalled_as_first_round(capsys, token_file):
    from sa_home_devlab.snapshot import HubUnavailable, wait_command

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=25.0,
        token_path=token_file,
        poll=hub_unavailable_then([HubUnavailable("hub down"), stalled_view()]),
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 124
    assert wait_lines(captured) == [{"id": "abc123", "status": protocol.STATUS_RUNNING}]
    assert captured.err.count('"event": "stalled"') == 1


def test_call_status_passes_peek(monkeypatch):
    from sa_home_devlab import snapshot

    queries: list[tuple[str, dict]] = []

    def fake_call_tool(url, token, name, arguments):
        queries.append((name, arguments))
        return {}

    monkeypatch.setattr(snapshot, "call_tool", fake_call_tool)
    snapshot.call_status("http://hub:8720", "token", "job-1")
    assert queries == [(protocol.TOOL_STATUS, {"id": "job-1", "peek": True})]
