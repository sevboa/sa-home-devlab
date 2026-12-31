from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

QUESTION_MARKER = "DEVLAB_QUESTION:"
DELETE_MARKER = "DEVLAB_DELETE:"
ASK_QUESTION_TOOL = "ask_question"
DeleteFile = Callable[[str], Awaitable[None]]


@dataclass(frozen=True)
class ExternalTurnRequest:
    prompt: str
    session_id: str = ""


@dataclass(frozen=True)
class ExternalEvent:
    kind: Literal["step", "tool", "result", "error"]
    step_index: int = -1
    state: str = ""
    text: str = ""
    session_id: str = ""
    tool_name: str = ""
    tool_info: dict[str, Any] = field(default_factory=dict)
    mutating: bool = False
    input_tokens: int = 0
    cache_read_tokens: int = 0
    output_tokens: int = 0
    thinking_tokens: int = 0
    cumulative_usage: bool = False
    duration_s: float = 0.0


class ExternalAgent(Protocol):
    def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]: ...


def extract_tool_question(event: ExternalEvent) -> str:
    info = event.tool_info
    direct = info.get("question")
    if isinstance(direct, str) and direct.strip():
        return direct.strip()
    questions = info.get("questions")
    if isinstance(questions, list):
        parts: list[str] = []
        for item in questions:
            if isinstance(item, dict) and isinstance(item.get("question"), str):
                text = item["question"].strip()
                if text:
                    parts.append(text)
            elif isinstance(item, str) and item.strip():
                parts.append(item.strip())
        if parts:
            return "\n".join(parts)
    return event.text.strip() or ASK_QUESTION_TOOL


def extract_marker_question(text: str) -> str | None:
    lines = text.splitlines()
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith(QUESTION_MARKER):
            first = stripped[len(QUESTION_MARKER) :].strip()
            tail = "\n".join(lines[index + 1 :]).strip()
            parts = [part for part in (first, tail) if part]
            return "\n".join(parts) if parts else QUESTION_MARKER
    return None


def extract_delete_paths(text: str) -> list[str]:
    paths: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith(DELETE_MARKER):
            target = stripped[len(DELETE_MARKER) :].strip()
            if target:
                paths.append(target)
    return paths
