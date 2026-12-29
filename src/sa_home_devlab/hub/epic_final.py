from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.epic_plan import plan_test_files
from sa_home_devlab.hub.task_parts import compose_task

FINAL_RUN_TITLE = "финальный прогон тестов"
FIX_TITLE = "Починка после финального прогона {job_id}"
TEST_FAILURE_EXIT_CODES = frozenset({1, 2})
CHECK_LINE = "Проверка: {files}"
REASON_CHARS = 200
WAIT_TAIL_CHARS = 1000
CONTINUE_HINT = "Устрани причину и продолжи эпик (devlab_epic_resume): прогон начнётся заново."
UNFINISHED_HEADS = {
    protocol.STATUS_FAILED: "не состоялся",
    protocol.STATUS_STOPPED: "остановлен",
}
FIX_BOUNDS = (
    "Чини причину в коде, смысл тестов не меняй. Если тест расходится с поведением из задач "
    "эпика, спроси."
)


@dataclass(frozen=True)
class FinalRun:
    epic_id: str
    job_id: str
    job_status: str
    report: Mapping[str, Any]
    fix_rounds: int


@dataclass(frozen=True)
class FinalPending:
    pass


@dataclass(frozen=True)
class FinalGreen:
    pass


@dataclass(frozen=True)
class FinalFix:
    failures: Sequence[Mapping[str, str]]
    failed_total: int


@dataclass(frozen=True)
class FinalWait:
    text: str


FinalVerdict = FinalPending | FinalGreen | FinalFix | FinalWait


def failure_names(failures: Sequence[Mapping[str, str]]) -> list[str]:
    return [failure[protocol.FAILURE_NAME] for failure in failures]


def judge(run: FinalRun) -> FinalVerdict:
    if run.job_status not in protocol.TERMINAL_STATUSES:
        return FinalPending()
    head = f"Эпик {run.epic_id}, {FINAL_RUN_TITLE}, задание {run.job_id}"
    if run.job_status in UNFINISHED_HEADS:
        reason = str(run.report.get(protocol.PAYLOAD_TEXT) or "").strip()
        cause = f": {reason}" if reason else ""
        return FinalWait(f"{head}: {UNFINISHED_HEADS[run.job_status]}{cause}. {CONTINUE_HINT}")
    exit_code = run.report.get(protocol.PAYLOAD_EXIT_CODE)
    if exit_code == 0:
        return FinalGreen()
    failures = run.report.get(protocol.PAYLOAD_FAILURES) or []
    if not failures or exit_code not in TEST_FAILURE_EXIT_CODES:
        tail = str(run.report.get(protocol.PAYLOAD_TAIL) or "")[-WAIT_TAIL_CHARS:]
        return FinalWait(f"{head}: упал не из-за тестов, код {exit_code}. {CONTINUE_HINT}\n{tail}")
    if run.fix_rounds >= protocol.EPIC_MAX_FINAL_FIX_ROUNDS:
        names = "\n".join(f"- {name}" for name in failure_names(failures))
        return FinalWait(
            f"{head}: тесты падают и после починок (кругов: {run.fix_rounds}). {CONTINUE_HINT}\n{names}"
        )
    summary = run.report.get(protocol.PAYLOAD_SUMMARY) or {}
    failed_total = summary.get(protocol.SUMMARY_FAILED, 0) + summary.get(protocol.SUMMARY_ERRORS, 0)
    return FinalFix(failures, failed_total)


def _short_reason(failure: Mapping[str, str]) -> str:
    lines = failure.get(protocol.FAILURE_EXCERPT, "").strip().splitlines()
    return lines[0][:REASON_CHARS] if lines else ""


def _failure_line(failure: Mapping[str, str]) -> str:
    reason = _short_reason(failure)
    return f"- {failure[protocol.FAILURE_NAME]}" + (f" — {reason}" if reason else "")


def failed_test_files(names: Collection[str], existing: Collection[str]) -> list[str]:
    heads = {name.split("::", 1)[0] for name in names}
    found = []
    for path in plan_test_files(existing):
        module = path.removesuffix(".py").replace("/", ".")
        if any(head in (path, module) or head.startswith(module + ".") for head in heads):
            found.append(path)
    return found


def fix_task_text(job_id: str, verdict: FinalFix, test_files: Sequence[str]) -> str:
    goal = [
        f"Полный прогон тестов эпика красный (задание {job_id}). После правки эти тесты проходят:",
        *(_failure_line(failure) for failure in verdict.failures),
    ]
    if verdict.failed_total > len(verdict.failures):
        goal.append(
            f"Всего упало {verdict.failed_total}, здесь первые {len(verdict.failures)}; "
            "ищи общую причину."
        )
    bounds = [FIX_BOUNDS]
    if test_files:
        bounds.append(CHECK_LINE.format(files=" ".join(test_files)))
    return compose_task(
        {protocol.TASK_GOAL: "\n".join(goal), protocol.TASK_BOUNDS: "\n".join(bounds)}
    )
