from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

from sa_home_devlab.agent.external_contract import ExternalEvent, ExternalTurnRequest

log = logging.getLogger(__name__)

DEFAULT_COMMAND = "agy"
DEFAULT_STOP_GRACE_S = 10.0
READ_CHUNK_BYTES = 65536
STDERR_TAIL_BYTES = 4096
STDERR_TAIL_CHARS = 1000
IGNORED_STEP_TYPES = frozenset({"user_input", "system_message", "unknown"})
MUTATING_TOOLS = frozenset({"write_file", "edit_file"})

SpawnProcess = Callable[[Sequence[str]], Awaitable[asyncio.subprocess.Process]]


def _validate_exact_path(path: str | Path, label: str) -> str:
    text = str(path).strip()
    if not text:
        raise ValueError(f"пустой путь для {label}")
    if "*" in text:
        raise ValueError(f"путь со звёздочкой недопустим для {label}: {text!r}")
    return text


def build_agy_settings(
    home_dir: str | Path,
    deny_write_paths: Sequence[str | Path] = (),
    deny_read_paths: Sequence[str | Path] = (),
) -> dict[str, Any]:
    home_path = _validate_exact_path(home_dir, "дома аккаунта")
    rules: list[str] = [
        "command(*)",
        "mcp(*)",
        f"read_file({home_path})",
        f"write_file({home_path})",
    ]
    for path in deny_read_paths:
        exact = _validate_exact_path(path, "запрета чтения")
        rules.append(f"read_file({exact})")
    for path in deny_write_paths:
        exact = _validate_exact_path(path, "запрета записи")
        rules.append(f"write_file({exact})")
    return {"permissions": {"deny": list(dict.fromkeys(rules))}}


def build_agy_args(
    model: str,
    settings_path: str | Path,
    session_id: str = "",
) -> list[str]:
    args = [
        "--model",
        model,
        "--settings",
        str(settings_path),
        "--mode",
        "accept-edits",
        "--no-server",
        "--disable-slash-commands",
        "--output-format",
        "stream-json",
    ]
    if session_id:
        args.extend(["--conversation", session_id])
    return args


async def _write_prompt(stdin: asyncio.StreamWriter, prompt: str) -> None:
    try:
        stdin.write(prompt.encode("utf-8"))
        await stdin.drain()
    except (BrokenPipeError, ConnectionResetError, OSError):
        pass
    finally:
        try:
            stdin.close()
            await stdin.wait_closed()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


async def _iter_lines(stream: asyncio.StreamReader) -> AsyncIterator[bytes]:
    buffer = bytearray()
    while True:
        chunk = await stream.read(READ_CHUNK_BYTES)
        if not chunk:
            if buffer:
                yield bytes(buffer)
            break
        buffer.extend(chunk)
        while True:
            newline = buffer.find(b"\n")
            if newline < 0:
                break
            line = bytes(buffer[:newline])
            del buffer[: newline + 1]
            yield line


async def _read_stderr_tail(stream: asyncio.StreamReader, max_bytes: int = STDERR_TAIL_BYTES) -> str:
    tail = bytearray()
    while True:
        chunk = await stream.read(READ_CHUNK_BYTES)
        if not chunk:
            break
        tail.extend(chunk)
        if len(tail) > max_bytes:
            del tail[: len(tail) - max_bytes]
    return bytes(tail).decode("utf-8", errors="replace").strip()[-STDERR_TAIL_CHARS:]


def _usage_tokens(payload: dict[str, Any]) -> tuple[int, int, int, int]:
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0, 0, 0, 0
    return (
        int(usage.get("input_tokens") or 0),
        int(usage.get("cache_read_tokens") or 0),
        int(usage.get("output_tokens") or 0),
        int(usage.get("thinking_tokens") or 0),
    )


def _tool_text(tool_info: dict[str, Any]) -> str:
    output = tool_info.get("output")
    if isinstance(output, str):
        return output
    error = tool_info.get("error")
    if isinstance(error, dict) and isinstance(error.get("message"), str):
        return error["message"]
    return ""


def _signal_group(process: asyncio.subprocess.Process, sig: signal.Signals) -> None:
    if process.returncode is not None:
        return
    try:
        os.killpg(process.pid, sig)
    except OSError:
        if sig == signal.SIGTERM:
            process.terminate()
        else:
            process.kill()


async def _terminate_process(
    process: asyncio.subprocess.Process,
    grace_s: float,
    wait_first: bool = False,
) -> None:
    if process.returncode is not None:
        return
    if wait_first:
        try:
            await asyncio.wait_for(process.wait(), timeout=grace_s)
            return
        except TimeoutError:
            pass
    _signal_group(process, signal.SIGTERM)
    try:
        await asyncio.wait_for(process.wait(), timeout=grace_s)
    except TimeoutError:
        _signal_group(process, signal.SIGKILL)
        await process.wait()


