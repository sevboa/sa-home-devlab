from __future__ import annotations

import html
from typing import Any

from sa_home_devlab import protocol

CURSOR_KEY = "devlab_inbox_cursor"
DEDUP_KEY = "devlab:{seq}"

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
