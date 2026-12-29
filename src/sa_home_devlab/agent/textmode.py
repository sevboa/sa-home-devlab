from __future__ import annotations

import ast
import json
import re
from dataclasses import replace
from typing import Any

from sa_home_devlab.agent.loop import CODE_NUDGE_TEXT, TEXT_CALL_TEXT
from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE

OBSERVATION = "Observation:"
FUNCTIONS_HEAD = "## Functions inside the python code block"
NO_CODE_TEXT = (
    "not executed: there is no python code block in your reply. "
    'Reply with "Thought:" and exactly one python code block.'
)
OPEN_FENCE = re.compile(r"^```(?:python|py)?[ \t]*\r?\n", re.M)
INLINE_OPEN_FENCE = re.compile(r"```(?:python|py)?[ \t]*\r?\n")
CLOSE_FENCE = re.compile(r"^```[ \t]*(?:\r?\n|\Z|(?P<call_tail>(?=<tool_call>|<function=)))", re.M)
CODE_BLOCK = re.compile(r"^```(?:python|py)?[ \t]*\r?\n(.*?)^```[ \t]*(?:\r?\n|\Z)", re.S | re.M)
OPEN_BLOCK = re.compile(r"^```(?:python|py)?[ \t]*\r?\n(.*)\Z", re.S | re.M)
INLINE_OPEN_BLOCK = re.compile(r"```(?:python|py)?[ \t]*\r?\n(.*)\Z", re.S)
TAG = "tool" + "_call"
OPEN = "<" + TAG + ">"
CLOSE = "</" + TAG + ">"
TOOL_CALL_RE = re.compile(
    rf"{re.escape(OPEN)}\s*<function=(\w+)>"
    r"((?:\s*<parameter=(\w+)>.*?</parameter>)*)"
    rf"\s*</function>\s*{re.escape(CLOSE)}",
    re.S,
)
FUNCTION_EXPRESSION = re.compile(
    r"<function=(.*?)(?=<function=|</?tool_call>|</function>|</parameter>|^```|\Z)", re.S | re.M
)
PARAM_RE = re.compile(r"<parameter=(\w+)>(.*?)</parameter>", re.S)


def _functions(tools: list[dict[str, Any]]) -> str:
    for tool in tools:
        function = tool.get("function", {})
        if function.get("name") == TOOL_EXECUTE:
            return str(function.get("description") or "")
    return ""


def _user_text(content: str) -> str:
    if content.startswith((CODE_NUDGE_TEXT, TEXT_CALL_TEXT)):
        return f"{OBSERVATION}\n{NO_CODE_TEXT}"
    return content


def text_messages(
    messages: list[dict[str, Any]], tools: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    functions = _functions(tools)
    shaped: list[dict[str, Any]] = []
    for message in messages:
        role = message.get("role")
        content = str(message.get("content") or "")
        if role == "system" and functions:
            shaped.append({**message, "content": f"{content}\n\n{FUNCTIONS_HEAD}\n{functions}"})
        elif role == "assistant":
            shaped.append({key: value for key, value in message.items() if key != "tool_calls"})
        elif role in ("tool", "user"):
            text = f"{OBSERVATION}\n{content}" if role == "tool" else _user_text(content)
            if shaped and shaped[-1].get("role") == "user":
                shaped[-1] = {"role": "user", "content": f"{shaped[-1]['content']}\n\n{text}"}
            else:
                shaped.append({"role": "user", "content": text})
        else:
            shaped.append(message)
    return shaped


def _is_valid_python(code: str) -> bool:
    try:
        ast.parse(code)
    except (SyntaxError, ValueError):
        return False
    return True


def _extract_blocks(
    content: str, open_pattern: re.Pattern[str] = INLINE_OPEN_FENCE
) -> list[tuple[bool, bool, str]]:
    blocks: list[tuple[bool, bool, str]] = []
    pos = 0
    while True:
        open_match = open_pattern.search(content, pos)
        if open_match is None:
            break
        start = open_match.start()
        line_start = start == 0 or content[start - 1] == "\n"
        body_start = open_match.end()
        closes = list(CLOSE_FENCE.finditer(content, body_start))
        if not closes:
            blocks.append((line_start, False, content[body_start:]))
            break
        chosen = closes[0]
        candidate = content[body_start : chosen.start()]
        if not _is_valid_python(candidate):
            for later in closes[1:]:
                extended = content[body_start : later.start()]
                if _is_valid_python(extended):
                    chosen = later
                    candidate = extended
                    break
        blocks.append((line_start, True, candidate))
        if chosen.group("call_tail") is not None:
            break
        pos = chosen.end()
    return blocks


def reply_code(content: str) -> str | None:
    blocks = _extract_blocks(content, INLINE_OPEN_FENCE)
    for line_start, closed in ((True, True), (True, False), (False, True), (False, False)):
        matched = [
            body
            for is_start, is_closed, body in blocks
            if is_start == line_start and is_closed == closed
        ]
        if matched:
            code = matched[-1]
            return code if code.strip() else None
    return None


def _parse_tool_calls(content: str) -> str | None:
    matches = TOOL_CALL_RE.findall(content)
    if not matches:
        return _parse_call_expressions(content)
    lines = []
    for match in matches:
        func_name = match[0]
        params_str = match[1]
        params = PARAM_RE.findall(params_str)
        if not params:
            return None
        args = []
        for key, value in params:
            value = value.strip()
            if value.isdigit():
                args.append(f"{key}={value}")
            else:
                args.append(f"{key}={value!r}")
        lines.append(f"print({func_name}({', '.join(args)}))")
    return '\n'.join(lines)


def _is_plain_call(expression: str) -> bool:
    try:
        node: ast.AST = ast.parse(expression, mode="eval").body
    except (SyntaxError, ValueError):
        return False
    while isinstance(node, (ast.Subscript, ast.Attribute)):
        node = node.value
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name)


def _parse_call_expressions(content: str) -> str | None:
    expressions = [
        found.strip().removesuffix(">").rstrip() for found in FUNCTION_EXPRESSION.findall(content)
    ]
    if not expressions or not all(map(_is_plain_call, expressions)):
        return None
    return "\n".join(
        expression if expression.startswith("print(") else f"print({expression})"
        for expression in expressions
    )


def text_reply(reply: ModelReply, step: int) -> ModelReply:
    if reply.tool_calls:
        return reply
    code = reply_code(reply.content)
    if code is None:
        code = _parse_tool_calls(reply.content)
    if code is None:
        return reply
    call = ToolCall(f"text_{step}", TOOL_EXECUTE, json.dumps({"code": code}, ensure_ascii=False))
    return replace(reply, tool_calls=(call,))
