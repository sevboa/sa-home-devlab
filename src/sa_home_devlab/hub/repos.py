from __future__ import annotations

from pathlib import Path


async def list_wip_branches(git_root: Path, project: str) -> list[str]:
    return []


async def delete_branch(git_root: Path, project: str, branch: str) -> None:
    pass
