from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.sandbox import LocalSandbox, SandboxPathError
from sa_home_devlab.agent.spec import AgentSpec, HygieneSpec
from sa_home_devlab.executor.spec import SpecError, parse_spec


def _make_pair(tmp_path: Path, files: dict[str, str]) -> tuple[Path, Path]:
    base_dir = tmp_path / "base"
    work_dir = tmp_path / "work"
    base_dir.mkdir()
    for rel, content in files.items():
        target = base_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    shutil.copytree(base_dir, work_dir)
    return base_dir, work_dir


def test_parse_hygiene_spec_defaults_and_fields() -> None:
    default_spec = AgentSpec.from_project(parse_spec(None))
    assert default_spec.hygiene == HygieneSpec()
    assert default_spec.hygiene.enabled is False

    raw = (
        b"[hygiene]\n"
        b"enabled = true\n"
        b"public = true\n"
        b'forbid_regex = "secret-alpha|secret-beta"\n'
        b'forbid_hint = "rename token"\n'
        b"max_why = 3\n"
        b"max_why_len = 80\n"
        b'exclude_parts = ["webui-tools", "plans"]\n'
        b"py_only = true\n"
    )
    parsed = AgentSpec.from_project(parse_spec(raw))
    assert parsed.hygiene == HygieneSpec(
        enabled=True,
        public=True,
        forbid_regex="secret-alpha|secret-beta",
        forbid_hint="rename token",
        max_why=3,
        max_why_len=80,
        exclude_parts=("webui-tools", "plans"),
        py_only=True,
    )


@pytest.mark.parametrize(
    "raw",
    [
        b"[hygiene]\nunknown = true\n",
        b'[hygiene]\nforbid_regex = "([unclosed"\n',
        b"[hygiene]\nmax_why = -1\n",
        b"[hygiene]\nmax_why_len = 0\n",
    ],
)
def test_parse_hygiene_spec_rejects_invalid(raw: bytes) -> None:
    with pytest.raises(SpecError):
        parse_spec(raw)


