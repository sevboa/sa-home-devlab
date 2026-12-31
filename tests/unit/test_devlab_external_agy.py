from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Sequence
from pathlib import Path

import pytest

from sa_home_devlab.agent.external_agy import (
    CONTAINER_HOME_DIR,
    AgyAgent,
    build_agy_args,
    build_agy_settings,
)
from sa_home_devlab.agent.external_contract import ExternalEvent, ExternalTurnRequest
from sa_home_devlab.agent.external_loop import ExternalAgentLoop
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop_state import AgentStatus
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec


def _python_spawner(script: str):
    async def _spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        return await asyncio.create_subprocess_exec(
            sys.executable,
            "-c",
            script,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )

    return _spawn


def _proc_stop(captured: list[asyncio.subprocess.Process]):
    async def _stop(sig: str) -> None:
        if not captured:
            return
        proc = captured[-1]
        if proc.returncode is not None:
            return
        if sig == "TERM":
            proc.terminate()
        else:
            proc.kill()

    return _stop


@pytest.mark.parametrize(
    ("session_id", "expected_tail"),
    [
        ("", []),
        ("conv-1", ["--conversation", "conv-1"]),
    ],
)
def test_build_agy_args(session_id: str, expected_tail: list[str]) -> None:
    settings = {"permissions": {"deny": ["command(*)"]}}
    args = build_agy_args("model-alpha", settings, session_id)
    assert args == [
        "--model",
        "model-alpha",
        "--settings",
        json.dumps(settings, ensure_ascii=False),
        "--mode",
        "accept-edits",
        "--no-server",
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
        *expected_tail,
    ]


def test_build_agy_args_serializes_dict_settings_and_default_home() -> None:
    settings = build_agy_settings(deny_write_paths=["secret.txt"])
    assert CONTAINER_HOME_DIR == "/home/agent"
    assert "read_file(/home/agent)" in settings["permissions"]["deny"]
    args = build_agy_args("model-alpha", settings)
    idx = args.index("--settings") + 1
    assert json.loads(args[idx]) == settings


def test_build_agy_settings_rules() -> None:
    settings = build_agy_settings(
        "/home/agent",
        deny_write_paths=["secrets/key.txt", "locked_dir"],
        deny_read_paths=["private/env"],
    )
    assert settings == {
        "permissions": {
            "deny": [
                "command(*)",
                "mcp(*)",
                "read_file(/home/agent)",
                "write_file(/home/agent)",
                "read_file(private/env)",
                "write_file(secrets/key.txt)",
                "write_file(locked_dir)",
            ]
        }
    }


@pytest.mark.parametrize(
    ("home_dir", "deny_write", "deny_read"),
    [
        ("", [], []),
        ("/home/*", [], []),
        ("/home/agent", ["dir/*"], []),
        ("/home/agent", [], ["dir/**"]),
    ],
)
def test_build_agy_settings_rejects_invalid_paths(
    home_dir: str,
    deny_write: list[str],
    deny_read: list[str],
) -> None:
    with pytest.raises(ValueError):
        build_agy_settings(home_dir, deny_write_paths=deny_write, deny_read_paths=deny_read)


