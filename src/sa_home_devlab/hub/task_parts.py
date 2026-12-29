from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.tool_texts import Phrase, load_catalog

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
LEGACY_TASK_HINT = Phrase("legacy_task_hint")

LONG_TASK_COUNTED = Phrase("long_task_counted")


def requirements_text() -> str:
    blocks = [f"### title\n{TITLE_DESCRIPTION}"]
    blocks += [
        f"### {name} (раздел «## {HEADINGS[name]}»)\n{DESCRIPTIONS[name]}" for name in protocol.TASK_PARTS
    ]
    blocks.append(FORBIDDEN_NOTE)
    return "\n\n".join(blocks)


def part_reasons(item: Mapping[str, Any]) -> list[Phrase]:
    reasons = []
    if protocol.FIELD_TASK in item:
        reasons.append(LEGACY_TASK_HINT)
    for name in protocol.TASK_PARTS:
        value = item.get(name, "")
        if not isinstance(value, str):
            reasons.append(Phrase("part_not_string", name=name))
        elif name in protocol.TASK_REQUIRED_PARTS and not value.strip():
            reasons.append(Phrase("part_required", name=name))
    return reasons


def goal_of(task: str) -> str:
    head = f"## {HEADINGS[protocol.TASK_GOAL]}\n"
    if not task.startswith(head):
        return task
    return task[len(head) :].split("\n\n## ", 1)[0].strip()


def sources_of(task: str) -> str:
    _, _, sources = task.partition(f"\n## {HEADINGS[protocol.TASK_SOURCES]}\n")
    return sources.split("\n## ", 1)[0]


def title_reasons(title: Any) -> list[Phrase]:
    if not isinstance(title, str):
        return [Phrase("title_not_string")]
    if "\n" in title.strip():
        return [Phrase("title_single_line")]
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


CHECK_MARK = re.compile(r"(?<!\w)(?:Проверка|Check): ")
CHECK_PROFILES = (
    protocol.DEFAULT_PROFILE,
    "executor-code",
    "executor-code-free",
)
CHECK_EXIT_HINT = Phrase("check_exit_hint")


def _leading_test_files(listed: str) -> list[str]:
    files: list[str] = []
    for word in listed.replace(",", " ").split():
        file = word.rstrip(".")
        if file.endswith(".py"):
            files.append(file)
        elif files:
            break
        if files and word.endswith("."):
            break
    return files


def check_files_of(bounds: str) -> list[str]:
    for line in bounds.splitlines():
        mark = CHECK_MARK.search(line)
        if mark is None or not line[mark.end() :].strip():
            continue
        return _leading_test_files(line[mark.end() :])
    return []
