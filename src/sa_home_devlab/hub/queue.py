from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Job:
    id: str
    kind: str
    project: str
    model: str
    base_branch: str
    params: dict[str, Any] = field(default_factory=dict)
    cost_usd: float = 0.0
    tokens: int = 0


@dataclass(frozen=True)
class Message:
    job_id: str
    kind: str
    payload: dict[str, Any] = field(default_factory=dict)
