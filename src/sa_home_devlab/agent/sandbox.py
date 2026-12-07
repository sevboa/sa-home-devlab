from __future__ import annotations

import fnmatch
import re
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

IGNORED_DIRS = frozenset({".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"})


class SandboxPathError(Exception):
    pass


def safe_relative(path: str) -> str:
    pure = PurePosixPath(path.strip())
    if not path.strip() or pure.is_absolute() or ".." in pure.parts:
        raise SandboxPathError(f"путь {path!r} недопустим: нужен относительный путь внутри проекта")
    return str(pure)


def clip_tail(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"[показан конец: {limit} симв. из {len(text)}]\n{text[-limit:]}"


def clip_head(text: str, limit: int, hint: str = "") -> str:
    if len(text) <= limit:
        return text
    return f"{text[:limit]}\n[обрезано: показано начало {limit} симв. из {len(text)}{hint}]"


@dataclass(frozen=True)
class ExecResult:
    exit_code: int
    output: str
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    def summary(self, limit: int, timeout_s: float = 0.0) -> str:
        text = clip_tail(self.output, limit)
        head = (
            f"[таймаут {timeout_s:g} с]"
            if self.timed_out
            else f"[код {self.exit_code}]"
        )
        return f"{head}\n{text}".rstrip()


class Sandbox:
    def __init__(
        self,
        root: Path,
        forbidden_paths: tuple[str, ...] = (),
        secret_paths: tuple[str, ...] = (),
    ) -> None:
        self._root = root
        self._forbidden = forbidden_paths
        self._secret = secret_paths

    def _resolve(self, path: str) -> Path:
        return self._root / safe_relative(path)

    def _check_path(self, path: str) -> str:
        relative = safe_relative(path)
        if any(
            fnmatch.fnmatch(relative, pattern)
            or (pattern.endswith("/") and relative.startswith(pattern))
            for pattern in self._forbidden
        ):
            raise SandboxPathError(f"путь {relative} закрыт для правок правилами проекта")
        if any(
            fnmatch.fnmatch(relative, pattern)
            or (pattern.endswith("/") and relative.startswith(pattern))
            for pattern in self._secret
        ):
            raise SandboxPathError(f"путь {relative} закрыт для правок правилами проекта")
        return relative

    def _check_read(self, path: str) -> str:
        relative = safe_relative(path)
        if any(
            fnmatch.fnmatch(relative, pattern)
            or (pattern.endswith("/") and relative.startswith(pattern))
            for pattern in self._secret
        ):
            raise SandboxPathError(f"путь {relative} закрыт для чтения")
        return relative

    def read_file(self, path: str) -> bytes:
        target = self._resolve(self._check_read(path))
        return target.read_bytes()

    def write_file(self, path: str, data: bytes) -> None:
        target = self._resolve(self._check_path(path))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def list_files(self) -> list[str]:
        found = []
        for path in self._root.rglob("*"):
            relative = path.relative_to(self._root)
            if path.is_file() and not IGNORED_DIRS.intersection(relative.parts):
                found.append(relative.as_posix())
        return sorted(found)

    async def changed_digests(self) -> dict[str, str]:
        import hashlib
        current = {}
        for rel in self.list_files():
            target = self._root / rel
            current[rel] = hashlib.sha256(target.read_bytes()).hexdigest()
        return current

    def edit_file(self, path: str, old: str, new: str) -> None:
        target = self._resolve(self._check_path(path))
        text = target.read_text()
        count = text.count(old)
        if count != 1:
            raise SandboxPathError(
                f"фрагмент old найден {count} раз в {path}: нужно ровно один"
            )
        target.write_text(text.replace(old, new, 1))

    def exec(self, argv: Sequence[str], timeout_s: float) -> ExecResult:
        try:
            result = subprocess.run(
                list(argv),
                check=False,
                capture_output=True,
                timeout=timeout_s,
                cwd=str(self._root),
            )
            return ExecResult(result.returncode, result.stdout.decode(errors="replace"))
        except subprocess.TimeoutExpired:
            return ExecResult(-1, "", timed_out=True)
        except OSError as exc:
            return ExecResult(127, f"{type(exc).__name__}: {exc}")


FAILED_LINE = re.compile(r"^(?:FAILED|ERROR) \S")
