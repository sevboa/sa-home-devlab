from __future__ import annotations

import json
import re
import time
from typing import Any

from sa_home_devlab.agent.context import shrink_arguments
from sa_home_devlab.agent.loop_finish import (
    CODE_FINISH_REJECTED,
    CODE_STEP_REJECTED,
    FINISH_REJECTED,
    FINISH_REJECTED_HEAD,
    STEP_REJECTED,
    STEP_REJECTED_HEAD,
)
from sa_home_devlab.agent.loop_state import Segment
from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.script import SCRIPT_FAILED_HEAD
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE, TOOL_FINISH
from sa_home_devlab.agent.trace import TraceSink

TRACE_TEXT_CHARS = 300
SCRIPT_REJECTED = re.compile(
    rf"^(?:{TOOL_FINISH}: |StepRejected: )"
    rf"(?:{STEP_REJECTED_HEAD}|{FINISH_REJECTED_HEAD})",
    re.MULTILINE,
)


def _rejected(name: str, text: str) -> bool:
    if name == TOOL_EXECUTE:
        return SCRIPT_REJECTED.search(text) is not None
    return text.startswith(
        (FINISH_REJECTED, STEP_REJECTED, CODE_FINISH_REJECTED, CODE_STEP_REJECTED)
    )


def _script_code(arguments: str) -> str:
    try:
        code = json.loads(arguments).get("code", "")
    except (ValueError, AttributeError):
        return ""
    return code if isinstance(code, str) else ""


class LoopJournal:
    def __init__(self, trace: TraceSink | None) -> None:
        self._trace = trace

    @property
    def enabled(self) -> bool:
        return self._trace is not None

    def emit(self, **entry: Any) -> None:
        if self._trace is not None:
            self._trace({"t": int(time.time()), **entry})

    def step(
        self,
        seg: Segment,
        reply: ModelReply,
        window: int,
        folded: bool,
        model_s: float,
        quick: bool = False,
    ) -> None:
        reasoning = "\n\n".join(str(value) for value in reply.reasoning.values() if value)
        self.emit(
            **({"quick": True} if quick else {}),
            step=seg.steps,
            model_s=model_s,
            tokens_in=reply.tokens_in,
            tokens_out=reply.tokens_out,
            cost_usd=reply.cost_usd,
            window=window,
            folded=folded,
            reasoning=reasoning,
            text=reply.content[:TRACE_TEXT_CHARS] if not reply.tool_calls else "",
            calls=seg.calls,
            skipped=seg.skipped,
        )

    def note_call(self, call: ToolCall, text: str, seg: Segment) -> None:
        if self._trace is None:
            return
        try:
            args = json.loads(shrink_arguments(call.arguments))
        except ValueError:
            args = {}
        entry = {
            "name": call.name,
            "args": args,
            "result": text[:TRACE_TEXT_CHARS],
            "result_chars": len(text),
            "rejected": _rejected(call.name, text),
        }
        if call.name == TOOL_EXECUTE:
            code = _script_code(call.arguments)
            entry["code"] = code
            entry["code_chars"] = len(code)
            entry["script_failed"] = text.startswith(SCRIPT_FAILED_HEAD)
        seg.calls.append(entry)
