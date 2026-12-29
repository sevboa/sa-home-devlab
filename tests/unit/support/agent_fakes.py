from __future__ import annotations

import asyncio
import copy
import json
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.prompt_texts import PROMPTS_KEY
from sa_home_devlab.executor.routing import CatalogEntry
from sa_home_devlab.executor.runner import JUNIT_FILE, RunResult


class Clock:
    def __init__(self, start: datetime | float = 1000.0) -> None:
        self.now = start

    @property
    def t(self) -> float:
        return self.now

    def __call__(self):
        return self.now

    def advance(self, seconds: float = 0, **timedelta_options: float) -> None:
        if isinstance(self.now, datetime):
            self.now += timedelta(seconds=seconds, **timedelta_options)
        else:
            self.now += seconds + timedelta(**timedelta_options).total_seconds()


def fake_prompt(key: str) -> str:
    name = key.removeprefix(f"{PROMPTS_KEY}/").removesuffix(".md")
    if name.endswith("/setting"):
        return f"<{name}> {{today}} {{commands}}"
    return f"<{name}>"


LOOPBACK = "127.0.0.1"
TEST_NODE_NAMES = (
    "alice",
    "bob",
    "cl",
    "gw",
    "relay1",
    "laptop",
    "other",
    "other-one",
    "pc",
    "pc2",
    "runner",
    "who",
)


class FakeNodes:
    def __init__(self, nodes: dict[str, set[str]] | None = None) -> None:
        self.nodes = nodes if nodes is not None else {n: {LOOPBACK} for n in TEST_NODE_NAMES}

    async def addresses(self) -> dict[str, frozenset[str]]:
        return {name: frozenset(ips) for name, ips in self.nodes.items()}


class FakeTestRunner:
    def __init__(
        self,
        output: bytes = b"1 passed in 0.01s\n",
        exit_code: int = 0,
        junit: bytes | None = None,
        timed_out: bool = False,
        error: Exception | None = None,
        block: bool = False,
    ) -> None:
        self.output = output
        self.exit_code = exit_code
        self.junit = junit
        self.timed_out = timed_out
        self.error = error
        self.block = block
        self.requests: list[Any] = []
        self.cancelled: list[str] = []
        self.workdir_files: list[str] = []
        self.closed = False
        self.started = asyncio.Event()
        self._release = asyncio.Event()

    async def run(self, request: Any) -> Any:
        self.requests.append(request)
        self.workdir_files = sorted(p.name for p in request.workdir.iterdir())
        self.started.set()
        if self.error is not None:
            raise self.error
        if self.block:
            await self._release.wait()
        if self.junit is not None:
            (request.workdir / JUNIT_FILE).write_bytes(self.junit)
        return RunResult(self.exit_code, self.output, self.timed_out)

    async def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)
        self._release.set()

    async def aclose(self) -> None:
        self.closed = True


class ScriptedChatModel:
    def __init__(self, *script: Any) -> None:
        self.script = list(script)
        self.seen: list[list[dict[str, Any]]] = []
        self.calls: list[tuple[list[dict[str, Any]], dict[str, Any] | None]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        extra: dict[str, Any] | None = None,
    ) -> Any:
        self.seen.append(copy.deepcopy(messages))
        self.calls.append((copy.deepcopy(tools), extra))
        step = self.script.pop(0)
        if isinstance(step, Exception):
            raise step
        return step


class StaticCatalog:
    def __init__(self, *entries: CatalogEntry) -> None:
        self.items = list(entries)

    async def names(self, kind: str = "any") -> list[str]:
        if kind == "local":
            filtered = [e for e in self.items if not e.remote]
        elif kind == "remote":
            filtered = [e for e in self.items if e.remote]
        else:
            filtered = self.items
        return sorted({e.name for e in filtered})

    async def entries(self, model: str, fresh: bool = False) -> list[CatalogEntry]:
        return [e for e in self.items if e.name == model]


def local_entry(name: str, gateway: str = "g1", **fields: Any) -> CatalogEntry:
    return CatalogEntry(name, gateway, f"http://{gateway}.test", remote=False, **fields)


def without_token_count(reply: ModelReply) -> ModelReply:
    return replace(reply, tokens_in=0)


def tool_reply(name: str, call_id: str = "c1", **arguments: Any) -> ModelReply:
    return ModelReply(
        "", (ToolCall(call_id, name, json.dumps(arguments)),), tokens_in=100, tokens_out=10
    )
