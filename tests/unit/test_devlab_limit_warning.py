from __future__ import annotations

import json

import pytest

import tests.unit.test_devlab_status_activity as _status_activity
from sa_home_devlab import protocol
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.snapshot import wait_command
from tests.unit.support import hub_mcp_env
from tests.unit.support.hub_mcp_env import MODEL, PROJECT, call, register
from tests.unit.test_devlab_hub_events import CLIENT, TASK, RecordingEmitter
from tests.unit.test_devlab_status_activity import (
    FakeClock,
    sequenced_poll,
    start_agent,
    status_of,
)
from tests.unit.test_devlab_watch_wait import FakeSettings, SteadyClock, wait_lines

alice = hub_mcp_env.alice
client = hub_mcp_env.client
store = hub_mcp_env.store
clock = _status_activity.clock
token_file = _status_activity.token_file

STEPS_LIMIT = {"segment_steps": 42, "max_steps": 60}
TOKENS_LIMIT = {"segment_tokens": 700000, "max_tokens": 1000000}


async def note_live(store, job_id: str, clock: FakeClock, **fields) -> None:
    await store.queue.observation.note_live({job_id: fields}, now=clock.now())


class RecordingSender:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []

    async def send(self, chat_id: str, event_id: str, text: str) -> bool:
        self.sent.append((chat_id, event_id, text))
        return True


async def running_job(queue):
    job = await queue.submit(CLIENT, PROJECT, MODEL, TASK)
    await queue.dispatch.claim("pc", [MODEL])
    await queue.post_from_executor(job.id, protocol.MSG_STARTED, executor="pc")
    return job


@pytest.fixture
async def emitter_store(tmp_path):
    emitter = RecordingEmitter()
    hub_store = HubStore(tmp_path, emitter=emitter)
    await hub_store.open()
    await hub_store.queue.projects.add(PROJECT)
    yield hub_store, emitter
    await hub_store.close()


async def test_status_shows_segment_limits_and_near_limit(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, **STEPS_LIMIT, **TOKENS_LIMIT)
    view = await status_of(client, alice, store, job_id)
    assert view["segment_steps"] == 42
    assert view["max_steps"] == 60
    assert view["max_tokens"] == 1000000
    assert view["near_limit"] == ["steps", "tokens"]


async def test_status_without_near_limit_below_threshold(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, segment_steps=41, max_steps=60)
    view = await status_of(client, alice, store, job_id)
    assert "near_limit" not in view


@pytest.mark.parametrize(
    ("limits", "steps"),
    [({"segment_steps": 1000, "max_steps": 0}, 1000), ({"segment_steps": 42}, 42)],
    ids=["zero_limit", "old_executor_no_fields"],
)
async def test_no_near_limit_without_usable_limit(client, store, alice, clock, limits, steps):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, **limits)
    view = await status_of(client, alice, store, job_id)
    assert "near_limit" not in view


@pytest.mark.parametrize("crane", [True, False], ids=["crane", "plain_question"])
async def test_status_marks_crane_question(client, store, alice, clock, crane):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    payload = {protocol.PAYLOAD_TEXT: "исчерпан лимит шагов"}
    if crane:
        payload[protocol.PAYLOAD_CRANE] = True
    await store.queue.post_from_executor(job_id, protocol.MSG_QUESTION, payload, executor="pc")
    view = await status_of(client, alice, store, job_id)
    assert view["status"] == protocol.STATUS_WAITING_OWNER
    if crane:
        assert view["crane"] is True
    else:
        assert "crane" not in view


@pytest.mark.parametrize("crane", [True, False], ids=["crane", "plain_question"])
async def test_devlab_list_rows_mark_crane_question(client, store, alice, clock, crane):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    payload = {protocol.PAYLOAD_TEXT: "исчерпан лимит шагов"}
    if crane:
        payload[protocol.PAYLOAD_CRANE] = True
    await store.queue.post_from_executor(job_id, protocol.MSG_QUESTION, payload, executor="pc")
    _, listed = await call(client, alice, protocol.TOOL_LIST)
    [row] = [job for job in listed["jobs"] if job["id"] == job_id]
    if crane:
        assert row["crane"] is True
    else:
        assert "crane" not in row


async def test_segment_limit_fields_do_not_break_unchanged(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, **STEPS_LIMIT)
    first = await status_of(client, alice, store, job_id)
    assert first["near_limit"] == ["steps"]
    _, second = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert second[protocol.FIELD_UNCHANGED] is True
    await note_live(store, job_id, clock, **STEPS_LIMIT, **TOKENS_LIMIT)
    _, third = await call(client, alice, protocol.TOOL_STATUS, id=job_id)
    assert third["near_limit"] == ["steps", "tokens"]
    assert protocol.FIELD_UNCHANGED not in third


