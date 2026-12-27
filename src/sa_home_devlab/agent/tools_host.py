from __future__ import annotations

import re
import tokenize
from collections import Counter
from collections.abc import Callable
from typing import Any

from sa_home_devlab.agent.markup import Markup
from sa_home_devlab.agent.notes import NOTES_UNAVAILABLE, AgentNotes
from sa_home_devlab.agent.readstate import RepeatLog
from sa_home_devlab.agent.sandbox import Sandbox, SandboxPathError
from sa_home_devlab.agent.tools_base import TOOL_STEP_DONE, StepGate
from sa_home_devlab.agent.tools_exec import changed_test_files
from sa_home_devlab.utils.code_comments import comment_findings

DIFF_EMPTY = "изменений относительно базы нет"
STEP_GATE_MISSING = "закрыть шаг из скрипта сейчас нельзя"
CALL_UNKNOWN = "неизвестный вызов хоста {name!r}"
COMMENTS_RULE_MARKER = "tests/unit/test_no_comments_in_code.py"
COMMENTS_ROOTS = ("src/", "tests/")
COMMENTS_FORBIDDEN = "комментарии запрещены: {path}:{line} {text}"
COMMENTS_TEXT_CHARS = 80


class HostCalls:
    def __init__(
        self,
        sandbox: Sandbox,
        notes: AgentNotes | None,
        markup: Markup | None,
        repeats: RepeatLog | None,
        call_number: Callable[[], int],
    ) -> None:
        self._sandbox = sandbox
        self._notes = notes
        self._markup = markup
        self._repeats = repeats
        self._call_number = call_number

    async def _comment_lines(self) -> list[str]:
        if await self._sandbox.read_bytes(COMMENTS_RULE_MARKER) is None:
            return []
        lines = []
        digests = await self._sandbox.changed_digests()
        for path in sorted(digests):
            if not (digests[path] and path.endswith(".py") and path.startswith(COMMENTS_ROOTS)):
                continue
            data = await self._sandbox.read_bytes(path)
            try:
                findings = comment_findings(data.decode()) if data is not None else []
            except (SyntaxError, tokenize.TokenError, UnicodeDecodeError):
                continue
            lines += [
                COMMENTS_FORBIDDEN.format(path=path, line=line, text=text[:COMMENTS_TEXT_CHARS])
                for line, text in findings
            ]
        return lines

    async def _new_comment_lines(self, args: dict[str, Any]) -> list[str]:
        path, old, new = args.get("path"), args.get("old"), args.get("new")
        if not (isinstance(path, str) and isinstance(new, str)):
            return []
        if not (path.endswith(".py") and path.startswith(COMMENTS_ROOTS)):
            return []
        if await self._sandbox.read_bytes(COMMENTS_RULE_MARKER) is None:
            return []
        try:
            found = comment_findings(new)
            known = Counter(text for _, text in comment_findings(old or ""))
        except (SyntaxError, tokenize.TokenError):
            return []
        lines = []
        for line, text in found:
            if known.get(text):
                known[text] -= 1
                continue
            lines.append(
                COMMENTS_FORBIDDEN.format(path=path, line=line, text=text[:COMMENTS_TEXT_CHARS])
            )
        return lines

    async def _failed_in_base(self, args: dict[str, Any]) -> bool:
        failed = args.get("failed")
        if not isinstance(failed, list):
            return False
        for item in failed:
            if not (isinstance(item, list) and len(item) == 2):
                continue
            if not all(isinstance(part, str) for part in item):
                continue
            path, name = item
            try:
                data = await self._sandbox.base_bytes(path)
            except SandboxPathError:
                continue
            pattern = rf"def {re.escape(name)}\("
            if data is not None and re.search(pattern, data.decode(errors="replace")):
                return True
        return False

    def _serve_notes(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._notes is None:
            return {"ok": False, "reason": NOTES_UNAVAILABLE}
        text = args.get("text")
        text = text if isinstance(text, str) else ""
        op = args.get("op")
        if op == "get":
            return {"ok": True, "value": self._notes.text()}
        denial = self._notes.add(text) if op == "add" else self._notes.replace(text)
        if denial is not None:
            return {"ok": False, "reason": denial}
        return {"ok": True, "value": ""}

    def _serve_reads(self, args: dict[str, Any]) -> dict[str, Any]:
        path, digest = args.get("path"), args.get("digest")
        start, end, total = args.get("start"), args.get("end"), args.get("total")
        if self._markup is None or not isinstance(path, str) or not isinstance(digest, str):
            return {"ok": True, "value": ""}
        if not (
            isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
            and isinstance(total, int)
            and not isinstance(total, bool)
        ):
            return {"ok": True, "value": ""}
        return {"ok": True, "value": self._markup.record_read(path, digest, start, end, total)}

    def _serve_seen(self, args: dict[str, Any]) -> dict[str, Any]:
        path, digest = args.get("path"), args.get("digest")
        start, end = args.get("start"), args.get("end")
        if self._repeats is None or not isinstance(path, str) or not isinstance(digest, str):
            return {"ok": True, "value": ""}
        if not (
            isinstance(start, int)
            and not isinstance(start, bool)
            and isinstance(end, int)
            and not isinstance(end, bool)
        ):
            return {"ok": True, "value": ""}
        return {
            "ok": True,
            "value": self._repeats.check(path, digest, start, end, self._call_number()),
        }

    def _serve_todo(self, args: dict[str, Any]) -> dict[str, Any]:
        if self._notes is None:
            return {"ok": False, "reason": NOTES_UNAVAILABLE}
        if args.get("op") == "get":
            return {"ok": True, "value": self._notes.todo_text()}
        items = args.get("items")
        pairs = [
            (item[0], item[1])
            for item in (items if isinstance(items, list) else [])
            if isinstance(item, list) and len(item) == 2 and all(isinstance(p, str) for p in item)
        ]
        denial = self._notes.set_todo(pairs)
        if denial is not None:
            return {"ok": False, "reason": denial}
        return {"ok": True, "value": ""}

    async def serve_call(
        self, request: dict[str, Any], gate: StepGate | None, accepted: list[str]
    ) -> dict[str, Any]:
        name = request.get("call")
        args = request.get("args")
        if name == TOOL_STEP_DONE:
            if gate is None or not isinstance(args, dict):
                return {"ok": False, "reason": STEP_GATE_MISSING}
            reason = await gate(args)
            if reason:
                return {"ok": False, "reason": reason}
            accepted.append(str(args.get("title", "")))
            return {"ok": True}
        if name == "notes" and isinstance(args, dict):
            return self._serve_notes(args)
        if name == "seen" and isinstance(args, dict):
            return self._serve_seen(args)
        if name == "todo" and isinstance(args, dict):
            return self._serve_todo(args)
        if name == "reads" and isinstance(args, dict):
            return self._serve_reads(args)
        if name == "changed_tests":
            return {"ok": True, "value": changed_test_files(await self._sandbox.changed_digests())}
        if name == "diff":
            text = await self._sandbox.diff()
            return {"ok": True, "value": text or DIFF_EMPTY}
        if name == "check_comments" and isinstance(args, dict):
            return {"ok": True, "value": await self._new_comment_lines(args)}
        if name == "base_tests" and isinstance(args, dict):
            return {"ok": True, "value": await self._failed_in_base(args)}
        if name == "comments":
            return {"ok": True, "value": await self._comment_lines()}
        return {"ok": False, "reason": CALL_UNKNOWN.format(name=name)}
