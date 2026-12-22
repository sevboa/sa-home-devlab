from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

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


async def test_fsck_all_reports_healthy_and_corrupted_repos(tmp_path: Path):
    repo = await repos.init_bare(tmp_path, "demo")
    assert await repos.fsck_all(tmp_path) == {}
    objects = [p for p in (repo / "objects").rglob("*") if p.is_file() and "pack" not in p.parts]
    assert objects
    objects[0].chmod(0o644)
    objects[0].write_bytes(b"corrupted object bytes")
    broken = await repos.fsck_all(tmp_path)
    assert "demo.git" in broken
    assert broken["demo.git"]
