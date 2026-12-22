from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from sa_home_devlab.sqlite_backup import (
    DEFAULT_BACKUP_KEEP,
    HUB_BACKUP_PREFIX,
    create_sqlite_backup,
)

log = logging.getLogger(__name__)


async def take_backup(db_path: Path, backup_dir: Path, *, keep: int = DEFAULT_BACKUP_KEEP) -> Path:
    return await asyncio.to_thread(
        create_sqlite_backup,
        db_path,
        backup_dir,
        prefix=HUB_BACKUP_PREFIX,
        keep=keep,
    )


async def backup_loop(db_path: Path, backup_dir: Path, interval_s: float, keep: int) -> None:
    while True:
        try:
            created = await take_backup(db_path, backup_dir, keep=keep)
            log.info("Снимок БД хаба создан: %s", created)
        except Exception:
            log.exception("Создание снимка БД хаба не удалось")
        await asyncio.sleep(interval_s)