async def test_limit_warning_bus_event_once(emitter_store):
    hub_store, emitter = emitter_store
    job = await running_job(hub_store.queue)
    await hub_store.queue.observation.note_live({job.id: dict(STEPS_LIMIT)})
    warnings = [e for e in emitter.events if e[1].get("kind") == "limit_warning"]
    assert len(warnings) == 1
    payload = warnings[0][1]
    assert payload["job_id"] == job.id
    assert payload["level"] == protocol.LEVEL_LOW
    assert payload["text"] == "шаги 42/60"
    await hub_store.queue.observation.note_live({job.id: dict(STEPS_LIMIT)})
    assert len([e for e in emitter.events if e[1].get("kind") == "limit_warning"]) == 1


async def test_limit_warning_bus_event_for_tokens(emitter_store):
    hub_store, emitter = emitter_store
    job = await running_job(hub_store.queue)
    await hub_store.queue.observation.note_live({job.id: dict(TOKENS_LIMIT)})
    [warning] = [e for e in emitter.events if e[1].get("kind") == "limit_warning"]
    assert warning[1]["text"] == "токены 700000/1000000"


async def test_inbox_shows_limit_warning(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, **STEPS_LIMIT)
    _, inbox = await call(client, alice, protocol.TOOL_INBOX)
    kinds = [message["kind"] for message in inbox["messages"]]
    assert "limit_warning" in kinds


async def test_chat_subscriber_receives_limit_warning(tmp_path):
    sender = RecordingSender()
    chat_store = HubStore(tmp_path)
    await chat_store.open()
    await chat_store.queue.projects.add(PROJECT)
    try:
        job = await running_job(chat_store.queue)
        await chat_store.watches.watch("chat1", [job.id])
        chat_store.queue.events.attach_chat_sender(sender)
        await chat_store.queue.observation.note_live({job.id: dict(STEPS_LIMIT)})
        await chat_store.queue.observation.note_live({job.id: dict(TOKENS_LIMIT)})
    finally:
        await chat_store.close()
    assert [text for _, _, text in sender.sent] == [
        f"[devlab] {job.id}: близко к лимиту — шаги 42/60",
        f"[devlab] {job.id}: близко к лимиту — токены 700000/1000000",
    ]
    assert len({event_id for _, event_id, _ in sender.sent}) == 2


def crane_view(crane: bool) -> dict:
    view = {"status": protocol.STATUS_WAITING_OWNER, "question": "исчерпан лимит шагов"}
    if crane:
        view["crane"] = True
    return view


@pytest.mark.parametrize("crane", [True, False], ids=["crane", "plain_question"])
def test_wait_reports_crane_or_question(capsys, token_file, crane):
    wait_clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([crane_view(crane)]),
        sleep=wait_clock.sleep,
        clock=wait_clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line == {
        "id": "abc123",
        "status": protocol.STATUS_WAITING_OWNER,
        "event": "crane" if crane else "question",
        "detail": "исчерпан лимит шагов",
    }


def limit_view(near_limit: list[str], **fields) -> dict:
    return {
        "status": protocol.STATUS_RUNNING,
        "activity": "working",
        "near_limit": near_limit,
        **fields,
    }


STEPS_VIEW = limit_view(["steps"], segment_steps=42, max_steps=60)
BOTH_VIEW = limit_view(["steps", "tokens"], segment_steps=42, max_steps=60, **TOKENS_LIMIT)
WORKING_VIEW = {"status": protocol.STATUS_RUNNING, "activity": "working"}


def test_wait_reports_limit_event_when_resource_appears(capsys, token_file):
    wait_clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([WORKING_VIEW, STEPS_VIEW]),
        sleep=wait_clock.sleep,
        clock=wait_clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line == {
        "id": "abc123",
        "status": protocol.STATUS_RUNNING,
        "event": "limit",
        "detail": "steps 42/60",
    }


def test_wait_reports_all_limit_resources_in_one_line(capsys, token_file):
    wait_clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([WORKING_VIEW, BOTH_VIEW]),
        sleep=wait_clock.sleep,
        clock=wait_clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line["detail"] == "steps 42/60, tokens 700000/1000000"


