from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sa_home_devlab import protocol
from sa_home_devlab.agent.sandbox import failed_test_ids
from sa_home_devlab.agent.tools_exec import without_xdist
from sa_home_devlab.executor import report as reporting
from sa_home_devlab.executor.report import Report
from sa_home_devlab.executor.runner import JUNIT_FILE, RunResult

FAILED_PREFIX = "FAILED "

PYTEST_WORD = "pytest"
JUNIT_FLAG = f"--junitxml={JUNIT_FILE}"
MAX_RERUN_FAILURES = 5
RERUN_OK_EXIT_CODES = frozenset({0, 1})
RERUN_HEADER = "перезапуск упавших тестов: {count} шт"


@dataclass(frozen=True)
class RerunPlan:
    argv: tuple[str, ...]
    ids: tuple[str, ...]


@dataclass(frozen=True)
class MergedRun:
    exit_code: int
    summary: dict[str, int]
    failures: list[dict[str, str]]
    flaky: list[dict[str, str]]
    output: bytes
    first_junit: bytes | None
    timed_out: bool


def test_key(name: str) -> str:
    segments = name.split("::")
    return "::".join([*(as_module_segment(part) for part in segments[:-1]), segments[-1]])


def as_module_segment(segment: str) -> str:
    if segment.endswith(".py"):
        segment = segment[:-3]
    return segment.replace("/", "::").replace(".", "::")


def rerun_argv(argv: Sequence[str], ids: Sequence[str]) -> tuple[str, ...]:
    return (*without_xdist([word for word in argv if word != JUNIT_FLAG]), *ids, JUNIT_FLAG)


def rerun_plan(argv: Sequence[str], result: RunResult, junit: bytes | None) -> RerunPlan | None:
    if not any(PYTEST_WORD in word for word in argv[:3]):
        return None
    if result.timed_out or result.exit_code == 0:
        return None
    text = result.output.decode("utf-8", errors="replace")
    summary = reporting.build_report(text, junit).summary
    if summary[protocol.SUMMARY_ERRORS] > 0:
        return None
    failed = summary[protocol.SUMMARY_FAILED]
    if not 0 < failed <= MAX_RERUN_FAILURES:
        return None
    ids = failed_test_ids(text)
    if len(ids) != summary[protocol.SUMMARY_FAILED]:
        return None
    return RerunPlan(argv=rerun_argv(argv, ids), ids=tuple(ids))


def merge(
    first: RunResult,
    first_junit: bytes | None,
    rerun: RunResult | None,
    rerun_junit: bytes | None,
    rerun_ids: Sequence[str],
) -> MergedRun:
    first_text = first.output.decode("utf-8", errors="replace")
    first_report = reporting.build_report(first_text, first_junit)
    rerun_report = _usable_rerun_report(rerun, rerun_junit, rerun_ids)
    if rerun_report is None:
        return MergedRun(
            exit_code=first.exit_code,
            summary=_summary(first_report.summary, []),
            failures=list(first_report.failures),
            flaky=[],
            output=_output(first.output, rerun, rerun_ids),
            first_junit=first_junit,
            timed_out=first.timed_out,
        )
    rerun_keys = {test_key(failure[protocol.FAILURE_NAME]) for failure in rerun_report.failures}
    by_line_key = _failed_line_failures(first_text)
    flaky: list[dict[str, str]] = []
    failures: list[dict[str, str]] = []
    for failure in first_report.failures:
        key = test_key(failure[protocol.FAILURE_NAME])
        if key in rerun_keys:
            failures.append(failure)
        else:
            flaky.append(by_line_key[key])
    return MergedRun(
        exit_code=0 if not failures else first.exit_code,
        summary=_summary(first_report.summary, flaky),
        failures=failures,
        flaky=flaky,
        output=_output(first.output, rerun, rerun_ids),
        first_junit=first_junit,
        timed_out=False,
    )


def _failed_line_failures(output: str) -> dict[str, dict[str, str]]:
    by_key: dict[str, dict[str, str]] = {}
    for line in output.splitlines():
        stripped = line.strip()
        if not stripped.startswith(FAILED_PREFIX):
            continue
        name, _, excerpt = stripped[len(FAILED_PREFIX) :].partition(" - ")
        entry = reporting.failure(name, excerpt)
        by_key.setdefault(test_key(name), entry)
    return by_key


def _usable_rerun_report(
    rerun: RunResult | None, rerun_junit: bytes | None, rerun_ids: Sequence[str]
) -> Report | None:
    if rerun is None or rerun.timed_out or rerun.exit_code not in RERUN_OK_EXIT_CODES:
        return None
    text = rerun.output.decode("utf-8", errors="replace")
    report = reporting.build_report(text, rerun_junit)
    summary = report.summary
    counted = summary[protocol.SUMMARY_PASSED] + summary[protocol.SUMMARY_FAILED]
    if counted != len(rerun_ids):
        return None
    if summary[protocol.SUMMARY_ERRORS] or summary[protocol.SUMMARY_SKIPPED]:
        return None
    return report


def _output(first_output: bytes, rerun: RunResult | None, rerun_ids: Sequence[str]) -> bytes:
    if not rerun_ids:
        return first_output
    parts = [first_output, RERUN_HEADER.format(count=len(rerun_ids)).encode("utf-8")]
    if rerun is not None:
        parts.append(rerun.output)
    return b"\n".join(part for part in parts if part)


def _summary(base: dict[str, int], flaky: list[dict[str, str]]) -> dict[str, int]:
    summary = dict(base)
    summary[protocol.SUMMARY_FLAKY] = len(flaky)
    summary[protocol.SUMMARY_PASSED] += len(flaky)
    summary[protocol.SUMMARY_FAILED] = max(0, summary[protocol.SUMMARY_FAILED] - len(flaky))
    return summary
