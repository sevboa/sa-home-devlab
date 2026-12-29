from __future__ import annotations

import re
from pathlib import Path

INCLUDE_LINE = re.compile(r"^<!-- include: (?P<part>\S+) -->[ \t]*$", re.M)


class PromptIncludeLoop(ValueError):
    pass


def read_with_parts(path: Path, opened_from: tuple[Path, ...] = ()) -> str:
    resolved = path.resolve()
    if resolved in opened_from:
        raise PromptIncludeLoop(f"{path} включает сам себя")

    def part_text(include: re.Match[str]) -> str:
        return read_with_parts(resolved.parent / include["part"], (*opened_from, resolved))

    return INCLUDE_LINE.sub(part_text, resolved.read_text()).strip()
