from __future__ import annotations

import json
from typing import Any

from sa_home_devlab.executor.runner import JUNIT_FILE, RunRequest, RunResult


def tool_reply(name: str, call_id: str, **kwargs: Any) -> dict[str, Any]:
    return {"tool_calls": [{"id": call_id, "function": {"name": name, "arguments": json.dumps(kwargs)}}]}


class ScriptedChatModel:
    def __init__(self, *script: Any) -> None:
        self.script = list(script)
        self.seen: list[tuple[dict, dict]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        *,
        extra: dict[str, Any] | None = None,
    ) -> Any:
        self.seen.append((messages[-2], messages[-1]))
        if not self.script:
            return {"tool_calls": []}
        return self.script.pop(0)


class StaticCatalog:
    def __init__(self, *entries: Any) -> None:
        self._entries = list(entries)

    async def names(self, kind: str = "any") -> list[str]:
        return [entry.name for entry in self._entries]

    async def entries(self, model: str, fresh: bool = False) -> list[Any]:
        return [entry for entry in self._entries if entry.name == model]


def local_entry(name: str, **kwargs: Any) -> Any:
    from sa_home_devlab.executor.routing import CatalogEntry

    return CatalogEntry(name, "local", "http://local", remote=False, **kwargs)


class FakeTestRunner:
    def __init__(
        self,
        output: bytes = b"",
        junit: bytes | None = None,
        exit_code: int = 0,
        error: Exception | None = None,
    ) -> None:
        self.output = output
        self.junit = junit
        self.exit_code = exit_code
        self.error = error
        self.requests: list[RunRequest] = []
        self.workdir_files: set[str] = set()
        self.cancelled: list[str] = []

    async def run(self, request: RunRequest) -> RunResult:
        self.requests.append(request)
        paths = sorted(request.workdir.rglob("*"))
        self.workdir_files.update(path.name for path in paths if path.is_file())
        if self.error is not None:
            raise self.error
        if self.junit is not None:
            (request.workdir / JUNIT_FILE).write_bytes(self.junit)
        return RunResult(exit_code=self.exit_code, output=self.output)

    async def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)

    async def aclose(self) -> None:
        return None


LOOPBACK = "127.0.0.1"


class FakeNodes:
    def __init__(self, *nodes: str) -> None:
        self.nodes = list(nodes) or ["laptop", "pc"]
        self._addresses: dict[str, frozenset[str]] = {name: frozenset({LOOPBACK}) for name in self.nodes}

    async def addresses(self) -> dict[str, frozenset[str]]:
        return self._addresses