async def test_agy_agent_parses_stream_and_skips_noise(caplog: pytest.LogCaptureFixture) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c-1", "init": {"model": "model-alpha"}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 0, "state": "DONE", "step_type": "user_input"}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 1, "state": "DONE", "step_type": "system_message"}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 2, "state": "DONE", "step_type": "unknown"}}),
        "not-a-json-line",
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 3, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "при"}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 3, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "вет"}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 3, "state": "DONE", "step_type": "agent_response", "text_delta": "\n", "duration_seconds": 1.5, "usage": {"input_tokens": 100, "cache_read_tokens": 40, "output_tokens": 20, "thinking_tokens": 5}}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 4, "state": "DONE", "step_type": "tool", "tool_name": "write_file", "duration_seconds": 0.4, "tool_info": {"name": "write_file", "parameters": {"Path": "/work/a.py"}}}}),
        json.dumps({"event": "step_update", "step_update": {"conversation_id": "c-1", "step_index": 5, "state": "ERROR", "step_type": "tool", "tool_name": "run_command", "tool_info": {"error": {"message": "denied"}}}}),
        json.dumps({"event": "result", "result": {"conversation_id": "c-1", "status": "SUCCESS", "response": "Готово", "duration_seconds": 2.0, "usage": {"input_tokens": 150, "cache_read_tokens": 60, "output_tokens": 30, "thinking_tokens": 7}}}),
    ]
    script = f"import sys\nfor line in {lines!r}:\n    print(line, flush=True)\n"
    captured: list[asyncio.subprocess.Process] = []
    inner_spawn = _python_spawner(script)

    async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_spawn(argv)
        captured.append(proc)
        return proc

    agent = AgyAgent("model-alpha", build_agy_settings(), spawn, _proc_stop(captured))
    with caplog.at_level("WARNING"):
        events = [event async for event in agent.run_turn(ExternalTurnRequest("задача"))]

    assert [event.kind for event in events] == ["step", "step", "step", "tool", "tool", "result"]
    assert events[0].state == "ACTIVE" and events[0].text == "при"
    assert events[2].state == "DONE" and events[2].text == "привет\n"
    assert events[2].input_tokens == 100 and events[2].cache_read_tokens == 40 and events[2].thinking_tokens == 5
    assert events[3].tool_name == "write_file" and events[3].mutating is True
    assert events[4].state == "ERROR" and events[4].text == "denied" and events[4].mutating is False
    assert events[5].text == "Готово" and events[5].cumulative_usage is True and events[5].cache_read_tokens == 60
    assert "невалидную строку" in caplog.text


@pytest.mark.parametrize(
    ("script", "expected_fragment"),
    [
        (
            'import json; print(json.dumps({"event": "result", "result": {"conversation_id": "c-2", "status": "ERROR", "error": "interrupted"}}), flush=True)',
            "interrupted",
        ),
        (
            'import sys; sys.stderr.write("boom tail\\n"); sys.stderr.flush(); sys.exit(2)',
            "boom tail",
        ),
    ],
)
async def test_agy_agent_error_cases(script: str, expected_fragment: str) -> None:
    captured: list[asyncio.subprocess.Process] = []
    inner_spawn = _python_spawner(script)

    async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_spawn(argv)
        captured.append(proc)
        return proc

    agent = AgyAgent("model-alpha", build_agy_settings(), spawn, _proc_stop(captured))
    events = [event async for event in agent.run_turn(ExternalTurnRequest("задача"))]
    assert len(events) == 1
    assert events[0].kind == "error"
    assert expected_fragment in events[0].text


async def test_agy_agent_handles_megabyte_line() -> None:
    script = (
        "import json\n"
        "big = 'x' * (2 * 1024 * 1024)\n"
        "print(json.dumps({'event': 'result', 'result': {'conversation_id': 'c-big', 'status': 'SUCCESS', 'response': big}}), flush=True)\n"
    )
    captured: list[asyncio.subprocess.Process] = []
    inner_spawn = _python_spawner(script)

    async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_spawn(argv)
        captured.append(proc)
        return proc

    agent = AgyAgent("model-alpha", build_agy_settings(), spawn, _proc_stop(captured))
    events = [event async for event in agent.run_turn(ExternalTurnRequest("задача"))]
    assert len(events) == 1
    assert events[0].kind == "result"
    assert len(events[0].text) == 2 * 1024 * 1024


