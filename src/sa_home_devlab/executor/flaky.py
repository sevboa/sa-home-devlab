from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sa_home_devlab import protocol
from sa_home_devlab.agent.sandbox import failed_test_ids
from sa_home_devlab.agent.tools_exec import without_xdist
from sa_home_devlab.executor import report as reporting
from sa_home_devlab.executor.runner import JUNIT_FILE, RunResult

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
    if not ids:
        return None
    return RerunPlan(argv=rerun_argv(argv, ids), ids=tuple(ids))


def merge(
    first: RunResult,
    first_junit: bytes | None,
    rerun: RunResult | None,
    rerun_junit: bytes | None,
) -> MergedRun:
    first_text = first.output.decode("utf-8", errors="replace")
    first_report = reporting.build_report(first_text, first_junit)
    usable = rerun is not None and not rerun.timed_out and rerun.exit_code in RERUN_OK_EXIT_CODES
    if not usable:
        return MergedRun(
            exit_code=first.exit_code,
            summary=_summary(first_report.summary, [], rerun is not None),
            failures=list(first_report.failures),
            flaky=[],
            output=first.output,
            first_junit=first_junit,
            timed_out=first.timed_out,
        )
    assert rerun is not None
    rerun_text = rerun.output.decode("utf-8", errors="replace")
    rerun_report = reporting.build_report(rerun_text, rerun_junit)
    rerun_keys = {test_key(failure[protocol.FAILURE_NAME]) for failure in rerun_report.failures}
    by_line_key = {
        test_key(failure[protocol.FAILURE_NAME]): failure
        for failure in reporting.parse_text(first_text).failures
    }
    flaky: list[dict[str, str]] = []
    failures: list[dict[str, str]] = []
    for failure in first_report.failures:
        key = test_key(failure[protocol.FAILURE_NAME])
        if key in rerun_keys:
            failures.append(failure)
        else:
            flaky.append(by_line_key.get(key, failure))
    output = b"\n".join(
        (first.output, RERUN_HEADER.format(count=len(flaky)).encode("utf-8"), rerun.output)
    )
    return MergedRun(
        exit_code=0 if not failures else first.exit_code,
        summary=_summary(first_report.summary, flaky, True),
        failures=failures,
        flaky=flaky,
        output=output,
        first_junit=first_junit,
        timed_out=False,
    )


def _summary(base: dict[str, int], flaky: list[dict[str, str]], rerun_happened: bool) -> dict[str, int]:
    summary = dict(base)
    if rerun_happened:
        summary[protocol.SUMMARY_FLAKY] = len(flaky)
    summary[protocol.SUMMARY_PASSED] += len(flaky)
    summary[protocol.SUMMARY_FAILED] = max(0, summary[protocol.SUMMARY_FAILED] - len(flaky))
    return summary
