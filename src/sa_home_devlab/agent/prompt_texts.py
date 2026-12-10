from __future__ import annotations

from collections.abc import Callable

PROMPTS_KEY = "devlab/prompts"

PromptReader = Callable[[str], str]


class PromptTextsMissing(RuntimeError):
    pass


class _Texts:
    reader: PromptReader | None = None


def use_prompt_texts(reader: PromptReader | None) -> None:
    _Texts.reader = reader


def prompt_text(name: str) -> str:
    if _Texts.reader is None:
        raise PromptTextsMissing(f"тексты промптов не подключены, нужен {PROMPTS_KEY}/{name}.md")
    return _Texts.reader(f"{PROMPTS_KEY}/{name}.md")
