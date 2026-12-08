from __future__ import annotations

import re

BACKTICKED = re.compile(r"`([^`\s]+)`")
LINE_SUFFIX = re.compile(r":\d+(?:-\d+)?$")
ALLOWED_PATHS_MARK = "**Менять можно только**"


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
