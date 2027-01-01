from __future__ import annotations

from collections.abc import Sequence

from sa_home_devlab.agent.external_contract import DELETE_MARKER, QUESTION_MARKER
from sa_home_devlab.agent.prompt import RULES_TITLE


def _external_block(allow_ask_owner: bool) -> str:
    lines = [
        "Environment and response rules:",
        f"- To delete a file, include a line `{DELETE_MARKER} <relative/path>` in your final "
        "response; do not delete or empty the file yourself.",
        "- There is no git and no network access; do not use web search or subagents.",
        "- Shell commands are disabled: do not try to run tests or linters; devlab runs them "
        "after your final response and returns the errors to you.",
        "- Your final response is the task summary in Russian and becomes the commit message. "
        "First line: one sentence of at most 72 characters; no Markdown links in the text.",
    ]
    if allow_ask_owner:
        lines.insert(
            1,
            f"- To ask the owner a question, output a line `{QUESTION_MARKER} <question in "
            "Russian>` and stop.",
        )
        ask_note = f"`{QUESTION_MARKER}` instead of `ask_owner()`"
    else:
        ask_note = "owner questions are disabled in this job"
    lines.append(
        "- Role instructions below may mention helper functions (`edit`, `finish`, `notes_set`, "
        "`ask_owner`) that do not exist here: use your built-in file tools instead of `edit`, "
        f"your final response instead of `finish`, omit `notes_set`, and use {ask_note}."
    )
    return "\n".join(lines)


def build_external_prompt(
    rules: Sequence[tuple[str, str]],
    role: str | None,
    task: str,
    *,
    allow_ask_owner: bool = True,
    resources: str = "",
) -> str:
    parts = [_external_block(allow_ask_owner)]
    if rules:
        parts.append(RULES_TITLE)
        parts.extend(f"=== {name} ===\n{text.strip()}" for name, text in rules)
    if role and role.strip():
        parts.append(role.strip())
    if resources.strip():
        parts.append(resources.strip())
    parts.append(task)
    return "\n\n".join(parts)
