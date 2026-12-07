from __future__ import annotations

import re
from collections.abc import Collection, Iterable

STYLE_CB_V4 = "cb_v4"
TOC_TITLE = "## Оглавление файлов задачи"
PLAN_TITLE = "## План"
READS_TITLE = "## Прочитано"
NOTES_TITLE = "## Заметки"
TOC_LIMIT_CHARS = 5000
TOC_MAX_PATHS = 12
TOC_SECTION_CHARS = 1400
TOC_LINE_CHARS = 110
TOC_DIR_DEPTH = 2
TOC_DIR_ENTRIES = 30
JSON_KEYS_MAX = 30
JSON_SUBKEYS_MAX = 8
JSON_KEY_CHARS = 40
READS_LIMIT_CHARS = 1500
READS_CALLS_SHOWN = 3
PLAN_LIMIT_CHARS = 1500
PLAN_TITLE_CHARS = 100
IDLE_CALLS_LIMIT = 12
PATH_SUFFIXES = frozenset(
    {".py", ".json", ".md", ".toml", ".yaml", ".yml", ".txt", ".cfg", ".ini", ".sh", ".sql"}
    | {".html", ".css", ".js", ".ts", ".csv"}
)
BACKTICKED = re.compile(r"`([^`\s]+)`")
PATH_SHAPE = re.compile(r"^[\w./\-]+$")
LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")
ALLOWED_PATHS_MARK = "**Менять можно только**"
STEPS_HEADING = re.compile(r"^#{1,6}\s*(?:шаги|steps)\b", re.IGNORECASE)
ANY_HEADING = re.compile(r"^#{1,6}\s")
STEP_LINE = re.compile(r"^\s*(\d+)[.)]\s+(\S.*)$")
READ_AGAIN = (
    "[повтор чтения] {path} {start}–{end} уже прочитан на вызове {calls}, файл с тех пор не менялся"
)
STOP_READING = (
    "[{count} вызовов подряд без записи в файлы; оглавление и заметки выше. "
    "Счётчик сбрасывается при записи файла]"
)
MISSING = "не найден"
UNREADABLE = "недоступен"
BINARY = "не текстовый"


def task_steps(task: str) -> list[tuple[int, str]]:
    found: list[tuple[int, str]] = []
    inside = False
    for line in task.splitlines():
        if ANY_HEADING.match(line):
            inside = STEPS_HEADING.match(line) is not None
            continue
        match = STEP_LINE.match(line) if inside else None
        if match and all(int(match.group(1)) != number for number, _ in found):
            found.append((int(match.group(1)), match.group(2).strip()))
    return found


def render_plan(steps: Iterable[tuple[int, str]], closed: Collection[int]) -> str:
    lines = [
        f"[{'x' if number in closed else ' '}] {number}. {title[:PLAN_TITLE_CHARS]}"
        for number, title in steps
    ]
    return _fit(lines, PLAN_LIMIT_CHARS)


def task_paths(task: str) -> tuple[str, ...]:
    paths: dict[str, None] = {}
    for line in task.splitlines():
        mark_pos = _find_mark_outside_backticks(line)
        if mark_pos < 0:
            continue
        for token in BACKTICKED.finditer(line[mark_pos + len(ALLOWED_PATHS_MARK) :]):
            paths.setdefault(LINE_SUFFIX.sub("", token.group(1)), None)
    return tuple(paths)


def _find_mark_outside_backticks(line: str) -> int:
    pos = 0
    while True:
        pos = line.find(ALLOWED_PATHS_MARK, pos)
        if pos < 0:
            return -1
        before = line[:pos]
        if before.count("`") % 2 == 0:
            return pos
        pos += 1


def mentioned_paths(task: str) -> list[str]:
    paths: dict[str, None] = {}
    for token in BACKTICKED.findall(task):
        path = LINE_SUFFIX.sub("", token)
        if not PATH_SHAPE.match(path) or path.startswith("/") or ".." in path.split("/"):
            continue
        suffix = path[path.rfind(".") :] if "." in path.rsplit("/", 1)[-1] else ""
        if path.endswith("/") or suffix in PATH_SUFFIXES or "/" in path:
            paths.setdefault(path, None)
    return list(paths)


def _fit(lines: list[str], limit: int) -> str:
    kept: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        if used + len(line) + 1 > limit:
            kept.append(f"… ещё {len(lines) - index} строк")
            break
        kept.append(line)
        used += len(line) + 1
    return "\n".join(kept)
