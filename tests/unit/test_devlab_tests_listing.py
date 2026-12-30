from __future__ import annotations

import subprocess
from pathlib import Path

from sa_home_devlab.hub import repos

PROJECT = "demo"


def bare_repository_with(git_root: Path, paths: list[str]) -> None:
    work = git_root / "work"
    for path in paths:
        file = work / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("", encoding="utf-8")
    git = ["git", "-C", str(work), "-c", "user.name=t", "-c", "user.email=t@localhost"]
    for command in (["init", "-q", "-b", "main"], ["add", "."], ["commit", "-q", "-m", "base"]):
        subprocess.run([*git, *command], check=True)
    bare = repos.repo_path(git_root, PROJECT)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True)


async def test_listing_names_tests_of_the_repository_and_of_its_packages(tmp_path):
    listed = ["plugins/demo/tests/test_one.py", "tests/unit/test_two.py"]
    bare_repository_with(tmp_path, [*listed, "ref/sample/tests/test_three.py", "src/demo/tests.py"])
    assert await repos.tests_listing(tmp_path, PROJECT, "main") == listed
