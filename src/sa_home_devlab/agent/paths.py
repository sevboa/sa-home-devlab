from __future__ import annotations

import fnmatch
from collections.abc import Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sa_home_devlab.agent.spec import AgentSpec

LOCKED_PATH_TEXT = (
    "путь {path} — тест-файл тестера, запись закрыта; её открывает отвечающий, когда "
    "возвращает задание с этим путём в unlock"
)


def tracked_but_closed(tracked: Sequence[str], secret_paths: Sequence[str]) -> list[str]:
    return [path for path in tracked if matches(path, secret_paths)]


def matches(relative: str, patterns: Sequence[str]) -> bool:
    return any(
        fnmatch.fnmatch(relative, pattern)
        or (pattern.endswith("/") and relative.startswith(pattern))
        for pattern in patterns
    )


def write_denial(relative: str, spec: AgentSpec) -> str | None:
    if matches(relative, spec.locked_paths):
        return LOCKED_PATH_TEXT.format(path=relative)
    if matches(relative, spec.forbidden_paths + spec.secret_paths):
        return f"путь {relative} закрыт для правок правилами проекта"
    if spec.write_prefixes and not any(
        relative.startswith(prefix) for prefix in spec.write_prefixes
    ):
        return f"путь {relative} вне путей роли: {', '.join(spec.write_prefixes)}"
    return None
