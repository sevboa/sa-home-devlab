from __future__ import annotations

import importlib.util
import os
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT_PATH = REPO_ROOT / "tools" / "check_imports.py"
LEGACY_PATH = REPO_ROOT / "tools" / "legacy_imports.toml"


def _load_checker():
    spec = importlib.util.spec_from_file_location("check_imports_mod", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write(root: Path, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def test_live_repo_has_no_new_import_violations():
    checker = _load_checker()
    violations, stale = checker.check_repository(REPO_ROOT, LEGACY_PATH)
    assert violations == []
    if os.environ.get("DEVLAB_STRICT_IMPORTS") == "1":
        assert stale == []


@pytest.mark.parametrize(
    ("rel", "source"),
    [
        ("src/sa_home_devlab/agent/new_mod.py", "from sa_home_devlab.hub.queue import Job\n"),
        ("src/sa_home_devlab/agent/new_mod.py", "from ..hub.queue import Job\n"),
        ("src/sa_home_devlab/agent/new_mod.py", "from .. import hub\n"),
        ("src/sa_home_devlab/protocol.py", "from sa_home_devlab import usage\n"),
        ("src/sa_home_devlab/protocol.py", "from sa_home_node.time import utc_now\n"),
        ("src/sa_home_devlab/wire.py", "from sa_home_devlab.hub.queue import Job\n"),
        ("src/sa_home_devlab/wire.py", "from sa_home_node.time import utc_now\n"),
    ],
)
@pytest.mark.parametrize("stale_mode", ["warn", "error"])
def test_new_boundary_violation_fails_in_both_stale_modes(tmp_path, rel, source, stale_mode):
    checker = _load_checker()
    _write(tmp_path, rel, source)
    legacy = tmp_path / "legacy.toml"
    legacy.write_text("", encoding="utf-8")
    code = checker.main(["--root", str(tmp_path), "--legacy", str(legacy), "--stale", stale_mode])
    assert code == 1


def test_wire_allows_protocol_import(tmp_path):
    checker = _load_checker()
    _write(tmp_path, "src/sa_home_devlab/wire.py", "from sa_home_devlab.protocol import STATUS_RUNNING\n")
    _write(tmp_path, "src/sa_home_devlab/protocol.py", "STATUS_RUNNING = 'running'\n")
    legacy = tmp_path / "legacy.toml"
    legacy.write_text("", encoding="utf-8")
    code = checker.main(["--root", str(tmp_path), "--legacy", str(legacy), "--stale", "error"])
    assert code == 0


def test_stale_legacy_entry_warns_or_fails_by_mode(tmp_path, capsys):
    checker = _load_checker()
    _write(tmp_path, "src/sa_home_devlab/agent/clean.py", "VALUE = 1\n")
    legacy = tmp_path / "legacy.toml"
    legacy.write_text('[[known]]\nsource = "agent/clean.py"\ntarget = "hub.queue"\n', encoding="utf-8")
    warn_code = checker.main(["--root", str(tmp_path), "--legacy", str(legacy), "--stale", "warn"])
    warn_out = capsys.readouterr().out
    assert warn_code == 0
    assert "ПРЕДУПРЕЖДЕНИЕ" in warn_out
    assert "agent/clean.py -> hub.queue" in warn_out
    error_code = checker.main(["--root", str(tmp_path), "--legacy", str(legacy), "--stale", "error"])
    error_out = capsys.readouterr().out
    assert error_code == 1
    assert "ОШИБКА" in error_out
    assert "agent/clean.py -> hub.queue" in error_out
