from __future__ import annotations

import json
import keyword
import re
from dataclasses import dataclass, replace
from typing import Any, Protocol

from sa_home_devlab import protocol
from sa_home_devlab.agent.model import ChatModel, ModelReply, ToolCall
from sa_home_devlab.agent.textmode import (
    OBSERVATION,
    _parse_tool_calls,
    reply_code,
    text_messages,
    text_reply,
)
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE

BRACKET_CALLS_TOKEN = "[TOOL_CALLS]"
BRACKET_ARGS_TOKEN = "[ARGS]"
BRACKET_HEADER_RE = re.compile(
    r"(?:\[TOOL_CALLS\][ \t]*([A-Za-z_][A-Za-z0-9_.-]*)?[ \t]*)?\[ARGS\]\s*"
)
PLACEHOLDER_CALL_NAMES = frozenset({"", "execute", "code_block_placeholder"})

FORMAT_HINT_TOOL_EN = (
    "## Code invocation\n"
    "Call the `execute` tool with Python code in the `code` argument. "
    "Emit one `execute` tool call per step."
)
FORMAT_HINT_TOOL_RU = (
    "## Вызов кода\n"
    "Вызывай инструмент `execute`, передавая код Python в аргументе `code`. "
    "Делай один вызов `execute` за шаг."
)
FORMAT_HINT_TEXT_EN = (
    "## Code invocation\n"
    "Write `Thought:` followed by exactly one fenced ```python code block per reply. "
    "Do not write `Observation:` lines, and avoid triple backticks inside the code."
)
FORMAT_HINT_TEXT_RU = (
    "## Вызов кода\n"
    "Пиши `Thought:` и ровно один блок кода ```python в тройных обратных кавычках на ответ. "
    "Не пиши строки `Observation:` и не используй тройные обратные кавычки внутри кода."
)


@dataclass(frozen=True)
class PreparedRequest:
    messages: list[dict[str, Any]]
    tools: list[dict[str, Any]]
    extra: dict[str, Any] | None = None


class CallAdapter(Protocol):
    name: str

    def format_hint(self, lang: str = "en") -> str: ...

    def prepare_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> PreparedRequest: ...

    def parse_reply(self, reply: ModelReply, step: int) -> ModelReply: ...


def _bracket_call_code(name: str, payload: dict[str, Any]) -> str | None:
    if "code" in payload:
        code = payload["code"]
        return code if isinstance(code, str) and code.strip() else None
    if (
        name not in PLACEHOLDER_CALL_NAMES
        and name.isidentifier()
        and not keyword.iskeyword(name)
        and all(
            isinstance(key, str) and key.isidentifier() and not keyword.iskeyword(key)
            for key in payload
        )
    ):
        args = ", ".join(f"{key}={value!r}" for key, value in payload.items())
        return f"print({name}({args}))"
    return None


def parse_bracket_calls(content: str) -> str | None:
    decoder = json.JSONDecoder()
    chunks: list[str] = []
    pos = 0
    while True:
        match = BRACKET_HEADER_RE.search(content, pos)
        if match is None:
            break
        try:
            parsed, end_pos = decoder.raw_decode(content, match.end())
        except json.JSONDecodeError:
            pos = match.end()
            continue
        if isinstance(parsed, dict):
            chunk = _bracket_call_code(match.group(1) or "", parsed)
            if chunk is not None:
                chunks.append(chunk)
        pos = end_pos
    return "\n".join(chunks) if chunks else None


class ToolCallAdapter:
    name: str = protocol.CALL_ADAPTER_TOOL

    def format_hint(self, lang: str = "en") -> str:
        return FORMAT_HINT_TOOL_EN if lang == "en" else FORMAT_HINT_TOOL_RU

    def prepare_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> PreparedRequest:
        return PreparedRequest(messages, tools, extra)

    def parse_reply(self, reply: ModelReply, step: int) -> ModelReply:
        return reply


class TextCallAdapter:
    name: str = protocol.CALL_ADAPTER_TEXT

    def format_hint(self, lang: str = "en") -> str:
        return FORMAT_HINT_TEXT_EN if lang == "en" else FORMAT_HINT_TEXT_RU

    def prepare_request(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        extra: dict[str, Any] | None = None,
    ) -> PreparedRequest:
        return PreparedRequest(
            text_messages(messages, tools),
            [],
            {**(extra or {}), "stop": [OBSERVATION]},
        )

    def parse_reply(self, reply: ModelReply, step: int) -> ModelReply:
        return text_reply(reply, step)


class BracketTextCallAdapter(TextCallAdapter):
    name: str = protocol.CALL_ADAPTER_TEXT_BRACKET

    def parse_reply(self, reply: ModelReply, step: int) -> ModelReply:
        if reply.tool_calls:
            return reply
        code = (
            reply_code(reply.content)
            or parse_bracket_calls(reply.content)
            or _parse_tool_calls(reply.content)
        )
        if code is None:
            return reply
        call = ToolCall(f"text_{step}", TOOL_EXECUTE, json.dumps({"code": code}, ensure_ascii=False))
        return replace(reply, tool_calls=(call,))


CALL_ADAPTERS: dict[str, CallAdapter] = {
    adapter.name: adapter
    for adapter in (ToolCallAdapter(), TextCallAdapter(), BracketTextCallAdapter())
}


def resolve_call_adapter(name: str) -> CallAdapter:
    adapter = CALL_ADAPTERS.get(name)
    if adapter is None:
        known = ", ".join(CALL_ADAPTERS)
        raise ValueError(f"неизвестный адаптер вызова {name!r}; известны: {known}")
    return adapter


class AdapterChat:
    def __init__(self, inner: ChatModel, adapter: CallAdapter) -> None:
        self._inner = inner
        self._adapter = adapter

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        extra: dict[str, Any] | None = None,
    ) -> ModelReply:
        request = self._adapter.prepare_request(messages, tools, extra)
        reply = await (
            self._inner.complete(request.messages, request.tools, extra=request.extra)
            if request.extra is not None
            else self._inner.complete(request.messages, request.tools)
        )
        return self._adapter.parse_reply(reply, len(messages))
