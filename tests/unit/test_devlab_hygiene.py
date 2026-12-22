from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tokenize
from pathlib import Path

import pytest

from sa_home_devlab.hygiene import (
    FileStats,
    Finding,
    check_bytes,
    check_paths,
    check_python_source,
    check_text,
    diff_findings,
)
from sa_home_devlab.hygiene.checker import ENV_FORBID_REGEX
from sa_home_devlab.hygiene.cli import main


def test_docstrings_rejected_everywhere_including_protocol() -> None:
    source = (
        '"module doc"\n'
        "from typing import Protocol\n"
        "class Contract(Protocol):\n"
        '    "class doc"\n'
        "    def run(self) -> None:\n"
        '        "method doc"\n'
        "async def worker() -> None:\n"
        '    "async doc"\n'
    )
    findings, stats = check_python_source(source, "sample.py")
    assert stats.why == 0
    assert stats.invariant == 0
    assert [item.code for item in findings] == ["docstring", "docstring", "docstring", "docstring"]


@pytest.mark.parametrize(
    "line",
    [
        "x = 1  " + "#" + " noqa: E501\n",
        "x = 1  " + "#" + " type: ignore[assignment]\n",
        "x = 1  " + "#" + " pragma: no cover\n",
        "x = 1  " + "#" + " fmt: off\n",
        "x = 1  " + "#" + " ruff: noqa\n",
    ],
)
def test_pragmas_allowed(line: str) -> None:
    findings, stats = check_python_source(line, "ok.py")
    assert findings == []
    assert stats.why == 0
    assert stats.invariant == 0


def test_plain_comment_rejected() -> None:
    source = "x = 1\n" + "#" + " plain note\n"
    findings, _ = check_python_source(source, "bad.py")
    assert [item.code for item in findings] == ["comment"]
    assert findings[0].line == 2


def test_why_and_invariant_accepted_and_counted() -> None:
    source = (
        "#" + " WHY: external API requires explicit timeout\n"
        "#" + " INVARIANT: cursor stays monotonic\n"
        "x = 1\n"
    )
    findings, stats = check_python_source(source, "ok.py")
    assert findings == []
    assert stats.why == 1
    assert stats.invariant == 1


@pytest.mark.parametrize("tag", ["WHY", "INVARIANT"])
def test_empty_why_or_invariant_rejected(tag: str) -> None:
    source = "#" + f" {tag}:   \n"
    findings, stats = check_python_source(source, "empty.py")
    assert [item.code for item in findings] == ["empty_why"]
    assert stats.why == 0
    assert stats.invariant == 0


def test_why_too_long_rejected() -> None:
    long_line = "#" + " WHY: " + ("a" * 100) + "\n"
    findings, stats = check_python_source(long_line, "long.py", max_why_len=100)
    assert [item.code for item in findings] == ["why_too_long"]
    assert stats.why == 1


def test_too_many_why_rejected() -> None:
    lines = "".join("#" + f" WHY: reason {i}\n" for i in range(6))
    findings, stats = check_python_source(lines, "dense.py", max_why=5)
    assert [item.code for item in findings] == ["too_many_why"]
    assert stats.why == 6