class AgyAgent:
    driver = "agy"

    def __init__(
        self,
        model: str,
        settings_path: str | Path,
        spawn: SpawnProcess,
        command: str = DEFAULT_COMMAND,
        stop_grace_s: float = DEFAULT_STOP_GRACE_S,
    ) -> None:
        self._model = model
        self._settings_path = settings_path
        self._spawn = spawn
        self._command = command
        self._stop_grace_s = stop_grace_s

    def _parse_step(
        self,
        update: dict[str, Any],
        default_session: str,
        response_chunks: dict[int, list[str]],
    ) -> ExternalEvent | None:
        step_type = update.get("step_type")
        if step_type in IGNORED_STEP_TYPES:
            return None
        session_id = str(update.get("conversation_id") or default_session)
        step_index = int(update.get("step_index") if update.get("step_index") is not None else -1)
        state = str(update.get("state") or "")
        duration_s = float(update.get("duration_seconds") or 0.0)
        input_tokens, cache_read_tokens, output_tokens, thinking_tokens = _usage_tokens(update)
        if step_type == "agent_response":
            chunk = str(update.get("text_delta") or update.get("text") or "")
            if state == "ACTIVE":
                if chunk and step_index >= 0:
                    response_chunks.setdefault(step_index, []).append(chunk)
                text = chunk
            else:
                accumulated = response_chunks.pop(step_index, [])
                if chunk:
                    accumulated.append(chunk)
                text = "".join(accumulated)
            return ExternalEvent(
                kind="step",
                step_index=step_index,
                state=state,
                text=text,
                session_id=session_id,
                input_tokens=input_tokens,
                cache_read_tokens=cache_read_tokens,
                output_tokens=output_tokens,
                thinking_tokens=thinking_tokens,
                duration_s=duration_s,
            )
        if step_type == "tool":
            tool_name = str(update.get("tool_name") or "")
            raw_info = update.get("tool_info")
            tool_info = raw_info if isinstance(raw_info, dict) else {}
            return ExternalEvent(
                kind="tool",
                step_index=step_index,
                state=state,
                text=_tool_text(tool_info),
                session_id=session_id,
                tool_name=tool_name,
                tool_info=tool_info,
                mutating=tool_name in MUTATING_TOOLS,
                input_tokens=input_tokens,
                cache_read_tokens=cache_read_tokens,
                output_tokens=output_tokens,
                thinking_tokens=thinking_tokens,
                duration_s=duration_s,
            )
        log.warning("Пропускаю неизвестный step_type agy: %r", step_type)
        return None

    def _parse_result(self, result: dict[str, Any], default_session: str) -> ExternalEvent:
        status = str(result.get("status") or "")
        session_id = str(result.get("conversation_id") or default_session)
        duration_s = float(result.get("duration_seconds") or 0.0)
        input_tokens, cache_read_tokens, output_tokens, thinking_tokens = _usage_tokens(result)
        if status == "SUCCESS":
            return ExternalEvent(
                kind="result",
                state="DONE",
                text=str(result.get("response") or ""),
                session_id=session_id,
                input_tokens=input_tokens,
                cache_read_tokens=cache_read_tokens,
                output_tokens=output_tokens,
                thinking_tokens=thinking_tokens,
                cumulative_usage=True,
                duration_s=duration_s,
            )
        error_text = str(result.get("error") or result.get("response") or f"status={status}")
        return ExternalEvent(
            kind="error",
            state="ERROR",
            text=error_text,
            session_id=session_id,
            input_tokens=input_tokens,
            cache_read_tokens=cache_read_tokens,
            output_tokens=output_tokens,
            thinking_tokens=thinking_tokens,
            cumulative_usage=True,
            duration_s=duration_s,
        )

    async def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
        argv = [
            self._command,
            *build_agy_args(self._model, self._settings_path, request.session_id),
        ]
        process = await self._spawn(argv)
        stdin_task = (
            asyncio.create_task(_write_prompt(process.stdin, request.prompt))
            if process.stdin is not None
            else None
        )
        stderr_task = (
            asyncio.create_task(_read_stderr_tail(process.stderr))
            if process.stderr is not None
            else None
        )
        session_id = request.session_id
        response_chunks: dict[int, list[str]] = {}
        saw_result = False
        try:
            if process.stdout is not None:
                async for raw_line in _iter_lines(process.stdout):
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line:
                        continue
                    try:
                        payload = json.loads(line)
                    except ValueError as exc:
                        log.warning("Пропускаю невалидную строку потока agy: %s", exc)
                        continue
                    if not isinstance(payload, dict):
                        log.warning("Пропускаю не-объект в потоке agy: %r", type(payload).__name__)
                        continue
                    event_name = payload.get("event")
                    if event_name == "init":
                        init_session = payload.get("conversation_id")
                        if isinstance(init_session, str) and init_session:
                            session_id = init_session
                    elif event_name == "step_update":
                        update = payload.get("step_update")
                        if not isinstance(update, dict):
                            log.warning("Пропускаю некорректный step_update agy")
                            continue
                        event = self._parse_step(update, session_id, response_chunks)
                        if event is not None:
                            if event.session_id:
                                session_id = event.session_id
                            yield event
                    elif event_name == "result":
                        result = payload.get("result")
                        if not isinstance(result, dict):
                            log.warning("Пропускаю некорректный result agy")
                            continue
                        saw_result = True
                        event = self._parse_result(result, session_id)
                        if event.session_id:
                            session_id = event.session_id
                        yield event
                    else:
                        log.warning("Пропускаю неизвестное событие потока agy: %r", event_name)
            if not saw_result:
                returncode = await process.wait()
                stderr_tail = await stderr_task if stderr_task is not None else ""
                reason = f"agy завершился без result (код {returncode})"
                if stderr_tail:
                    reason = f"{reason}: {stderr_tail}"
                yield ExternalEvent(
                    kind="error",
                    state="ERROR",
                    text=reason,
                    session_id=session_id,
                )
        finally:
            await _terminate_process(process, self._stop_grace_s, wait_first=saw_result)
            for task in (stdin_task, stderr_task):
                if task is not None and not task.done():
                    task.cancel()
                    try:
                        await task
                    except asyncio.CancelledError:
                        pass
