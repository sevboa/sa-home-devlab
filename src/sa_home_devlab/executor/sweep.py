from __future__ import annotations

import asyncio
import logging
import shutil
from collections.abc import Collection, Sequence
from pathlib import Path

from sa_home_devlab.executor.wrapper import WrapperClient

log = logging.getLogger(__name__)

JOBS_DIR = "jobs"


def remove_entry(entry: Path) -> bool:
    try:
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("Не удалось убрать %s: %s", entry, exc)
        return False
    return True


def remove_foreign_entries(work_dir: Path, keep: Collection[str]) -> int:
    removed = 0
    jobs_dir = work_dir / JOBS_DIR
    if not jobs_dir.is_dir():
        return 0
    for entry in jobs_dir.iterdir():
        if entry.name not in keep and remove_entry(entry):
            removed += 1
    return removed


async def sweep_orphans(
    wrapper: WrapperClient, work_dirs: Sequence[Path], keep: Collection[str]
) -> None:
    try:
        removed = sum([await asyncio.to_thread(remove_foreign_entries, d, keep) for d in work_dirs])
        if removed:
            log.info("Убрано осиротевших рабочих копий: %d", removed)
    except OSError as exc:
        log.warning("Уборка рабочих копий: %s", exc)
    try:
        await wrapper.sweep(keep)
    except (OSError, RuntimeError) as exc:
        log.warning("Уборка контейнеров и копий обёртки: %s", exc)
