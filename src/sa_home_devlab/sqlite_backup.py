from __future__ import annotations

import os
import shutil
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

HUB_DB_NAME = "hub.sqlite"
HUB_BACKUP_PREFIX = "hub-"
BACKUP_SUFFIX = ".sqlite"
CORRUPT_MARKER_NAME = "hub.corrupt.notified"
WAL_SUFFIXES = ("-wal", "-shm")


def backup_dir_for(data_dir: Path, configured: Path | None = None) -> Path:
    if configured is not None:
        return configured
    return data_dir / "backups"


def corrupt_marker_path(data_dir: Path) -> Path:
    return data_dir / CORRUPT_MARKER_NAME


def clear_corrupt_marker(data_dir: Path) -> bool:
    marker = corrupt_marker_path(data_dir)
    if not marker.exists():
        return False
    marker.unlink(missing_ok=True)
    return True


def _utc_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")


def _fsync_file(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def write_corrupt_marker(data_dir: Path, detail: str) -> Path:
    data_dir.mkdir(parents=True, exist_ok=True)
    marker = corrupt_marker_path(data_dir)
    tmp_path = marker.with_name(f"{marker.name}.tmp")
    payload = f"{datetime.now(UTC).isoformat()}\n{detail}\n".encode()
    try:
        with tmp_path.open("wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, marker)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    return marker


def verify_sqlite_file(path: Path) -> bool:
    if not path.is_file():
        return False
    uri = f"file:{quote(str(path.resolve()))}?mode=ro&immutable=1"
    conn: sqlite3.Connection | None = None
    try:
        conn = sqlite3.connect(uri, uri=True)
        rows = conn.execute("PRAGMA quick_check").fetchall()
    except (sqlite3.Error, OSError):
        return False
    finally:
        if conn is not None:
            conn.close()
    return [tuple(str(col) for col in row) for row in rows] == [("ok",)]


def create_sqlite_backup(
    source: Path,
    backup_dir: Path,
    *,
    prefix: str = HUB_BACKUP_PREFIX,
    keep: int = 7,
) -> Path:
    if not source.is_file():
        raise FileNotFoundError(source)
    if keep < 1:
        raise ValueError("keep должен быть >= 1")
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = _utc_stamp()
    final_path = backup_dir / f"{prefix}{stamp}{BACKUP_SUFFIX}"
    tmp_path = final_path.with_name(f"{final_path.name}.tmp")
    src: sqlite3.Connection | None = None
    dst: sqlite3.Connection | None = None
    try:
        src = sqlite3.connect(str(source))
        dst = sqlite3.connect(str(tmp_path))
        src.backup(dst)
        dst.execute("PRAGMA journal_mode=DELETE")
        dst.commit()
    except BaseException:
        if dst is not None:
            dst.close()
            dst = None
        if src is not None:
            src.close()
            src = None
        tmp_path.unlink(missing_ok=True)
        raise
    finally:
        if dst is not None:
            dst.close()
        if src is not None:
            src.close()
    try:
        _fsync_file(tmp_path)
        os.replace(tmp_path, final_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    if not verify_sqlite_file(final_path):
        final_path.unlink(missing_ok=True)
        raise RuntimeError(f"снимок БД не прошёл проверку: {final_path}")
    existing = sorted(backup_dir.glob(f"{prefix}*{BACKUP_SUFFIX}"))
    for obsolete in existing[:-keep]:
        obsolete.unlink(missing_ok=True)
    return final_path


def latest_valid_backup(backup_dir: Path, *, prefix: str = HUB_BACKUP_PREFIX) -> Path | None:
    if not backup_dir.is_dir():
        return None
    for candidate in sorted(backup_dir.glob(f"{prefix}*{BACKUP_SUFFIX}"), reverse=True):
        if verify_sqlite_file(candidate):
            return candidate
    return None


def restore_sqlite_backup(
    db_path: Path,
    backup_dir: Path,
    *,
    prefix: str = HUB_BACKUP_PREFIX,
    source: Path | None = None,
) -> tuple[Path, Path | None]:
    chosen = source if source is not None else latest_valid_backup(backup_dir, prefix=prefix)
    if chosen is None or not chosen.is_file() or not verify_sqlite_file(chosen):
        raise RuntimeError("не найден валидный снимок БД для восстановления")
    stamp = _utc_stamp()
    quarantined: Path | None = None
    db_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = db_path.with_name(f"{db_path.name}.restore.{stamp}.tmp")
    try:
        shutil.copyfile(chosen, tmp_path)
        _fsync_file(tmp_path)
        if not verify_sqlite_file(tmp_path):
            raise RuntimeError(f"восстановленная БД не прошла проверку: {chosen}")
        if db_path.exists():
            quarantined = db_path.with_name(f"{db_path.name}.corrupt.{stamp}")
            os.replace(db_path, quarantined)
        for suffix in WAL_SUFFIXES:
            sidecar = db_path.with_name(f"{db_path.name}{suffix}")
            if sidecar.exists():
                sidecar.unlink(missing_ok=True)
        os.replace(tmp_path, db_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    clear_corrupt_marker(db_path.parent)
    return chosen, quarantined