async def test_disabled_by_default_allows_comment(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(tmp_path, {"src/app.py": "VALUE = 1\n"})
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    (work_dir / "src/app.py").write_text("#" + " note\nVALUE = 2\n", encoding="utf-8")
    assert await FinishGuard(sandbox, AgentSpec()).verify_green() == []


async def test_reports_new_comment_and_docstring_with_file_line(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(tmp_path, {"src/app.py": "VALUE = 1\n"})
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    (work_dir / "src/app.py").write_text(
        '"module doc"\n' + "#" + " inline note\nVALUE = 2\n",
        encoding="utf-8",
    )
    spec = AgentSpec(hygiene=HygieneSpec(enabled=True))
    failures = await FinishGuard(sandbox, spec).verify_green()
    assert len(failures) == 1
    assert "страж гигиены красный (новые: 2)" in failures[0]
    assert "src/app.py:1: докстринг" in failures[0]
    assert "src/app.py:2: комментарий:" in failures[0]


async def test_shifted_old_finding_excused_and_new_reported(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(tmp_path, {"src/app.py": "#" + " old note\nVALUE = 1\n"})
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    target = work_dir / "src/app.py"
    target.write_text("HEADER = 0\n" + "#" + " old note\nVALUE = 2\n", encoding="utf-8")
    spec = AgentSpec(hygiene=HygieneSpec(enabled=True))
    guard = FinishGuard(sandbox, spec)
    assert await guard.verify_green() == []

    target.write_text(
        "HEADER = 0\n" + "#" + " old note\n" + "#" + " new note\nVALUE = 2\n",
        encoding="utf-8",
    )
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "новые: 1, старых на базе пропущено: 1" in failures[0]
    assert "src/app.py:3: комментарий:" in failures[0]
    assert "old note" not in failures[0]


async def test_new_file_checked_in_full(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(tmp_path, {"src/base.py": "OK = 1\n"})
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    (work_dir / "src/new.py").write_text("#" + " added\n", encoding="utf-8")
    spec = AgentSpec(hygiene=HygieneSpec(enabled=True))
    failures = await FinishGuard(sandbox, spec).verify_green()
    assert len(failures) == 1
    assert "новые: 1" in failures[0]
    assert "src/new.py:1" in failures[0]


async def test_public_forbid_regex_checks_md_and_cgnat_without_leaking_regex(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(
        tmp_path,
        {
            "docs/note.md": "legacy secret-alpha line\n",
            "src/net.py": 'HOST = "100.64.0.1"\n',
        },
    )
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    (work_dir / "docs/note.md").write_text(
        "legacy secret-alpha line\nfresh secret-alpha line\n",
        encoding="utf-8",
    )
    (work_dir / "src/net.py").write_text('HOST = "' + "100." + '80.1.2"\n', encoding="utf-8")
    spec = AgentSpec(
        hygiene=HygieneSpec(
            enabled=True,
            public=True,
            forbid_regex=r"secret-alpha|secret-beta",
            forbid_hint="rename token",
        )
    )
    failures = await FinishGuard(sandbox, spec).verify_green()
    assert len(failures) == 1
    assert "новые: 2, старых на базе пропущено: 1" in failures[0]
    assert "docs/note.md:2" in failures[0]
    assert "src/net.py:1" in failures[0]
    assert "rename token" in failures[0]
    assert "secret-beta" not in failures[0]


async def test_exclude_parts_and_deleted_py_file(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(
        tmp_path,
        {
            "src/old.py": "#" + " old\n",
            "plans/spec.json": '{"a": "secret-alpha"}\n',
            "plugins/demo/webui-tools/gen.py": "X = 1\n",
        },
    )
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    (work_dir / "src/old.py").unlink()
    (work_dir / "plans/spec.json").write_text('{"b": "secret-alpha"}\n', encoding="utf-8")
    (work_dir / "plugins/demo/webui-tools/gen.py").write_text("#" + " ignored\n", encoding="utf-8")
    spec = AgentSpec(
        hygiene=HygieneSpec(
            enabled=True,
            public=True,
            forbid_regex=r"secret-alpha",
            exclude_parts=("webui-tools", "plans"),
        )
    )
    assert await FinishGuard(sandbox, spec).verify_green() == []


async def test_why_limits_transitions_in_guard(tmp_path: Path) -> None:
    seven = "".join("#" + f" WHY: reason {i}\n" for i in range(7))
    six = "".join("#" + f" WHY: reason {i}\n" for i in range(6))
    eight = "".join("#" + f" WHY: reason {i}\n" for i in range(8))
    base_dir, work_dir = _make_pair(tmp_path, {"src/a.py": seven})
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    spec = AgentSpec(hygiene=HygieneSpec(enabled=True, max_why=5, max_why_len=100))
    guard = FinishGuard(sandbox, spec)

    (work_dir / "src/a.py").write_text(six, encoding="utf-8")
    assert await guard.verify_green() == []

    (work_dir / "src/a.py").write_text(eight, encoding="utf-8")
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "слишком много # WHY:/# INVARIANT: (8 > 5)" in failures[0]


async def test_clean_fast_path_skips_base_bytes_and_verify_step_runs_hygiene(tmp_path: Path) -> None:
    class SpySandbox(LocalSandbox):
        def __init__(self, root: Path, base_root: Path) -> None:
            super().__init__(root, base_root=base_root)
            self.base_calls: list[str] = []

        async def base_bytes(self, path: str) -> bytes | None:
            self.base_calls.append(path)
            return await super().base_bytes(path)

    base_dir, work_dir = _make_pair(tmp_path, {"src/clean.py": "X = 1\n"})
    sandbox = SpySandbox(work_dir, base_dir)
    target = work_dir / "src/clean.py"
    target.write_text("#" + " WHY: explicit reason\nX = 2\n", encoding="utf-8")
    spec = AgentSpec(hygiene=HygieneSpec(enabled=True))
    guard = FinishGuard(sandbox, spec)
    assert await guard.verify_green() == []
    assert sandbox.base_calls == []

    target.write_text("#" + " plain note\nX = 2\n", encoding="utf-8")
    step_failures = await guard.verify_step()
    assert len(step_failures) == 1
    assert "src/clean.py:1" in step_failures[0]


async def test_syntax_error_and_secret_path_handled_safely(tmp_path: Path) -> None:
    class SecretSpySandbox(LocalSandbox):
        async def read_bytes(self, path: str) -> bytes | None:
            if path == "src/secret.py":
                raise SandboxPathError("blocked")
            return await super().read_bytes(path)

    base_dir, work_dir = _make_pair(
        tmp_path,
        {"src/bad.py": "X = 1\n", "src/secret.py": "S = 1\n"},
    )
    sandbox = SecretSpySandbox(work_dir, base_root=base_dir)
    (work_dir / "src/bad.py").write_text("def broken(:\n", encoding="utf-8")
    (work_dir / "src/secret.py").write_text("#" + " secret\n", encoding="utf-8")
    spec = AgentSpec(hygiene=HygieneSpec(enabled=True))
    failures = await FinishGuard(sandbox, spec).verify_green()
    assert len(failures) == 1
    assert "src/bad.py:1: синтаксическая ошибка" in failures[0]
    assert "secret.py" not in failures[0]


async def test_cgnat_address_caught_and_doc_example_allowed(tmp_path: Path) -> None:
    base_dir, work_dir = _make_pair(tmp_path, {"src/addr.py": 'HOST = "100.64.0.1"\n'})
    sandbox = LocalSandbox(work_dir, base_root=base_dir)
    spec = AgentSpec(
        hygiene=HygieneSpec(
            enabled=True,
            public=True,
            forbid_regex=r"secret-alpha|(?<![\d.])100\.(?!64\.0\.\d(?!\d))\d{1,3}\.\d{1,3}",
        )
    )
    guard = FinishGuard(sandbox, spec)
    target = work_dir / "src/addr.py"

    target.write_text('HOST = "100.64.0.1"\nPORT = 80\n', encoding="utf-8")
    assert await guard.verify_green() == []

    target.write_text('HOST = "' + "100." + '12.34"\n', encoding="utf-8")
    cgnat_failures = await guard.verify_green()
    assert len(cgnat_failures) == 1
    assert "новые: 1" in cgnat_failures[0]
    assert "src/addr.py:1" in cgnat_failures[0]

    target.write_text('HOST = "' + "100." + '64.0.12"\n', encoding="utf-8")
    extended_failures = await guard.verify_green()
    assert len(extended_failures) == 1
    assert "новые: 1" in extended_failures[0]
    assert "src/addr.py:1" in extended_failures[0]
