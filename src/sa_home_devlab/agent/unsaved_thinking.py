from __future__ import annotations

from sa_home_devlab.agent.model import ModelReply
from sa_home_devlab.agent.prompt_en import EN

LONG_THINKING_CHARS = 10_000
UNSAVED_THINKING = (
    "[на этом шаге много обдумано и ничего не записано. Это рассуждение видно только на следующем "
    "шаге, потом оно пропадёт. Запиши решённое сейчас: код — в файлы, выводы — note(); неточное "
    "поправишь потом. Чтение, без которого можно начать, отложи]"
)
UNSAVED_THINKING_EN = (
    "[this step thought at length and saved nothing. That reasoning is visible in the next step "
    "only, then it is gone. Save what is decided now: code into files, conclusions with note(); "
    "correct details later. Put off any reading you can start without]"
)


def thinking_chars(reply: ModelReply) -> int:
    return sum(len(value) for value in reply.reasoning.values() if isinstance(value, str))


def unsaved_thinking_note(reply: ModelReply, saved: bool, lang: str) -> str:
    if saved or thinking_chars(reply) < LONG_THINKING_CHARS:
        return ""
    return UNSAVED_THINKING_EN if lang == EN else UNSAVED_THINKING
