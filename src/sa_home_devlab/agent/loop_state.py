from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sa_home_devlab.agent.dialog import Dialog


class Crane(StrEnum):
    RED_RUNS = "red_runs"
    STEPS = "steps"
    WALL = "wall"
    COST = "cost"
    TOKENS = "tokens"
    PAID_FREE = "paid_free"
    PARK = "park"
    REPEAT = "repeat"


class AgentStatus(StrEnum):
    FINISHED = "finished"
    ASKED = "asked"
    MODEL_FAILED = "model_failed"
    CONTEXT_OVERFLOW = "context_overflow"
    STUCK = "stuck"


@dataclass(frozen=True)
class AgentLimits:
    max_steps: int = 60
    max_wall_s: float = 8 * 3600.0
    max_red_runs: int = 5
    max_cost_usd: float = 2.0
    max_tokens: int = 0
    max_idle_replies: int = 3
    max_repeats: int = 3
    max_near_repeats: int = 6
    finish_nudge_after: int = 0
    context_tokens: int = 16000
    reply_tokens: int = 2000
    reply_cap_tokens: int = 0
    keep_recent: int = 4
    quick_steps: int = 0
    quick_params: dict[str, Any] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentResult:
    status: AgentStatus
    summary: str = ""
    reason: str = ""
    steps: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read_tokens: int = 0
    thinking_tokens: int = 0
    turns: int = 0
    duration_s: float = 0.0
    dialog: Dialog | None = None
    crane: Crane | None = None


ChangeListener = Callable[[str], Awaitable[None]]
StepListener = Callable[[str], Awaitable[None]]
SpendMeter = Callable[[], float]
TokenMeter = Callable[[], int]


@dataclass
class Segment:
    messages: list[dict[str, Any]]
    started: float
    steps: int = 0
    idle: int = 0
    red_runs: int = 0
    best_runs: dict[str, tuple[int, int]] = field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read_tokens: int = 0
    thinking_tokens: int = 0
    asked: tuple[str, str | None] | None = None
    calls: list[dict[str, Any]] = field(default_factory=list)
    skipped: int = 0
    recent_calls: list[tuple[str, str]] = field(default_factory=list)
    first_numbers: dict[tuple[str, str], int] = field(default_factory=dict)
    first_calls: dict[tuple[str, str], str] = field(default_factory=dict)
    denials: dict[tuple[str, str], tuple[int, int]] = field(default_factory=dict)
    denial: str | None = None
    repeated: int = 0
    near_entry: tuple[str, str] | None = None
    near_count: int = 0
    near_number: int = 0
    near_hit: bool = False
    near_output: str = ""
    turn_number: int = 0
    turn_message: dict[str, Any] | None = None
    repeat_reason: str | None = None
    tree_fingerprint: str | None = None
    context_tokens: int = 0
    unknown_calls: int = 0
    read_denials: int = 0
    green_run_steps: int = -1
    edits_since_green: int = 0
    nudged: bool = False
    saved: bool = False
