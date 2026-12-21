from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from sa_home_devlab import protocol

OUTCOME_FAILED = "failed"
OUTCOME_STOPPED = "stopped"
ACTIVE_JOB_STATUSES = (protocol.STATUS_QUEUED, protocol.STATUS_RUNNING, protocol.STATUS_WAITING_OWNER)
TERMINAL_RETRY_STATUSES = (protocol.STATUS_STOPPED, protocol.STATUS_FAILED)
RETRY_AFTER_FAILURE = "Повтор после провала: прошлая попытка не удалась."


class Unset(Enum):
    TOKEN = 0

UNSET = Unset.TOKEN


@dataclass(frozen=True)
class ReactionInput:
    epic_id: str
    epic_status: str
    epic_notes: str
    task_idx: int
    task_title: str
    task_outcome: str
    task_failures: int
    task_architect_job_id: str | None
    task_architect_answers: int
    job_id: str
    job_status: str
    job_client: str
    architect: bool
    question_text: str = ""
    is_crane: bool = False
    architect_saw_question: bool = False
    architect_job_done: bool = False
    tester_active: bool = False


@dataclass(frozen=True)
class SpawnArchitect:
    text: str

@dataclass(frozen=True)
class WaitOwner:
    text: str

@dataclass(frozen=True)
class StopLiveArchitect:
    client: str
    architect_job_id: str

@dataclass(frozen=True)
class ResumeAfterTestFix:
    pass

@dataclass(frozen=True)
class AutoResumeFailed:
    text: str

@dataclass(frozen=True)
class UpdateTask:
    outcome: str | Unset = UNSET
    failures: int | Unset = UNSET
    architect_job_id: str | None | Unset = UNSET
    set_marked: bool | None = None

@dataclass(frozen=True)
class SetEpicStatus:
    status: str

@dataclass(frozen=True)
class EnsureEpicRunning:
    pass


ReactionAction = (
    SpawnArchitect | WaitOwner | StopLiveArchitect | ResumeAfterTestFix
    | AutoResumeFailed | UpdateTask | SetEpicStatus | EnsureEpicRunning
)


def _can_spawn_architect(s: ReactionInput) -> bool:
    return bool(
        s.architect
        and s.epic_notes
        and s.task_architect_answers < protocol.EPIC_MAX_ARCHITECT_ANSWERS
        and s.task_architect_job_id is None
    )


def _decide_active(s: ReactionInput) -> tuple[ReactionAction, ...]:
    actions: list[ReactionAction] = []
    if s.job_status == protocol.STATUS_WAITING_OWNER:
        if s.architect_saw_question:
            return ()
        if not s.is_crane and _can_spawn_architect(s):
            actions.append(SpawnArchitect(s.question_text))
        elif not s.architect or s.is_crane:
            actions.append(WaitOwner(s.question_text))
    if s.task_architect_job_id and s.job_status != protocol.STATUS_WAITING_OWNER:
        actions.extend((StopLiveArchitect(s.job_client, s.task_architect_job_id), UpdateTask(architect_job_id=None)))
    if s.task_outcome:
        actions.append(UpdateTask(outcome="", set_marked=False))
    if s.epic_status == protocol.EPIC_WAITING_OWNER:
        actions.extend((UpdateTask(failures=0), SetEpicStatus(protocol.EPIC_RUNNING)))
    return tuple(actions)


def _decide_terminal(s: ReactionInput) -> tuple[ReactionAction, ...]:
    if s.architect and s.task_architect_job_id is not None:
        if s.job_status in TERMINAL_RETRY_STATUSES and s.architect_job_done:
            return (ResumeAfterTestFix(), UpdateTask(architect_job_id=None, failures=0), EnsureEpicRunning())
        return ()
    if (
        s.job_status in TERMINAL_RETRY_STATUSES and not s.task_outcome
        and s.task_architect_job_id is None and s.task_architect_answers > 0 and s.tester_active
    ):
        return (ResumeAfterTestFix(), UpdateTask(failures=0), EnsureEpicRunning())
    actions: list[ReactionAction] = []
    outcome = OUTCOME_FAILED if s.job_status == protocol.STATUS_FAILED else OUTCOME_STOPPED
    failures = s.task_failures
    if s.task_outcome != outcome:
        failures += 1 if outcome == OUTCOME_FAILED else 0
        actions.append(UpdateTask(outcome=outcome, failures=failures, set_marked=True))
    number = f"Эпик {s.epic_id}, задача {s.task_idx} ({s.task_title}), задание {s.job_id}"
    allowed = _can_spawn_architect(s)
    if outcome == OUTCOME_STOPPED:
        stop_text = f"{number}: остановлено. Верни в очередь (devlab_resume) или правь план."
        actions.append(SpawnArchitect(stop_text) if allowed else WaitOwner(stop_text))
        return tuple(actions)
    if failures < protocol.EPIC_MAX_TASK_FAILURES:
        actions.extend((AutoResumeFailed(RETRY_AFTER_FAILURE), UpdateTask(outcome="", set_marked=False)))
        return tuple(actions)
    failure_text = (
        f"{number}: провал {failures} раз подряд. Остальные задачи не стартуют: "
        "смени модель или поправь задачу и верни задание (devlab_resume)."
    )
    actions.append(SpawnArchitect(failure_text) if allowed else WaitOwner(failure_text))
    return tuple(actions)


def decide(snapshot: ReactionInput) -> tuple[ReactionAction, ...]:
    if snapshot.job_status in ACTIVE_JOB_STATUSES:
        return _decide_active(snapshot)
    return _decide_terminal(snapshot)
