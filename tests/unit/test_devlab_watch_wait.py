from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.snapshot import HubUnavailable, SnapshotError

HUB_URL = "http://hub.local:8720"
TOKEN = "dlh_test_token_abc"
CLIENT_ID = "test-node"
WAIT_TIMEOUT = 60.0


class FakeSettings:
    def __init__(self, hub_url=HUB_URL, node_id=CLIENT_ID):
        self.devlab_hub = type("HubCfg", (), {"hub_node": "hub.local", "port": 8720})()
        self.node = type("NodeCfg", (), {"id": node_id})()
        self.swarm = type("SwarmCfg", (), {"token": "swarm-token"})()


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n")
    return str(path)


class SteadyClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def wait_lines(captured) -> list[dict]:
    return [json.loads(line) for line in captured.out.splitlines() if line.strip()]


def test_wait_wakes_on_first_event_of_two_running_jobs(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    statuses = {
        "job-a": {"status": "running"},
        "job-b": {"status": "done", "result": "ok"},
    }

    def fake_poll(url, token, job_id):
        return statuses.get(str(job_id), {"status": "running"})

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-a", "job-b"],
        interval=10.0,
        timeout=30.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = wait_lines(captured)
    assert line["id"] == "job-b"
    assert line["event"] == "done"


def test_wait_done_job_reports_done_event(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    def fake_poll(url, token, job_id):
        return {"status": "done", "result": "ok"}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-1"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = wait_lines(captured)
    assert line["id"] == "job-1"
    assert line["event"] == "done"


def test_wait_question_event_carries_question_detail(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    question = "Выбрать вариант A или B?"

    def fake_poll(url, token, job_id):
        return {"status": "waiting_owner", "question": question}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-ask"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = wait_lines(captured)
    assert line["event"] == "question"
    assert line["detail"] == question


def test_wait_failed_event_carries_reason_detail(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    reason = "тест упал: exit 1"

    def fake_poll(url, token, job_id):
        return {"status": "failed", "reason": reason}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-1"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = wait_lines(captured)
    assert line["event"] == "failed"
    assert line["detail"] == reason


def test_wait_stopped_event_without_reason_has_no_detail(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    def fake_poll(url, token, job_id):
        return {"status": "stopped"}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-1"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = wait_lines(captured)
    assert line["event"] == "stopped"
    assert "detail" not in line


def test_wait_keeps_waiting_while_queued(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    replies = [{"status": "queued"}, {"status": "done", "result": "ok"}]
    calls = {"n": 0}

    def fake_poll(url, token, job_id):
        calls["n"] += 1
        return replies[min(calls["n"], len(replies)) - 1]

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-1"],
        interval=5.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    (line,) = wait_lines(captured)
    assert line["event"] == "done"


def test_wait_timeout_prints_status_line_per_job(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    def fake_poll(url, token, job_id):
        return {"status": "running"}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-a", "job-b"],
        interval=5.0,
        timeout=5.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 124
    lines = wait_lines(captured)
    assert len(lines) == 2
    assert {line["id"] for line in lines} == {"job-a", "job-b"}
    assert all(line["status"] == "running" for line in lines)


def test_wait_unknown_job_id_errors_with_its_name(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    def fake_poll(url, token, job_id):
        if job_id == "job-x":
            raise SnapshotError("хаб: задание job-x не найдено")
        return {"status": "running"}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-x", "job-y"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "job-x" in captured.err


def test_wait_deduplicates_repeated_ids(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    seen: list[str] = []

    def fake_poll(url, token, job_id):
        seen.append(job_id)
        return {"status": "running"}

    clock = SteadyClock()
    code = wait_command(
        FakeSettings(),
        ["job-1", "job-1", "job-2"],
        interval=5.0,
        timeout=5.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=clock.sleep,
        clock=clock,
    )
    assert code == 124
    assert set(map(str, seen)) == {"job-1", "job-2"}
    job_one_polls = sum(1 for job_id in seen if str(job_id) == "job-1")
    job_two_polls = sum(1 for job_id in seen if str(job_id) == "job-2")
    assert job_one_polls == job_two_polls
    assert job_one_polls > 0


def test_watch_polls_until_timeout_on_empty_inbox(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        calls["n"] += 1
        return {"messages": [], "cursor": 0}

    def clock():
        return calls["n"] * 10.0

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=30.0,
        kinds=None,
        jobs=["job-1"],
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=clock,
    )
    assert code == 0
    assert calls["n"] >= 3


def test_watch_queries_inbox_per_job(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    queries: list[dict] = []

    def fake_call(url, token, tool_name, arguments):
        queries.append(arguments)
        return {"messages": [], "cursor": 0}

    def clock():
        return len(queries) * 10.0

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=20.0,
        kinds=None,
        jobs=["job-a", "job-b"],
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=clock,
    )
    assert code == 0
    assert {query.get("job_id") for query in queries} == {"job-a", "job-b"}


def test_watch_keeps_polling_after_events_until_timeout(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "messages": [
                    {"seq": 1, "job_id": "job-1", "kind": "done", "payload": {"result": "ok"}, "read": False}
                ],
                "cursor": 1,
            }
        return {"messages": [], "cursor": 1}

    def clock():
        return calls["n"] * 10.0

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=30.0,
        kinds=None,
        jobs=["job-1"],
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "job-1" in captured.out
    assert calls["n"] >= 4


def test_watch_full_page_then_empty_keeps_waiting_until_timeout(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    messages = [
        {"seq": seq, "job_id": "job-1", "kind": "question", "payload": {"text": "q"}, "read": False}
        for seq in range(100)
    ]
    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        calls["n"] += 1
        if calls["n"] <= 2:
            return {"messages": messages, "cursor": 100}
        return {"messages": [], "cursor": 100}

    clock = SteadyClock()
    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=25.0,
        kinds=None,
        jobs=["job-1"],
        token_path=token_file,
        call=fake_call,
        sleep=clock.sleep,
        clock=clock,
    )
    assert code == 0
    assert calls["n"] >= 3


def test_watch_unknown_job_id_errors_with_hub_message(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    def fake_call(url, token, tool_name, arguments):
        raise SnapshotError("хаб: задание job-x не найдено")

    code = watch_command(
        FakeSettings(),
        interval=1.0,
        timeout=60.0,
        kinds=None,
        jobs=["job-x"],
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "job-x" in captured.err


def test_watch_hub_unavailable_three_times_gives_error_code(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    def fake_call(url, token, tool_name, arguments):
        raise HubUnavailable("connection refused")

    code = watch_command(
        FakeSettings(),
        interval=1.0,
        timeout=60.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "хаб недоступен" in captured.err


def test_watch_prints_only_unread_messages(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        calls["n"] += 1
        if calls["n"] == 1:
            return {
                "messages": [
                    {"seq": 1, "job_id": "job-1", "kind": "done", "payload": {"result": "ok"}, "read": True},
                    {
                        "seq": 2,
                        "job_id": "job-1",
                        "kind": "question",
                        "payload": {"text": "?"},
                        "read": False,
                    },
                ],
                "cursor": 2,
            }
        return {"messages": [], "cursor": 2}

    def clock():
        return calls["n"] * 10.0

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=30.0,
        kinds=None,
        jobs=["job-1"],
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert calls["n"] >= 3
    (line,) = [json.loads(item) for item in captured.out.splitlines() if item.strip()]
    assert line["kind"] == "question"


def test_watch_without_ids_queries_whole_history_at_start(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    queries: list[dict] = []

    def fake_call(url, token, tool_name, arguments):
        queries.append(arguments)
        return {"messages": [], "cursor": 0}

    def clock():
        return len(queries) * 10.0

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=20.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=clock,
    )
    assert code == 0
    assert "job_id" not in queries[0]


@pytest.mark.asyncio
async def test_ctl_wait_passes_all_ids_to_wait_command():
    import argparse
    from unittest.mock import AsyncMock, MagicMock, patch

    from sa_home_node.plugins import CtlContext
    from sa_home_node.proto.endpoints import UnixEndpoint

    from sa_home_devlab.ctl import CTL_COMMANDS

    ctx = CtlContext(
        config=MagicMock(),
        endpoint=UnixEndpoint(path=Path("/tmp/test.sock")),
        token=TOKEN,
        call=AsyncMock(return_value={}),
    )
    cmd = CTL_COMMANDS[0]
    parser = argparse.ArgumentParser()
    cmd.add_arguments(parser)
    args = parser.parse_args(["wait", "job-1", "job-2", "--timeout", str(WAIT_TIMEOUT)])
    with patch("sa_home_devlab.ctl.snapshot.wait_command", return_value=0) as mock_wait:
        code = await cmd.run(ctx, args)
    assert code == 0
    (settings, job_ids) = mock_wait.call_args[0]
    assert job_ids == ["job-1", "job-2"]


def inbox_page(count: int, first_seq: int, read: bool) -> dict[str, Any]:
    messages = [
        {
            "seq": first_seq + offset,
            "job_id": "job-1",
            "kind": "done",
            "payload": {"result": "ok"},
            "read": read,
        }
        for offset in range(count)
    ]
    return {"messages": messages, "cursor": first_seq + count - 1}


def test_watch_without_ids_acks_last_printed_seq_across_pages(capsys, token_file):
    from sa_home_devlab.snapshot import WATCH_PAGE, watch_command

    pages = [inbox_page(WATCH_PAGE, 1, read=False), inbox_page(3, WATCH_PAGE + 1, read=True)]
    acks: list[dict[str, Any]] = []
    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        if tool_name == protocol.TOOL_ACK:
            acks.append(arguments)
            return {"ok": True}
        calls["n"] += 1
        if calls["n"] <= len(pages):
            return pages[calls["n"] - 1]
        return {"messages": [], "cursor": WATCH_PAGE + 3}

    clock = SteadyClock()
    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=60.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=clock.sleep,
        clock=clock,
    )
    captured = capsys.readouterr()
    assert code == 0
    printed_seqs = [line["seq"] for line in wait_lines(captured)]
    assert printed_seqs == list(range(1, WATCH_PAGE + 1))
    assert acks and acks[-1]["upto"] == WATCH_PAGE


def test_watch_with_ids_does_not_ack(capsys, token_file):
    from sa_home_devlab.snapshot import WATCH_PAGE, watch_command

    pages = [inbox_page(WATCH_PAGE, 1, read=False), inbox_page(3, WATCH_PAGE + 1, read=True)]
    acks: list[dict[str, Any]] = []
    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        if tool_name == protocol.TOOL_ACK:
            acks.append(arguments)
            return {"ok": True}
        calls["n"] += 1
        if calls["n"] <= len(pages):
            return pages[calls["n"] - 1]
        return {"messages": [], "cursor": WATCH_PAGE + 3}

    clock = SteadyClock()
    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=60.0,
        kinds=None,
        jobs=["job-1"],
        token_path=token_file,
        call=fake_call,
        sleep=clock.sleep,
        clock=clock,
    )
    assert code == 0
    assert acks == []


def test_watch_next_page_without_sleep_after_full_page(capsys, token_file):
    from sa_home_devlab.snapshot import WATCH_PAGE, watch_command

    events: list[tuple[str, dict[str, Any]]] = []
    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        if tool_name == protocol.TOOL_ACK:
            events.append(("ack", arguments))
            return {"ok": True}
        calls["n"] += 1
        events.append(("inbox", arguments))
        if calls["n"] == 1:
            return inbox_page(WATCH_PAGE, 1, read=False)
        if calls["n"] == 2:
            return inbox_page(1, WATCH_PAGE + 1, read=False)
        return {"messages": [], "cursor": WATCH_PAGE + 1}

    def fake_sleep(seconds):
        events.append(("sleep", {"seconds": seconds}))
        clock.sleep(seconds)

    clock = SteadyClock()
    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=60.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=fake_sleep,
        clock=clock,
    )
    assert code == 0
    assert events[0] == ("inbox", {"since": 0, "unread": False, "limit": WATCH_PAGE})
    assert events[1] == ("inbox", {"since": WATCH_PAGE, "unread": False, "limit": WATCH_PAGE})


def test_watch_timeout_during_paging_exits_with_zero(capsys, token_file):
    from sa_home_devlab.snapshot import WATCH_PAGE, watch_command

    calls = {"n": 0}

    def fake_call(url, token, tool_name, arguments):
        calls["n"] += 1
        return inbox_page(WATCH_PAGE, (calls["n"] - 1) * WATCH_PAGE + 1, read=False)

    def clock():
        return calls["n"] * 10.0

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=30.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=lambda seconds: None,
        clock=clock,
    )
    assert code == 0
    assert calls["n"] <= 6


class PagingClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def tick(self, seconds: float) -> None:
        self.now += seconds

    def __call__(self) -> float:
        return self.now


def test_watch_last_sleep_not_longer_than_timeout_remainder(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    clock = PagingClock()
    sleeps: list[tuple[float, float]] = []

    def fake_call(url, token, tool_name, arguments):
        clock.tick(5.0)
        return {"messages": [], "cursor": 0}

    def fake_sleep(seconds):
        sleeps.append((clock.now, seconds))
        clock.tick(seconds)

    code = watch_command(
        FakeSettings(),
        interval=10.0,
        timeout=25.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=fake_sleep,
        clock=clock,
    )
    assert code == 0
    assert sleeps and all(
        seconds <= min(10.0, 25.0 - before) for before, seconds in sleeps
    )
    assert sleeps[-1][1] == 25.0 - sleeps[-1][0]


def test_watch_repeated_job_ids_do_not_duplicate_queries_or_lines(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    queries: list[dict[str, Any]] = []
    seq_by_job = {"job-1": 11, "job-2": 22}

    def fake_call(url, token, tool_name, arguments):
        queries.append(arguments)
        job_id = arguments.get(protocol.FIELD_JOB_ID)
        seq = seq_by_job[job_id]
        message = {
            "seq": seq,
            "job_id": job_id,
            "kind": "done",
            "payload": {"result": "ok"},
            "read": False,
        }
        return {"messages": [message], "cursor": seq}

    clock = SteadyClock()
    code = watch_command(
        FakeSettings(),
        interval=5.0,
        timeout=20.0,
        kinds=None,
        jobs=["job-1", "job-1", "job-2"],
        token_path=token_file,
        call=fake_call,
        sleep=clock.sleep,
        clock=clock,
    )
    assert code == 0
    assert [query.get(protocol.FIELD_JOB_ID) for query in queries][:2] == ["job-1", "job-2"]
    printed = wait_lines(capsys.readouterr())
    assert [line["job_id"] for line in printed][:2] == ["job-1", "job-2"]
