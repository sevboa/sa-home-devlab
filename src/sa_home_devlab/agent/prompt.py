from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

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
CONTINUATION_LIMIT = 100


def is_glm(model: str) -> bool:
    return "glm" in model.lower()


def _plain_folder(model: str) -> str:
    return "glm" if is_glm(model) else "plain"


def _code_mode_text(kind: str, model: str, lang: str, style: str) -> str:
    if not is_glm(model) and style not in (REMOTE_R2, REMOTE_R3):
        style = REMOTE_R1
    folder = EN if lang == EN or style in ENGLISH_ONLY_STYLES else RU
    return prompt_text(f"code/{folder}/{style}-{kind}")


def intro_for(
    model: str, code_mode: bool = False, lang: str = RU, style: str = DEFAULT_STYLE
) -> str:
    if code_mode:
        return _code_mode_text("intro", model, lang, style)
    return prompt_text(f"{_plain_folder(model)}/intro")


def reminder_for(
    model: str, code_mode: bool = False, lang: str = RU, style: str = DEFAULT_STYLE
) -> str:
    if code_mode:
        return _code_mode_text("reminder", model, lang, style)
    return prompt_text(f"{_plain_folder(model)}/reminder")


def _setting(name: str, commands: Sequence[str], today: date, lang: str = RU) -> str:
    english = lang == EN
    listed = ", ".join(f"`{command}`" for command in commands) or ("none" if english else "нет")
    title = SETTING_TITLE_EN if english else SETTING_TITLE
    return f"{title}\n{prompt_text(name).format(today=today.isoformat(), commands=listed)}"


def glm_setting(commands: Sequence[str], today: date) -> str:
    return _setting("glm/setting", commands, today)


def code_mode_setting(commands: Sequence[str], today: date, lang: str = RU) -> str:
    folder = EN if lang == EN else RU
    return _setting(f"code/{folder}/setting", commands, today, folder)


def build_system(
    rules: Sequence[tuple[str, str]],
    model: str = "",
    commands: Sequence[str] = (),
    today: date | None = None,
    code_mode: bool = False,
    lang: str = RU,
    style: str = DEFAULT_STYLE,
    intro: str | None = None,
) -> str:
    if style == STYLE_CB_V5:
        lang = EN
    english = code_mode and lang == EN
    if code_mode and intro is not None:
        parts = [intro]
    else:
        parts = [intro_for(model, code_mode, lang, style)]
    if code_mode:
        parts.append(code_mode_setting(commands, today or date.today(), lang))
    elif is_glm(model):
        parts.append(glm_setting(commands, today or date.today()))
    if rules:
        parts.append(RULES_TITLE_EN if english else RULES_TITLE)
        parts.extend(f"=== {name} ===\n{text.strip()}" for name, text in rules)
    return "\n\n".join(parts)


def build_task(
    task: str,
    changed: Sequence[str],
    steps: Sequence[str] = (),
    remarks: str = "",
) -> str:
    parts = [task]
    if steps:
        parts += [STEPS_TITLE, "\n".join(f"{n}. {title}" for n, title in enumerate(steps, 1))]
    if remarks.strip():
        parts += [REMARKS_TITLE, remarks.strip()]
    if changed:
        shown = [f"- {path}" for path in changed[:CONTINUATION_LIMIT]]
        if len(changed) > CONTINUATION_LIMIT:
            shown.append(f"- ... и ещё {len(changed) - CONTINUATION_LIMIT}")
        parts += [CONTINUATION_TITLE, "\n".join(shown)]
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
