from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol


class GitError(Exception):
    pass


class GitCommandRunner(Protocol):
    async def run(
        self,
        *argv: str,
        git_dir: Path,
        work_tree: Path | None = None,
        stdout: Any = None,
        extra_env: dict[str, str] | None = None,
    ) -> bytes: ...


class Mirror(Protocol):
    @property
    def git_dir(self) -> Path: ...

    @property
    def url(self) -> str: ...

    @property
    def runner(self) -> GitCommandRunner: ...

    async def fetch(self) -> None: ...

    async def resolve(self, ref: str) -> str: ...

    async def delete_branch(self, branch: str) -> None: ...
