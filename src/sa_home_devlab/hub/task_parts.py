from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.tool_texts import load_catalog

TITLE_PREFIX = "# "
HEADINGS = {
    protocol.TASK_GOAL: "Цель",
    protocol.TASK_EXAMPLE: "Образец",
    protocol.TASK_SOURCES: "Источники",
    protocol.TASK_BOUNDS: "Границы",
}
TASK_TEXTS = load_catalog("ru")["task_parts"]
TITLE_DESCRIPTION = TASK_TEXTS["title"]
DESCRIPTIONS = {name: TASK_TEXTS[name] for name in protocol.TASK_PARTS}
FORBIDDEN_NOTE = TASK_TEXTS["forbidden"]
LEGACY_TASK_HINT = (
    "поле task больше не принимается: задача ставится полями goal и bounds (обязательны),"
    " example и sources (по желанию); хаб соберёт из них task.md"
)

LONG_TASK_COUNTED = "считается собранный текст goal, example, sources и bounds вместе"


def requirements_text() -> str:
    blocks = [f"### title\n{TITLE_DESCRIPTION}"]
    blocks += [
        f"### {name} (раздел «## {HEADINGS[name]}»)\n{DESCRIPTIONS[name]}" for name in protocol.TASK_PARTS
    ]
    blocks.append(FORBIDDEN_NOTE)
    return "\n\n".join(blocks)


def part_reasons(item: Mapping[str, Any]) -> list[str]:
    reasons = []
    if protocol.FIELD_TASK in item:
        reasons.append(LEGACY_TASK_HINT)
    for name in protocol.TASK_PARTS:
        value = item.get(name, "")
        if not isinstance(value, str):
            reasons.append(f"{name} — строка")
        elif name in protocol.TASK_REQUIRED_PARTS and not value.strip():
            reasons.append(f"нужно поле {name}")
    return reasons


def goal_of(task: str) -> str:
    head = f"## {HEADINGS[protocol.TASK_GOAL]}\n"
    if not task.startswith(head):
        return task
    return task[len(head) :].split("\n\n## ", 1)[0].strip()


def title_reasons(title: Any) -> list[str]:
    if not isinstance(title, str):
        return ["title — строка"]
    if "\n" in title.strip():
        return ["title — одна строка"]
    return []


def title_of(task: str) -> str:
    first = task.split("\n", 1)[0]
    if not first.startswith(TITLE_PREFIX):
        return ""
    return first[len(TITLE_PREFIX) :].strip()


def compose_task(item: Mapping[str, Any], title: str = "") -> str:
    sections = [
        f"## {HEADINGS[name]}\n{text}"
        for name in protocol.TASK_PARTS
        if (text := str(item.get(name) or "").strip())
    ]
    if title.strip():
        sections.insert(0, f"{TITLE_PREFIX}{title.strip()}")
    return "\n\n".join(sections) + "\n"


CHECK_PREFIX = "Проверка: "
CHECK_PROFILES = (
    protocol.DEFAULT_PROFILE,
    "executor-code",
    "executor-code-free",
)
CHECK_EXIT_HINT = "тестер в depends_on или эпик через архитектора"


def check_files_of(bounds: str) -> list[str]:
    for line in bounds.splitlines():
        if CHECK_PREFIX not in line:
            continue
        rest = line[line.index(CHECK_PREFIX) + len(CHECK_PREFIX) :].strip()
        if not rest:
            continue
        files = [word.rstrip(".") for word in rest.replace(",", " ").split()]
        return [file for file in files if file.endswith(".py")]
    return []
