from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sa_home_devlab.sqlite_backup import (
    HUB_BACKUP_PREFIX,
    HUB_DB_NAME,
    create_sqlite_backup,
    latest_valid_backup,
    restore_sqlite_backup,
)

log = logging.getLogger(__name__)


async def take_backup(db_path: Path, backup_dir: Path, *, keep: int = 7) -> Path:
    return await asyncio.to_thread(
        create_sqlite_backup,
        db_path,
        backup_dir,
        prefix=HUB_BACKUP_PREFIX,
        keep=keep,
    )


def select_latest_valid_backup(backup_dir: Path) -> Path | None:
    return latest_valid_backup(backup_dir, prefix=HUB_BACKUP_PREFIX)


def restore_hub_backup(
    data_dir: Path,
    backup_dir: Path,
    *,
    source: Path | None = None,
) -> tuple[Path, Path | None]:
    return restore_sqlite_backup(
        data_dir / HUB_DB_NAME,
        backup_dir,
        prefix=HUB_BACKUP_PREFIX,
        source=source,
    )


async def backup_loop(db_path: Path, backup_dir: Path, interval_s: float, keep: int) -> None:
    while True:
        try:
            created = await take_backup(db_path, backup_dir, keep=keep)
            log.info("Снимок БД хаба создан: %s", created)
        except Exception:
            log.exception("Создание снимка БД хаба не удалось")
        await asyncio.sleep(interval_s)