async def test_agy_agent_writes_large_prompt_via_stdin_and_handles_early_exit() -> None:
    large_prompt = "z" * (200 * 1024)
    echo_script = (
        "import json, sys\n"
        "text = sys.stdin.read()\n"
        "print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': str(len(text))}}), flush=True)\n"
    )
    captured: list[asyncio.subprocess.Process] = []
    inner_echo = _python_spawner(echo_script)

    async def spawn_echo(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_echo(argv)
        captured.append(proc)
        return proc

    agent = AgyAgent("model-alpha", build_agy_settings(), spawn_echo, _proc_stop(captured))
    events = [event async for event in agent.run_turn(ExternalTurnRequest(large_prompt))]
    assert len(events) == 1
    assert events[0].kind == "result"
    assert events[0].text == str(len(large_prompt))

    exit_script = "import sys; sys.stdin.close(); sys.exit(1)"
    inner_dead = _python_spawner(exit_script)

    async def spawn_dead(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_dead(argv)
        captured.append(proc)
        return proc

    dead_agent = AgyAgent("model-alpha", build_agy_settings(), spawn_dead, _proc_stop(captured))
    dead_events = [event async for event in dead_agent.run_turn(ExternalTurnRequest(large_prompt))]
    assert len(dead_events) == 1
    assert dead_events[0].kind == "error"


async def test_agy_agent_waits_for_exit_after_result() -> None:
    captured: list[asyncio.subprocess.Process] = []
    script = (
        "import json, time\n"
        "print(json.dumps({'event': 'result', 'result': {'status': 'SUCCESS', 'response': 'ok'}}), flush=True)\n"
        "time.sleep(0.05)\n"
    )
    inner_spawn = _python_spawner(script)

    async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_spawn(argv)
        captured.append(proc)
        return proc

    agent = AgyAgent(
        "model-alpha", build_agy_settings(), spawn, _proc_stop(captured), stop_grace_s=1.0
    )
    stream = agent.run_turn(ExternalTurnRequest("задача"))
    event = await anext(stream)
    assert event.kind == "result"
    await stream.aclose()
    assert len(captured) == 1
    assert captured[0].returncode == 0


async def test_external_loop_accounts_error_usage(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    guard = FinishGuard(sandbox, AgentSpec(), task="задача")
    agent = _StubAgent(
        [
            [
                ExternalEvent(
                    kind="error",
                    state="ERROR",
                    text="interrupted",
                    input_tokens=120,
                    cache_read_tokens=40,
                    output_tokens=30,
                    cumulative_usage=True,
                )
            ]
        ]
    )
    loop = ExternalAgentLoop(agent, guard)
    result = await loop.run("задача")
    assert result.status == AgentStatus.MODEL_FAILED
    assert result.tokens_in == 120
    assert result.tokens_out == 30
    assert result.cache_read_tokens == 40


async def test_external_loop_delete_missing_and_partial_on_change(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    sandbox = LocalSandbox(work)
    changes: list[str] = []

    async def delete_file(rel_path: str) -> None:
        raise FileNotFoundError(rel_path)

    async def on_change(label: str) -> None:
        changes.append(label)

    guard = FinishGuard(sandbox, AgentSpec(allow_no_changes=True), task="задача")
    agent = _StubAgent(
        [
            [ExternalEvent(kind="result", state="DONE", text="DEVLAB_DELETE: gone.txt\nDEVLAB_DELETE: ../bad.txt")],
            [ExternalEvent(kind="result", state="DONE", text="DEVLAB_DELETE: gone.txt\nГотово")],
        ]
    )
    loop = ExternalAgentLoop(agent, guard, on_change=on_change, delete_file=delete_file)
    result = await loop.run("задача")
    assert result.status == AgentStatus.FINISHED
    assert changes == ["delete: gone.txt", "delete: gone.txt"]


@pytest.mark.parametrize("ignore_sigterm", [False, True])
async def test_agy_agent_uses_stop_callback(ignore_sigterm: bool) -> None:
    signals: list[str] = []
    handler = "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if ignore_sigterm else ""
    script = (
        "import json, signal, time\n"
        f"{handler}\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': 'a'}}), flush=True)\n"
        "time.sleep(30)\n"
    )
    inner_spawn = _python_spawner(script)
    captured: list[asyncio.subprocess.Process] = []

    async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_spawn(argv)
        captured.append(proc)
        return proc

    async def stop(sig: str) -> None:
        signals.append(sig)
        if sig == "TERM":
            captured[0].terminate()
        else:
            captured[0].kill()

    agent = AgyAgent("model-alpha", build_agy_settings(), spawn, stop, stop_grace_s=0.1)
    stream = agent.run_turn(ExternalTurnRequest("задача"))
    first = await anext(stream)
    assert first.kind == "step"
    await stream.aclose()
    assert signals == (["TERM", "KILL"] if ignore_sigterm else ["TERM"])
    assert captured[0].returncode is not None


async def test_agy_agent_logs_and_returns_if_kill_times_out(
    caplog: pytest.LogCaptureFixture,
) -> None:
    signals: list[str] = []
    script = (
        "import json, time\n"
        "print(json.dumps({'event': 'step_update', 'step_update': {'step_index': 1, 'state': 'ACTIVE', 'step_type': 'agent_response', 'text_delta': 'a'}}), flush=True)\n"
        "time.sleep(30)\n"
    )
    inner_spawn = _python_spawner(script)
    captured: list[asyncio.subprocess.Process] = []

    async def spawn(argv: Sequence[str]) -> asyncio.subprocess.Process:
        proc = await inner_spawn(argv)
        captured.append(proc)
        return proc

    async def noop_stop(sig: str) -> None:
        signals.append(sig)

    agent = AgyAgent("model-alpha", build_agy_settings(), spawn, noop_stop, stop_grace_s=0.05)
    stream = agent.run_turn(ExternalTurnRequest("задача"))
    first = await anext(stream)
    assert first.kind == "step"
    try:
        with caplog.at_level("WARNING"):
            await asyncio.wait_for(stream.aclose(), timeout=1.0)
        assert signals == ["TERM", "KILL"]
        assert "KILL" in caplog.text
    finally:
        if captured and captured[0].returncode is None:
            captured[0].kill()
            await captured[0].wait()


class _StubAgent:
    def __init__(self, turns: list[list[ExternalEvent]]) -> None:
        self._turns = list(turns)
        self.prompts: list[str] = []

    async def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
        self.prompts.append(request.prompt)
        for event in self._turns.pop(0):
            yield event


async def test_external_loop_delete_marker_before_guard(tmp_path: Path) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "old.txt").write_text("stale", encoding="utf-8")
    sandbox = LocalSandbox(work)
    order: list[str] = []

    async def delete_file(rel_path: str) -> None:
        order.append(f"delete:{rel_path}")
        (work / rel_path).unlink()

    async def on_change(label: str) -> None:
        order.append(f"change:{label}")

    guard = FinishGuard(sandbox, AgentSpec(), task="удали old.txt")
    agent = _StubAgent(
        [[ExternalEvent(kind="result", state="DONE", text="DEVLAB_DELETE: old.txt\nУдалил.", session_id="s-1")]]
    )
    loop = ExternalAgentLoop(agent, guard, on_change=on_change, delete_file=delete_file)
    result = await loop.run("удали old.txt")
    assert result.status == AgentStatus.FINISHED
    assert not (work / "old.txt").exists()
    assert order == ["delete:old.txt", "change:delete: old.txt"]


@pytest.mark.parametrize("bad_path", ["/etc/passwd", "../outside.txt", "."])
async def test_external_loop_rejects_invalid_delete_path(tmp_path: Path, bad_path: str) -> None:
    work = tmp_path / "work"
    work.mkdir()
    (work / "ok.txt").write_text("keep", encoding="utf-8")
    sandbox = LocalSandbox(work)
    deleted: list[str] = []

    async def delete_file(rel_path: str) -> None:
        deleted.append(rel_path)

    guard = FinishGuard(sandbox, AgentSpec(allow_no_changes=True), task="задача")
    agent = _StubAgent(
        [
            [ExternalEvent(kind="result", state="DONE", text=f"DEVLAB_DELETE: {bad_path}", session_id="s-1")],
            [ExternalEvent(kind="result", state="DONE", text="Готово без удаления", session_id="s-1")],
        ]
    )
    loop = ExternalAgentLoop(agent, guard, delete_file=delete_file)
    result = await loop.run("задача")
    assert result.status == AgentStatus.FINISHED
    assert deleted == []
    assert len(agent.prompts) == 2
    assert "отклонено" in agent.prompts[1].lower()