def test_public_checks_cgnat_and_env_regex(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bad_ip = tmp_path / "bad_ip.py"
    bad_ip.write_text('HOST = "' + "100." + '80.1.2"\n', encoding="utf-8")
    ok_ip = tmp_path / "ok_ip.py"
    ok_ip.write_text('HOST = "100.64.0.1"\n', encoding="utf-8")
    bad_env = tmp_path / "notes.md"
    bad_env.write_text("contains env-secret token\n", encoding="utf-8")

    monkeypatch.setenv(ENV_FORBID_REGEX, r"env-secret")
    code_private = main([str(tmp_path)])
    assert code_private == 0

    report = check_paths(
        [tmp_path],
        public=True,
        env_regex=r"env-secret",
        forbid_hint="rename",
    )
    hits = {(Path(item.path).name, item.code) for item in report.findings}
    assert hits == {("bad_ip.py", "forbidden"), ("notes.md", "forbidden")}
    assert all("rename" in item.message for item in report.findings)


def test_forbid_regex_and_forbid_file(tmp_path: Path) -> None:
    target = tmp_path / "doc.md"
    target.write_text("alpha\nbeta file-token gamma\ncli-word\n", encoding="utf-8")
    rules = tmp_path / "rules.txt"
    rules.write_text("\n" + "#" + " ignored\nfile-token\n", encoding="utf-8")

    report = check_paths(
        [target],
        forbid_regexes=[r"cli-word"],
        forbid_files=[rules],
    )
    assert [(item.line, item.code) for item in report.findings] == [
        (2, "forbidden"),
        (3, "forbidden"),
    ]


def test_exclude_part_and_py_only(tmp_path: Path) -> None:
    skipped = tmp_path / "webui-tools"
    skipped.mkdir()
    (skipped / "ignored.py").write_text("#" + " ignored comment\n", encoding="utf-8")
    doc = tmp_path / "note.md"
    doc.write_text("cli-word\n", encoding="utf-8")
    code = tmp_path / "mod.py"
    code.write_text("VALUE = 1\n", encoding="utf-8")

    report = check_paths(
        [tmp_path],
        forbid_regexes=[r"cli-word"],
        exclude_parts=["webui-tools"],
        py_only=True,
    )
    assert report.findings == []
    assert report.files_checked == 1
    assert report.py_files_checked == 1


def test_stats_json_output_and_exit_codes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clean = tmp_path / "clean.py"
    clean.write_text(
        "#" + " WHY: keep deterministic\n" + "#" + " INVARIANT: non-empty\nx = 1\n",
        encoding="utf-8",
    )
    code_ok = main(["--stats-json", str(tmp_path)])
    captured_ok = capsys.readouterr()
    assert code_ok == 0
    assert captured_ok.err == ""
    data_ok = json.loads(captured_ok.out)
    assert data_ok["why"] == 1
    assert data_ok["invariant"] == 1
    assert data_ok["total_annotated"] == 2
    assert data_ok["error_count"] == 0
    assert list(data_ok["by_file"].values()) == [{"why": 1, "invariant": 1}]

    bad = tmp_path / "bad.py"
    bad.write_text("#" + " oops\n", encoding="utf-8")
    code_err = main(["--stats-json", str(tmp_path)])
    captured_err = capsys.readouterr()
    assert code_err == 1
    assert "bad.py:1" in captured_err.err
    data_err = json.loads(captured_err.out)
    assert data_err["error_count"] == 1


def test_syntax_and_token_errors_do_not_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = "def bad(:\nVALUE = 'secret-alpha'\n"
    findings, stats = check_text(
        broken,
        "broken.py",
        patterns=[re.compile(r"secret-alpha", re.IGNORECASE)],
    )
    assert stats == FileStats()
    assert [(item.line, item.code) for item in findings] == [(1, "syntax"), (2, "forbidden")]
    assert "broken.py:1" in findings[0].format()

    def raise_token_error(_readline):
        raise tokenize.TokenError("EOF in multi-line string", (3, 0))

    monkeypatch.setattr(tokenize, "generate_tokens", raise_token_error)
    tok_findings, _ = check_python_source("x = 1\n", "tok.py")
    assert [(item.line, item.code) for item in tok_findings] == [(3, "syntax")]


def test_check_bytes_handles_non_utf8() -> None:
    py_findings, py_stats = check_bytes(b"\xff\xfe", "bad.py")
    assert py_stats == FileStats()
    assert [(item.line, item.code) for item in py_findings] == [(1, "encoding")]

    md_findings, md_stats = check_bytes(
        b"\xff secret-alpha\n",
        "note.md",
        patterns=[re.compile(r"secret-alpha", re.IGNORECASE)],
    )
    assert md_stats is None
    assert [(item.line, item.code) for item in md_findings] == [(1, "forbidden")]


def test_diff_findings_shifts_duplicates_and_too_many_why() -> None:
    base = [
        Finding("a.py", 2, "comment", "комментарий: " + "#" + " old"),
        Finding("a.py", 5, "comment", "комментарий: " + "#" + " dup"),
    ]
    current = [
        Finding("a.py", 10, "comment", "комментарий: " + "#" + " old"),
        Finding("a.py", 12, "comment", "комментарий: " + "#" + " dup"),
        Finding("a.py", 15, "comment", "комментарий: " + "#" + " dup"),
    ]
    new_items, excused = diff_findings(current, base)
    assert excused == 2
    assert [(item.line, item.code) for item in new_items] == [(15, "comment")]

    base_6 = [Finding("a.py", 1, "too_many_why", "слишком много # WHY:/# INVARIANT: (6 > 5)")]
    base_7 = [Finding("a.py", 1, "too_many_why", "слишком много # WHY:/# INVARIANT: (7 > 5)")]
    cur_6 = [Finding("a.py", 1, "too_many_why", "слишком много # WHY:/# INVARIANT: (6 > 5)")]
    cur_7 = [Finding("a.py", 1, "too_many_why", "слишком много # WHY:/# INVARIANT: (7 > 5)")]

    assert diff_findings(cur_6, base_6, current_stats=FileStats(why=6), base_stats=FileStats(why=6)) == (
        [],
        1,
    )
    assert diff_findings(cur_6, base_7, current_stats=FileStats(why=6), base_stats=FileStats(why=7)) == (
        [],
        1,
    )
    grown, excused_grown = diff_findings(
        cur_7, base_6, current_stats=FileStats(why=7), base_stats=FileStats(why=6)
    )
    assert excused_grown == 0
    assert grown == cur_7
    crossed, excused_crossed = diff_findings(
        cur_6, [], current_stats=FileStats(why=6), base_stats=FileStats(why=5)
    )
    assert excused_crossed == 0
    assert crossed == cur_6


def test_python_module_cli_subprocess(tmp_path: Path) -> None:
    target = tmp_path / "mod.py"
    target.write_text("#" + " WHY: keep explicit\nx = 1\n", encoding="utf-8")
    src_dir = str(Path(__file__).resolve().parents[2] / "src")
    env = dict(os.environ)
    env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
    proc = subprocess.run(
        [sys.executable, "-m", "sa_home_devlab.hygiene", "--stats-json", str(target)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stderr == ""
    data = json.loads(proc.stdout)
    assert data["why"] == 1
    assert data["error_count"] == 0
