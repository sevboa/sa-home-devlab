from __future__ import annotations

import asyncio
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from sa_home_devlab import protocol
from sa_home_devlab.agent.repo import AgentRepo
from sa_home_devlab.agent.sandbox import ManagedSandbox
from sa_home_devlab.agent.spend import JobSpend, SpendState
from sa_home_devlab.executor.mirror import ProjectMirror
from sa_home_devlab.executor.state_io import load_model, save_model
from sa_home_devlab.wire import Job

AGENT_STATE_FILE = "agent-state.json"
OUTBOX_FILE = "agent-outbox.json"
DIALOG_FILE = "dialog.json"
STEPS_FILE = protocol.LOG_FILE_STEPS
AGENT_DIR = "agent"
MIRROR_DIR = "mirror.git"
WORK_DIR = "work"
GIT_DIR = "git"
BASE_DIR = "base"


class SlotRegistry:
    def __init__(self) -> None:
        self._bases: Counter[str] = Counter()
        self._lock = asyncio.Lock()
        self.heavy = asyncio.Lock()

    @property
    def busy_bases(self) -> list[str]:
        return sorted(self._bases)

    async def claim(self, take: Callable[[list[str]], Awaitable[Job | None]]) -> Job | None:
        async with self._lock:
            job = await take(self.busy_bases)
            if job is not None:
                self.occupy(job.base_branch)
            return job

    def occupy(self, base: str) -> None:
        self._bases[base] += 1

    def release(self, base: str) -> None:
        self._bases[base] -= 1
        if self._bases[base] <= 0:
            del self._bases[base]


class ParkedEntry(BaseModel):
    job: dict[str, Any]
    answered: bool = False
    released: bool = False
    asked_at: float = Field(default_factory=time.time)
    parked_for_restart: bool = False


class AgentState(BaseModel):
    cursor: int = 0
    job: dict[str, Any] | None = None
    parked: dict[str, ParkedEntry] = Field(default_factory=dict)
    spend: dict[str, SpendState] = Field(default_factory=dict)


class OutboxItem(BaseModel):
    job_id: str
    kind: str
    payload: dict[str, Any] = Field(default_factory=dict)


class Outbox(BaseModel):
    items: list[OutboxItem] = Field(default_factory=list)


@dataclass
class JobRun:
    job: Job
    root: Path
    mirror: ProjectMirror
    repo: AgentRepo | None = None
    sandbox: ManagedSandbox | None = None
    parked: bool = False


class AgentStateStore:
    def __init__(self, work_dir: Path) -> None:
        self._state_path = work_dir / AGENT_STATE_FILE
        self._outbox_path = work_dir / OUTBOX_FILE
        self.state = load_model(AgentState, self._state_path)
        self.outbox = load_model(Outbox, self._outbox_path)

    def save(self, **changes: Any) -> None:
        self.state = self.state.model_copy(update=changes)
        save_model(self.state, self._state_path)

    def save_outbox(self) -> None:
        save_model(self.outbox, self._outbox_path)

    def without_parked(self, job_id: str) -> dict[str, ParkedEntry]:
        return {key: value for key, value in self.state.parked.items() if key != job_id}


class SpendBook:
    def __init__(self, store: AgentStateStore) -> None:
        self._store = store
        self._spends: dict[str, JobSpend] = {}
        self._phases: dict[str, str] = {}

    def progress(self, job_ids: list[str]) -> dict[str, int]:
        return {
            job_id: self._spends[job_id].replies() for job_id in job_ids if job_id in self._spends
        }

    def live(self, job_ids: list[str]) -> dict[str, dict[str, Any]]:
        live = {}
        for job_id in job_ids:
            if job_id not in self._spends:
                continue
            entry = self._spends[job_id].live()
            if job_id in self._phases:
                entry[protocol.FIELD_PHASE] = self._phases[job_id]
            live[job_id] = entry
        return live

    def set_phase(self, job_id: str, phase: str | None) -> None:
        if phase is None:
            self._phases.pop(job_id, None)
        else:
            self._phases[job_id] = phase

    def spend_of(self, job: Job) -> JobSpend:
        spend = self._spends.get(job.id)
        if spend is None:
            state = self._store.state.spend.get(job.id) or SpendState(
                base_cost=job.cost_usd, base_tokens=job.tokens
            )
            spend = JobSpend(state, lambda saved: self._save_spend(job.id, saved))
            self._spends[job.id] = spend
        return spend

    def _save_spend(self, job_id: str, state: SpendState) -> None:
        self._store.save(spend={**self._store.state.spend, job_id: state})

    def drop(self, job_id: str) -> None:
        self._spends.pop(job_id, None)
        if job_id in self._store.state.spend:
            self._store.save(
                spend={k: v for k, v in self._store.state.spend.items() if k != job_id}
            )