def test_wait_limit_from_first_round_goes_to_stderr_once(capsys, token_file):
    wait_clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=25.0,
        token_path=token_file,
        poll=lambda url, token, job_id: STEPS_VIEW,
        sleep=wait_clock.sleep,
        clock=wait_clock,
    )
    captured = capsys.readouterr()
    assert code == 124
    assert wait_lines(captured) == [{"id": "abc123", "status": protocol.STATUS_RUNNING}]
    assert captured.err.count('"event": "limit"') == 1


async def test_segment_steps_growth_keeps_near_limit_and_unchanged(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, segment_steps=42, max_steps=60)
    first = await status_of(client, alice, store, job_id)
    assert first["near_limit"] == ["steps"]
    await note_live(store, job_id, clock, segment_steps=43, max_steps=60)
    second = await status_of(client, alice, store, job_id)
    assert second["near_limit"] == ["steps"]
    assert second[protocol.FIELD_UNCHANGED] is True


@pytest.mark.parametrize(
    ("steps_sequence", "expected_warnings"),
    [((42, 50), 1), ((50, 3, 42), 2), ((50, 45), 2)],
    ids=["single_crossing", "new_segment_then_crossing", "extended_limit_crossing_again"],
)
async def test_limit_warning_count_for_steps_series(emitter_store, steps_sequence, expected_warnings):
    hub_store, emitter = emitter_store
    job = await running_job(hub_store.queue)
    for steps in steps_sequence:
        await hub_store.queue.observation.note_live(
            {job.id: {"segment_steps": steps, "max_steps": 60}}
        )
    warnings = [e for e in emitter.events if e[1].get("kind") == "limit_warning"]
    assert len(warnings) == expected_warnings


async def test_tokens_warning_recalc_when_limit_extended(emitter_store):
    hub_store, emitter = emitter_store
    job = await running_job(hub_store.queue)
    await hub_store.queue.observation.note_live(
        {job.id: {"segment_tokens": 700000, "max_tokens": 1000000}}
    )
    await hub_store.queue.observation.note_live(
        {job.id: {"segment_tokens": 700000, "max_tokens": 2000000}}
    )
    await hub_store.queue.observation.note_live(
        {job.id: {"segment_tokens": 1400000, "max_tokens": 2000000}}
    )
    warnings = [e for e in emitter.events if e[1].get("kind") == "limit_warning"]
    assert len(warnings) == 2


async def test_hub_restart_does_not_repeat_warning(tmp_path):
    first_store = HubStore(tmp_path, emitter=RecordingEmitter())
    await first_store.open()
    await first_store.queue.projects.add(PROJECT)
    try:
        job = await running_job(first_store.queue)
        await first_store.queue.observation.note_live({job.id: dict(STEPS_LIMIT)})
    finally:
        await first_store.close()
    second_emitter = RecordingEmitter()
    second_store = HubStore(tmp_path, emitter=second_emitter)
    await second_store.open()
    try:
        await second_store.queue.observation.note_live({job.id: dict(STEPS_LIMIT)})
        warnings = [e for e in second_emitter.events if e[1].get("kind") == "limit_warning"]
    finally:
        await second_store.close()
    assert warnings == []


async def test_inbox_limit_warning_payload(client, store, alice, clock):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, **STEPS_LIMIT)
    _, inbox = await call(client, alice, protocol.TOOL_INBOX)
    [warning] = [message for message in inbox["messages"] if message["kind"] == "limit_warning"]
    assert warning["payload"] == {"resource": "steps", "used": 42, "max": 60}


@pytest.mark.parametrize(
    ("message", "expected_status"),
    [
        (protocol.MSG_QUESTION, protocol.STATUS_WAITING_OWNER),
        (protocol.MSG_DONE, protocol.STATUS_DONE),
    ],
    ids=["waiting_owner", "done"],
)
async def test_near_limit_only_for_running_job(client, store, alice, clock, message, expected_status):
    await register(client, store, alice)
    job_id = await start_agent(client, alice, store)
    await note_live(store, job_id, clock, **STEPS_LIMIT)
    await store.queue.post_from_executor(
        job_id, message, {protocol.PAYLOAD_TEXT: "текст"}, executor="pc"
    )
    view = await status_of(client, alice, store, job_id)
    assert view["status"] == expected_status
    assert "near_limit" not in view


def test_wait_steps_from_first_round_then_tokens_appear(capsys, token_file):
    wait_clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["abc123"],
        interval=10.0,
        timeout=60.0,
        token_path=token_file,
        poll=sequenced_poll([STEPS_VIEW, BOTH_VIEW]),
        sleep=wait_clock.sleep,
        clock=wait_clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line["detail"] == "steps 42/60, tokens 700000/1000000"
    assert captured.err.count('"event": "limit"') == 1
