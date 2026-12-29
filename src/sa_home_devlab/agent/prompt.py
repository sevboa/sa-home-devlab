from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.agent.context import FOLDED_OUTPUT_PREFIX
from sa_home_devlab.agent.prompt_en import EN, RULES_TITLE_EN, SETTING_TITLE_EN
from sa_home_devlab.agent.prompt_texts import prompt_text
from sa_home_devlab.agent.readstate import STYLE_CB_V5
from sa_home_devlab.agent.remote import REMOTE_R1, REMOTE_R2, REMOTE_R3

RU = "ru"
STYLE_CB_V1 = "cb_v1"
STYLE_CB_V2 = "cb_v2"
STYLE_CB_V3 = "cb_v3"
DEFAULT_STYLE = STYLE_CB_V3
ENGLISH_ONLY_STYLES = (STYLE_CB_V5, REMOTE_R3)
SETTING_TITLE = "## Обстановка"
RULES_TITLE = "Правила проекта (обязательны):"
CONTINUATION_TITLE = (
    "Работа уже начата и продолжается после перезапуска. Файлы, изменённые относительно базы "
    "(правки сохранены в рабочей копии, начинать заново не нужно):"
)
STEPS_TITLE = "Журнал шагов (уже сделано и принято):"
REMARKS_TITLE = "Замечания владельца к этой работе:"
REVIEW_DIFF_TITLE = "Дифф для ревью (файл в рабочей копии):"
CONTINUATION_LIMIT = 100


def _code_mode_text(
    kind: str, lang: str, style: str, *, use_prompt_style: bool = False
) -> str:
    if style == STYLE_CB_V5:
        lang = EN
    if not use_prompt_style and style not in (REMOTE_R2, REMOTE_R3):
        style = REMOTE_R1
    folder = EN if lang == EN or style in ENGLISH_ONLY_STYLES else RU
    return prompt_text(f"code/{folder}/{style}-{kind}")


def intro_for(
    code_mode: bool = False,
    lang: str = RU,
    style: str = DEFAULT_STYLE,
    *,
    prompt_set: str = protocol.DEFAULT_PROMPT_SET,
    use_prompt_style: bool = False,
) -> str:
    if code_mode:
        return _code_mode_text("intro", lang, style, use_prompt_style=use_prompt_style)
    return prompt_text(f"{prompt_set}/intro")


def reminder_for(
    code_mode: bool = False,
    lang: str = RU,
    style: str = DEFAULT_STYLE,
    *,
    prompt_set: str = protocol.DEFAULT_PROMPT_SET,
    use_prompt_style: bool = False,
) -> str:
    if code_mode:
        return _code_mode_text("reminder", lang, style, use_prompt_style=use_prompt_style)
    return prompt_text(f"{prompt_set}/reminder")


def _setting(name: str, commands: Sequence[str], today: date, lang: str = RU) -> str:
    english = lang == EN
    listed = ", ".join(f"`{command}`" for command in commands) or ("none" if english else "нет")
    title = SETTING_TITLE_EN if english else SETTING_TITLE
    return f"{title}\n{prompt_text(name).format(today=today.isoformat(), commands=listed)}"


def plain_setting(prompt_set: str, commands: Sequence[str], today: date) -> str:
    return _setting(f"{prompt_set}/setting", commands, today)


def code_mode_setting(commands: Sequence[str], today: date, lang: str = RU) -> str:
    folder = EN if lang == EN else RU
    return _setting(f"code/{folder}/setting", commands, today, folder)


def prompt_language(code_mode: bool, lang: str, style: str) -> str:
    return EN if code_mode and (lang == EN or style == STYLE_CB_V5) else RU


def build_system(
    rules: Sequence[tuple[str, str]],
    commands: Sequence[str] = (),
    today: date | None = None,
    code_mode: bool = False,
    lang: str = RU,
    style: str = DEFAULT_STYLE,
    intro: str | None = None,
    *,
    prompt_set: str = protocol.DEFAULT_PROMPT_SET,
    include_setting: bool = False,
    use_prompt_style: bool = False,
    call_format: str = "",
) -> str:
    if style == STYLE_CB_V5:
        lang = EN
    english = prompt_language(code_mode, lang, style) == EN
    if code_mode and intro is not None:
        parts = [intro]
    else:
        parts = [
            intro_for(
                code_mode,
                lang,
                style,
                prompt_set=prompt_set,
                use_prompt_style=use_prompt_style,
            )
        ]
    if code_mode:
        if call_format.strip():
            parts.append(call_format.strip())
        parts.append(code_mode_setting(commands, today or date.today(), lang))
    elif include_setting:
        parts.append(plain_setting(prompt_set, commands, today or date.today()))
    if rules:
        parts.append(RULES_TITLE_EN if english else RULES_TITLE)
        parts.extend(f"=== {name} ===\n{text.strip()}" for name, text in rules)
    return "\n\n".join(parts)


def build_task(
    task: str,
    changed: Sequence[str],
    steps: Sequence[str] = (),
    remarks: str = "",
    review_diff: str = "",
    task_code: str = "",
) -> str:
    parts = [task]
    if steps:
        parts += [STEPS_TITLE, "\n".join(f"{n}. {title}" for n, title in enumerate(steps, 1))]
    if remarks.strip():
        parts += [REMARKS_TITLE, remarks.strip()]
    if review_diff.strip():
        parts += [REVIEW_DIFF_TITLE, review_diff.strip()]
    if changed:
        shown = [f"- {path}" for path in changed[:CONTINUATION_LIMIT]]
        if len(changed) > CONTINUATION_LIMIT:
            shown.append(f"- ... и ещё {len(changed) - CONTINUATION_LIMIT}")
        parts += [CONTINUATION_TITLE, "\n".join(shown)]
    if task_code:
        parts.append(task_code)
    return "\n\n".join(parts)


def _closes_step(messages: Sequence[dict[str, Any]], index: int) -> bool:
    content = messages[index].get("content")
    if not isinstance(content, str) or content.startswith(FOLDED_OUTPUT_PREFIX):
        return False
    return index == len(messages) - 1 or messages[index + 1].get("role") == "assistant"


def with_flow_reminder(
    messages: Sequence[dict[str, Any]], reminder: str
) -> list[dict[str, Any]]:
    return [
        {**message, "content": f"{message['content']}\n\n{reminder}"}
        if _closes_step(messages, index)
        else message
        for index, message in enumerate(messages)
    ]
