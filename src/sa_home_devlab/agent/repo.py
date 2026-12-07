from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sa_home_devlab import protocol

log = logging.getLogger(__name__)

AUTHOR_EMAIL = "devlab-agent@localhost"
AUTHOR_LABEL = "devlab-agent"
MILESTONE_PREFIX = "веха: "
LEFTOVER_MESSAGE = "правки перед завершением"
ABANDONED_PREFIX = "не завершено: "
PUSH_INTERVAL_S = 30.0
SUBJECT_LIMIT = 200
BASE_REF = "refs/devlab/base"
HEAD_REF = "HEAD"


@dataclass(frozen=True)
class CommitAuthor:
    name: str
    email: str = AUTHOR_EMAIL


def agent_author(model: str) -> CommitAuthor:
    return CommitAuthor(f"{AUTHOR_LABEL} ({model})")


class AgentRepo:
    def __init__(
        self,
        mirror: object,
        workdir: Path,
        git_dir: Path,
        job_id: str,
        author: CommitAuthor,
        push_interval_s: float = PUSH_INTERVAL_S,
        clock: Callable[[], float] = time.monotonic,
        base_branch: str = "",
    ) -> None:
        self._mirror = mirror
        self._workdir = workdir
        self._git_dir = git_dir
        self._job_id = job_id
        self._author = author
        self._interval = push_interval_s
        self._clock = clock
        self._base_branch = base_branch or f"{protocol.BASE_BRANCH_PREFIX}{job_id}"
        self._wip_branch = f"{protocol.WIP_BRANCH_PREFIX}{job_id}"
        self._agent_branch = f"{protocol.AGENT_BRANCH_PREFIX}{job_id}"
        self._wip_ref = f"{protocol.HEADS_REF_PREFIX}{self._wip_branch}"
        self._lock = asyncio.Lock()
        self._base = ""
        self._pushed = ""
        self._last_push = float("-inf")
        self._timer: asyncio.Task[None] | None = None

    @property
    def workdir(self) -> Path:
        return self._workdir

    @property
    def base(self) -> str:
        return self._base

    @property
    def pushed(self) -> str:
        return self._pushed

    async def _git(self, *argv: str, extra_env: dict[str, str] | None = None) -> str:
        out = await self._mirror.runner.run(
            *argv, git_dir=self._git_dir, work_tree=self._workdir, extra_env=extra_env
        )
        return out.decode().strip()

    def _author_env(self) -> dict[str, str]:
        return {
            "GIT_AUTHOR_NAME": self._author.name,
            "GIT_AUTHOR_EMAIL": self._author.email,
            "GIT_COMMITTER_NAME": self._author.name,
            "GIT_COMMITTER_EMAIL": self._author.email,
        }

    async def _head(self) -> str:
        try:
            return await self._git("rev-parse", "--verify", "-q", f"{HEAD_REF}^{{commit}}")
        except Exception:  # noqa: BLE001
            return ""

    async def _is_ancestor(self, ancestor: str, descendant: str) -> bool:
        try:
            await self._git("merge-base", "--is-ancestor", ancestor, descendant)
        except Exception:  # noqa: BLE001
            return False
        return True

    async def open(self) -> str:
        async with self._lock:
            await self._mirror.fetch()
            self._base = await self._mirror.resolve(self._base_branch)
            try:
                hub_tip = await self._mirror.resolve(self._wip_branch)
            except Exception:  # noqa: BLE001
                hub_tip = ""
            try:
                prior = "" if hub_tip else await self._mirror.resolve(self._agent_branch)
            except Exception:  # noqa: BLE001
                prior = ""
            if not (self._git_dir / "HEAD").exists():
                self._git_dir.parent.mkdir(parents=True, exist_ok=True)
                await self._mirror.runner.run("init", "--bare", "-q", git_dir=self._git_dir)
                await self._git("config", "core.bare", "false")
            self._workdir.mkdir(parents=True, exist_ok=True)
            seed = hub_tip or prior
            wanted = [self._base, *([seed] if seed else [])]
            await self._git("fetch", "-q", str(self._mirror.git_dir), *wanted)
            await self._git("update-ref", BASE_REF, self._base)
            await self._git("symbolic-ref", HEAD_REF, self._wip_ref)
            head = await self._head()
            floor = seed or self._base
            if not (head and await self._is_ancestor(floor, head)):
                await self._git("update-ref", self._wip_ref, floor)
                await self._git("reset", "-q", "--hard")
                await self._git("clean", "-fdxq")
            self._pushed = hub_tip
            return floor

    async def _commit(self, message: str, allow_empty: bool) -> str | None:
        await self._git("add", "-A")
        if not allow_empty and not await self._git("status", "--porcelain"):
            return None
        subject = " ".join(message.split())[:SUBJECT_LIMIT] or "изменение"
        args = ["commit", "-q", "--no-gpg-sign", "-m", subject]
        if allow_empty:
            args.append("--allow-empty")
        await self._git(*args, extra_env=self._author_env())
        return await self._head()

    async def commit(self, message: str) -> str | None:
        async with self._lock:
            return await self._commit(message, allow_empty=False)

    async def milestone(self, message: str) -> str | None:
        async with self._lock:
            return await self._commit(MILESTONE_PREFIX + message, allow_empty=False)

    async def push(self) -> str | None:
        async with self._lock:
            head = await self._head()
            if not head or head == self._pushed:
                return None
            await self._git("push", "-q", "-f", "origin", self._wip_branch)
            self._pushed = head
            self._last_push = self._clock()
            return head

    async def close(self, abandoned: bool = False) -> None:
        async with self._lock:
            if self._timer is not None:
                self._timer.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await self._timer
            if abandoned:
                await self._commit(ABANDONED_PREFIX + LEFTOVER_MESSAGE, allow_empty=True)
            await self.push()

    def start_periodic_push(self) -> None:
        async def _push_loop() -> None:
            while True:
                await asyncio.sleep(self._interval)
                with contextlib.suppress(Exception):
                    await self.push()

        self._timer = asyncio.create_task(_push_loop())
