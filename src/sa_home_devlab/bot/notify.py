from __future__ import annotations

import html
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from sa_home_devlab import protocol

CURSOR_KEY = "devlab_inbox_cursor"
DEDUP_KEY = "devlab:{seq}"

CB_PREFIX = "dl"
CB_RELEASE = "rel"
CB_STOP = "stop"
CB_STOP_CONFIRM = "stopc"
CB_RESUME = "res"
CB_EPIC_RESUME = "epr"
CB_EPIC_STOP = "eps"
CB_EPIC_STOP_CONFIRM = "epsc"


def question_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="▶️ Продолжить", callback_data=f"{CB_PREFIX}:{CB_RELEASE}:{job_id}"),
            InlineKeyboardButton(text="⏹ Остановить", callback_data=f"{CB_PREFIX}:{CB_STOP}:{job_id}"),
        ]
    ])


def epic_keyboard(epic_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="▶️ Продолжить", callback_data=f"{CB_PREFIX}:{CB_EPIC_RESUME}:{epic_id}"),
            InlineKeyboardButton(text="⏹ Остановить", callback_data=f"{CB_PREFIX}:{CB_EPIC_STOP}:{epic_id}"),
        ]
    ])


def failed_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="▶️ Возобновить", callback_data=f"{CB_PREFIX}:{CB_RESUME}:{job_id}"),
        ]
    ])


def stop_confirm_keyboard(job_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⚠️ Подтвердить остановку", callback_data=f"{CB_PREFIX}:{CB_STOP_CONFIRM}:{job_id}"),
        ]
    ])


def epic_stop_confirm_keyboard(epic_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text="⚠️ Подтвердить остановку", callback_data=f"{CB_PREFIX}:{CB_EPIC_STOP_CONFIRM}:{epic_id}"),
        ]
    ])


def notice_keyboard(kind: str, job_id: str, epic_id: str = "") -> InlineKeyboardMarkup | None:
    if kind == protocol.MSG_QUESTION:
        return question_keyboard(job_id)
    if kind == protocol.MSG_FAILED:
        return failed_keyboard(job_id)
    if kind == protocol.MSG_EPIC_WAITING:
        return epic_keyboard(epic_id) if epic_id else None
    return None

NOTIFIED_KINDS = (
    protocol.MSG_QUESTION,
    protocol.MSG_DONE,
    protocol.MSG_FAILED,
)

LEADS = {
    protocol.MSG_QUESTION: "❓ Вопрос по заданию",
    protocol.MSG_DONE: "✅ Задание выполнено",
    protocol.MSG_FAILED: "❌ Задание упало",
}

BODY_FIELDS = {
    protocol.MSG_QUESTION: protocol.PAYLOAD_TEXT,
    protocol.MSG_DONE: protocol.PAYLOAD_SUMMARY,
    protocol.MSG_FAILED: protocol.PAYLOAD_TEXT,
}


def wants_notice(message: dict[str, Any]) -> bool:
    job = message.get(protocol.FIELD_JOB) or {}
    if job.get(protocol.FIELD_KIND) != protocol.JOB_KIND_AGENT:
        return False
    kind = message.get(protocol.FIELD_KIND)
    if kind not in NOTIFIED_KINDS:
        return False
    status = job.get(protocol.FIELD_STATUS)
    if kind == protocol.MSG_QUESTION:
        return status == protocol.STATUS_WAITING_OWNER
    return True


def facts_block(message: dict[str, Any], max_chars: int) -> str:
    job = message.get(protocol.FIELD_JOB) or {}
    kind = message[protocol.FIELD_KIND]
    job_id = job.get(protocol.FIELD_ID, "")
    lines = [
        f"Проект: {html.escape(str(job.get('project', '')))}, задание {html.escape(str(job_id))}",
    ]
    title = job.get(protocol.FIELD_TITLE)
    if title:
        lines.append(f"Заголовок: {html.escape(str(title))}")
    lines.append(f"Модель: {html.escape(str(job.get(protocol.FIELD_MODEL, '')))}")
    tokens = job.get(protocol.PAYLOAD_TOKENS, 0)
    cost = float(job.get(protocol.PAYLOAD_COST_USD) or 0)
    lines.append(f"Токены: {tokens}, ${cost:.4f}")
    lines.append(f"Ветка: {html.escape(protocol.AGENT_BRANCH_PREFIX + str(job_id))}")
    payload = message.get(protocol.FIELD_PAYLOAD) or {}
    body = str(payload.get(BODY_FIELDS.get(kind, "")) or "").strip()
    if body:
        lines.append("")
        clipped = body[:max_chars]
        lines.append(html.escape(clipped))
    return "\n".join(lines)


def compose_text(message: dict[str, Any], max_chars: int) -> str:
    return f"{LEADS[message['kind']]}\n\n{facts_block(message, max_chars)}"


def render_db_corrupt(data: dict[str, Any]) -> str:
    db = html.escape(str(data.get("db", "")))
    error = html.escape(str(data.get("error", "")))
    backup_dir = html.escape(str(data.get("backup_dir", "")))
    recovery = html.escape(str(data.get("recovery", "")))
    return (
        "🚨 БД devlab_hub не прошла проверку целостности — служба остановлена.\n\n"
        f"Файл: {db}\n"
        f"Ошибка: {error}\n"
        f"Снимки: {backup_dir}\n"
        f"Восстановление:\n<code>{recovery}</code>"
    )


def render_unreachable(data: dict[str, Any]) -> str:
    node = html.escape(str(data.get("node", "")))
    return f"Исполнитель devlab «{node}» не просыпается, задания ждут"


def render_git_corrupt(data: dict[str, Any]) -> str:
    git_root = html.escape(str(data.get("git_root", "")))
    repos = data.get("repos") or {}
    lines = [
        "🚨 git fsck выявил повреждения bare-репозиториев devlab_hub.",
        f"Каталог: {git_root}",
    ]
    for name in sorted(repos):
        detail = html.escape(str(repos[name]))
        lines.append(f"- {html.escape(str(name))}: {detail}")
    return "\n".join(lines)
