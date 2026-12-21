from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest

from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.sandbox import ExecResult, LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec


class FakeTySandbox(LocalSandbox):
    def __init__(
        self,
        root: Path,
        digests: dict[str, str],
        *,
        existing_on_base: set[str] | None = None,
        cur_full: ExecResult | None = None,
        cur_concise: ExecResult | None = None,
        base_concise: ExecResult | None = None,
    ) -> None:
        super().__init__(root)
        self._digests = digests
        self._existing_on_base = set(digests) if existing_on_base is None else existing_on_base
        self._cur_full = ExecResult(0, "ok") if cur_full is None else cur_full
        self._cur_concise = ExecResult(0, "ok") if cur_concise is None else cur_concise
        self._base_concise = base_concise
        self.exec_calls: list[list[str]] = []
        self.base_calls: list[list[str]] = []

    async def changed_digests(self) -> dict[str, str]:
        return dict(self._digests)

    async def changed_paths(self) -> list[str]:
        return list(self._digests)

    async def base_bytes(self, path: str) -> bytes | None:
        if path in self._existing_on_base:
            return b"base"
        return None

    async def exec(self, argv, timeout_s):
        self.exec_calls.append(list(argv))
        if "--output-format=concise" in argv:
            return self._cur_concise
        return self._cur_full

    async def exec_on_base(self, argv, timeout_s):
        self.base_calls.append(list(argv))
        return self._base_concise


async def test_path_in_scope_glob_and_dot(tmp_path):
    digests = {
        "src/a.py": "1",
        "plugins/alpha/src/a.py": "1",
        "plugins/alpha/tests/test_a.py": "1",
        "plugins/beta/extra/src/x.py": "1",
    }
    sandbox = FakeTySandbox(tmp_path, digests)
    guard = FinishGuard(sandbox, AgentSpec())
    assert await guard._scoped_check_argv(("ty", "check", "src", "plugins/*/src")) == [
        "ty",
        "check",
        "src/a.py",
        "plugins/alpha/src/a.py",
    ]
    assert await guard._scoped_check_argv(("ruff", "check", ".")) == [
        "ruff",
        "check",
        "src/a.py",
        "plugins/alpha/src/a.py",
        "plugins/alpha/tests/test_a.py",
        "plugins/beta/extra/src/x.py",
    ]


async def test_clean_ty_skips_exec_on_base(tmp_path):
    sandbox = FakeTySandbox(tmp_path, {"src/app.py": "1"}, cur_full=ExecResult(0, "All checks passed!"))
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    assert await guard.verify_green() == []
    assert sandbox.base_calls == []


async def test_shifted_preexisting_ty_diagnostics_pass(tmp_path):
    sandbox = FakeTySandbox(
        tmp_path,
        {"src/app.py": "1"},
        cur_full=ExecResult(1, "full error output"),
        cur_concise=ExecResult(
            1,
            "src/app.py:25:10: error[invalid-assignment] Object of type `str` is not assignable to `int`\n"
            "Found 1 diagnostic\n",
        ),
        base_concise=ExecResult(
            1,
            "src/app.py:10:10: error[invalid-assignment] Object of type `str` is not assignable to `int`\n"
            "Found 1 diagnostic\n",
        ),
    )
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    assert await guard.verify_green() == []
    assert sandbox.base_calls == [["ty", "check", "--output-format=concise", "src/app.py"]]


async def test_reports_only_new_ty_diagnostic(tmp_path):
    old_diag = "error[invalid-assignment] Object of type `str` is not assignable to `int`"
    new_diag = "error[invalid-return-type] Return type mismatch"
    sandbox = FakeTySandbox(
        tmp_path,
        {"src/app.py": "1"},
        cur_full=ExecResult(1, "full error output"),
        cur_concise=ExecResult(1, f"src/app.py:20:5: {old_diag}\nsrc/app.py:30:5: {new_diag}\n"),
        base_concise=ExecResult(1, f"src/app.py:5:5: {old_diag}\n"),
    )
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "новые: 1" in failures[0]
    assert "старых на базе пропущено: 1" in failures[0]
    assert new_diag in failures[0]
    assert old_diag not in failures[0]


async def test_duplicate_existing_ty_diagnostic_counts_as_new(tmp_path):
    diag = "error[invalid-assignment] Object of type `str` is not assignable to `int`"
    sandbox = FakeTySandbox(
        tmp_path,
        {"src/app.py": "1"},
        cur_full=ExecResult(1, "full error output"),
        cur_concise=ExecResult(1, f"src/app.py:10:1: {diag}\nsrc/app.py:20:1: {diag}\n"),
        base_concise=ExecResult(1, f"src/app.py:5:1: {diag}\n"),
    )
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "новые: 1" in failures[0]
    assert "старых на базе пропущено: 1" in failures[0]


async def test_mixed_existing_and_new_file_checks_only_existing_on_base(tmp_path):
    old_diag = "error[invalid-assignment] Old mismatch"
    new_diag = "error[invalid-assignment] New mismatch"
    sandbox = FakeTySandbox(
        tmp_path,
        {"src/old.py": "1", "src/new.py": "1"},
        existing_on_base={"src/old.py"},
        cur_full=ExecResult(1, "full error output"),
        cur_concise=ExecResult(1, f"src/old.py:10:1: {old_diag}\nsrc/new.py:1:1: {new_diag}\n"),
        base_concise=ExecResult(1, f"src/old.py:2:1: {old_diag}\n"),
    )
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    failures = await guard.verify_green()
    assert sandbox.base_calls == [["ty", "check", "--output-format=concise", "src/old.py"]]
    assert len(failures) == 1
    assert "src/new.py:1:1" in failures[0]
    assert "src/old.py:10:1" not in failures[0]


@pytest.mark.parametrize(
    "base_result",
    [
        None,
        ExecResult(-1, "", timed_out=True),
        ExecResult(2, "ty configuration error"),
        ExecResult(1, "unparseable output"),
    ],
)
async def test_base_failure_falls_back_to_full_file_error(tmp_path, base_result):
    sandbox = FakeTySandbox(
        tmp_path,
        {"src/app.py": "1"},
        cur_full=ExecResult(1, "full error details"),
        cur_concise=ExecResult(1, "src/app.py:1:1: error[invalid-assignment] bad\n"),
        base_concise=base_result,
    )
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "full error details" in failures[0]
    assert "новые:" not in failures[0]


async def test_real_ty_baseline_diff(tmp_path, monkeypatch):
    bin_dir = str(Path(sys.executable).parent)
    if (Path(bin_dir) / "ty").is_file():
        monkeypatch.setenv("PATH", bin_dir + os.pathsep + os.environ.get("PATH", ""))
    base_dir = tmp_path / "base"
    work_dir = tmp_path / "work"
    pkg = base_dir / "src" / "demo"
    pkg.mkdir(parents=True)
    (base_dir / "pyproject.toml").write_text('[tool.ty.environment]\nroot = ["./src"]\n', encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "app.py").write_text('OLD: int = "bad"\n', encoding="utf-8")
    shutil.copytree(base_dir, work_dir)
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    target = work_dir / "src" / "demo" / "app.py"
    target.write_text('OK: int = 1\nOK2: int = 2\nOLD: int = "bad"\n', encoding="utf-8")
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    assert await guard.verify_green() == []
    target.write_text('OK: int = 1\nNEW: str = 123\nOLD: int = "bad"\n', encoding="utf-8")
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "новые: 1" in failures[0]
    assert "старых на базе пропущено: 1" in failures[0]
    assert "123" in failures[0]
    assert "bad" not in failures[0]
