from __future__ import annotations

import sys

import pytest

from sa_home_devlab.agent.pytest_failures import failure_report, failures_by_reason
from sa_home_devlab.agent.sandbox import LocalSandbox

BROKEN_TESTS = '''
import pytest


def build(*, model):
    return model


@pytest.fixture
def broken_fixture():
    raise RuntimeError("fixture broke")


@pytest.mark.parametrize("name", ["one", "two", "with::colons"])
def test_with_a_name_long_enough_to_push_the_reason_out_of_the_summary_line(name):
    build()


class TestGroup:
    def test_values(self):
        assert [1] == [2]


def test_setup(broken_fixture):
    pass


def test_missing_fixture(nowhere):
    pass


def test_chained():
    try:
        {}["key"]
    except KeyError as error:
        raise ValueError("outer") from error


def test_address():
    raise ValueError(f"at {hex(0x7F0000000000 + id(object()))}")


def test_long():
    raise ValueError("x" * 500)
'''
MISSING_MODEL = "TypeError: build() missing 1 required keyword-only argument: 'model'"
LONG_NAME = "test_with_a_name_long_enough_to_push_the_reason_out_of_the_summary_line"


async def broken_output(root, *flags):
    (root / "test_broken.py").write_text(BROKEN_TESTS)
    (root / "test_syntax.py").write_text("def broken(:\n    pass\n")
    argv = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"]
    argv += ["--continue-on-collection-errors", *flags]
    return (await LocalSandbox(root).exec(argv, 120)).output


@pytest.mark.parametrize("flags", [(), ("--tb=short",)])
async def test_reasons_come_from_tracebacks_and_group_equal_failures(tmp_path, flags):
    groups = failures_by_reason(await broken_output(tmp_path, *flags))
    reasons = {name.split(" ", 1)[1]: reason for reason, names in groups.items() for name in names}
    assert groups[MISSING_MODEL] == [
        f"FAILED test_broken.py::{LONG_NAME}[{name}]" for name in ("one", "two", "with::colons")
    ]
    assert reasons["test_broken.py::TestGroup::test_values"] == "assert [1] == [2]"
    assert reasons["test_broken.py::test_setup"] == "RuntimeError: fixture broke"
    assert reasons["test_broken.py::test_missing_fixture"] == "fixture 'nowhere' not found"
    assert reasons["test_broken.py::test_chained"] == "ValueError: outer"
    assert reasons["test_broken.py::test_address"] == "ValueError: at 0x…"
    assert len(reasons["test_broken.py::test_long"]) == 200
    assert reasons["test_syntax.py"].startswith("SyntaxError:")


async def test_all_names_stay_when_tracebacks_are_disabled(tmp_path):
    groups = failures_by_reason(await broken_output(tmp_path, "--tb=no"))
    assert sum(len(names) for names in groups.values()) == 10


def failed_output(reasons):
    lines = [f"FAILED tests/test_a.py::test_{i:03} - {reason}" for i, reason in enumerate(reasons)]
    return "\n".join(["log " * 2000, *lines, f"{len(lines)} failed in 1s"])


@pytest.mark.parametrize(
    ("reasons", "limit", "shown", "tail"),
    [
        (["same"] * 13, 2000, 13, True),
        ([f"reason {i} " + "x" * 300 for i in range(20)], 2500, 20, False),
        ([f"reason {i} " + "x" * 300 for i in range(20)], 1000, 20, True),
        (["same"] * 200, 1000, 28, False),
    ],
)
def test_names_fill_the_limit_before_reasons_and_tail(reasons, limit, shown, tail):
    report = failure_report(failed_output(reasons), limit)
    names = {line for line in report.splitlines() if line.startswith("FAILED ") and " - " not in line}
    assert len(report) <= limit
    assert report.splitlines()[0] == f"упавшие тесты: {len(reasons)}"
    assert len(names) == shown
    assert ("хвост вывода:" in report) is tail
    omitted = len(reasons) - shown
    assert report.endswith(f"не поместилось имён: {omitted}") is bool(omitted)


def test_rare_reason_survives_a_huge_group():
    report = failure_report(failed_output(["same"] * 200 + ["rare"]), 1000)
    assert "1 × rare\nFAILED tests/test_a.py::test_200" in report
    assert "200 × same" in report
