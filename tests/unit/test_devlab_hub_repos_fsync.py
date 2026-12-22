from __future__ import annotations

import asyncio
import logging
import subprocess
from pathlib import Path
from types import SimpleNamespace

from sa_home_devlab.hub import repos


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True)


async def test_init_bare_sets_core_fsync(tmp_path: Path):
    repo = await repos.init_bare(tmp_path, "demo")
    result = await asyncio.to_thread(_git, "-C", str(repo), "config", "--get", "core.fsync")
    assert result.stdout.strip() == "objects,derived-metadata,reference"


async def test_ensure_repo_config_patches_existing_bare_repo(tmp_path: Path):
    repo = tmp_path / "legacy.git"
    await asyncio.to_thread(_git, "init", "--bare", str(repo))
    updated = await repos.ensure_repo_config(tmp_path)
    assert updated == ["legacy.git"]
    for key, expected in repos.REPO_CONFIG.items():
        got = await asyncio.to_thread(_git, "-C", str(repo), "config", "--get", key)
        assert got.stdout.strip() == expected
    assert await repos.ensure_repo_config(tmp_path) == []


def _corrupt_object(path: Path) -> None:
    path.chmod(0o644)
    path.write_bytes(b"corrupted object bytes")


async def test_fsck_all_reports_healthy_and_corrupted_repos(tmp_path: Path):
    repo = await repos.init_bare(tmp_path, "demo")
    assert await repos.fsck_all(tmp_path) == {}
    head = (await asyncio.to_thread(_git, "-C", str(repo), "rev-parse", "HEAD")).stdout.strip()
    commit_obj = repo / "objects" / head[:2] / head[2:]
    assert await asyncio.to_thread(commit_obj.is_file)
    await asyncio.to_thread(_corrupt_object, commit_obj)
    broken = await repos.fsck_all(tmp_path)
    assert "demo.git" in broken
    assert broken["demo.git"]


async def test_fsck_all_uses_low_priority_and_dedicated_timeout(tmp_path: Path, monkeypatch):
    await repos.init_bare(tmp_path, "demo")
    calls: list[tuple[list[str], float | None]] = []

    async def fake_run(argv, *, timeout=None, **_kwargs):
        calls.append((list(argv), timeout))
        return SimpleNamespace(returncode=0, stdout_text="", stderr_text="")

    monkeypatch.setattr(
        repos.shutil,
        "which",
        lambda name: f"/usr/bin/{name}" if name in ("ionice", "nice") else None,
    )
    monkeypatch.setattr(repos, "run", fake_run)
    assert await repos.fsck_all(tmp_path) == {}
    assert len(calls) == 1
    argv, timeout = calls[0]
    assert argv[:5] == ["/usr/bin/ionice", "-c3", "/usr/bin/nice", "-n", "19"]
    assert "fsck" in argv
    assert timeout == repos.FSCK_TIMEOUT_S == 900.0


async def test_fsck_all_treats_timeout_as_warning_not_corruption(tmp_path: Path, monkeypatch, caplog):
    await repos.init_bare(tmp_path, "demo")

    async def slow_run(_argv, **_kwargs):
        raise TimeoutError

    monkeypatch.setattr(repos, "run", slow_run)
    with caplog.at_level(logging.WARNING):
        broken = await repos.fsck_all(tmp_path, timeout_s=1.0)
    assert broken == {}
    assert "таймаут" in caplog.text
