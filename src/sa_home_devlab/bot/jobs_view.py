from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from typing import Any

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, InputRichMessage

from sa_home_devlab import protocol

PAGE_SIZE = 20
SMALL_PAGE_SIZE = 10
TEXT_LIMIT = 4096
TITLE_CHARS = 60
QUESTION_CHARS = 1500

STATUS_ICONS = {
    protocol.STATUS_RUNNING: "🟢",
    protocol.STATUS_WAITING_OWNER: "❓",
    protocol.STATUS_QUEUED: "⏳",
}

SECTION_ORDER = (
    protocol.STATUS_RUNNING,
    protocol.STATUS_WAITING_OWNER,
    protocol.STATUS_QUEUED,
)

SECTION_TITLES = {
    protocol.STATUS_RUNNING: "🟢 Идут",
    protocol.STATUS_WAITING_OWNER: "❓ Ждут ответа",
    protocol.STATUS_QUEUED: "⏳ Очередь",
}


def job_type(job: dict[str, Any]) -> str:
    kind = job.get(protocol.FIELD_KIND)
    if kind == protocol.JOB_KIND_TEST:
        return "тест"
    params = job.get(protocol.FIELD_PARAMS) or {}
    purpose = params.get(protocol.PARAM_PURPOSE)
    return purpose or protocol.PURPOSE_DEV


def _parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _age_seconds(
    created: str | None, started: str | None, now: datetime, status: str
) -> int | None:
    if status in (protocol.STATUS_RUNNING, protocol.STATUS_WAITING_OWNER):
        dt = _parse_dt(started)
    elif status == protocol.STATUS_QUEUED:
        dt = _parse_dt(created)
    else:
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return int((now - dt).total_seconds())


def _role(job: dict[str, Any]) -> str | None:
    params = job.get(protocol.FIELD_PARAMS) or {}
    profile = params.get(protocol.PARAM_PROFILE)
    if profile and profile != protocol.DEFAULT_PROFILE:
        return profile
    return None


def job_line(n: int, job: dict[str, Any], offset: int, now: datetime) -> str:
    job_id = str(job.get(protocol.FIELD_ID, ""))
    status = job.get(protocol.FIELD_STATUS, "")
    jtype = job_type(job)
    project = job.get("project", "")
    model = job.get(protocol.FIELD_MODEL, "")
    title = str(job.get(protocol.FIELD_TITLE, ""))[:TITLE_CHARS]
    icon = STATUS_ICONS.get(status, "")

    parts = [f"{n}. {icon} {job_id} · {jtype} · {project} · {model}"]

    age_sec = _age_seconds(
        job.get("created"), job.get("started"), now, status
    )
    if age_sec is not None:
        parts.append(f"· {age_sec // 60}м")

    role_str = _role(job)
    if role_str:
        parts.append(f"· {role_str}")

    parts.append(escape(title))
    return f"<p>{' '.join(parts)}</p>"


def page_html(
    jobs: list[dict[str, Any]],
    offset: int,
    total: int,
    size: int,
    now: datetime,
    counts: dict[str, int] | None = None,
    epics: list[dict[str, Any]] | None = None,
) -> str:
    if not jobs:
        return "<p>Активных заданий нет.</p>"

    pages_total = (total + size - 1) // size
    current_page = offset // size + 1

    header_parts = [f"<b>Задания devlab</b>: {total} активных"]
    header_parts.append(f" · стр. {current_page} из {pages_total}")
    lines = ["<p>" + "".join(header_parts) + "</p>"]

    page_jobs = jobs[:size]
    by_status: dict[str, list[dict[str, Any]]] = {s: [] for s in SECTION_ORDER}
    for job in page_jobs:
        status = job.get(protocol.FIELD_STATUS, "")
        if status in by_status:
            by_status[status].append(job)
        else:
            by_status.setdefault(status, []).append(job)

    n = offset + 1
    for status in SECTION_ORDER:
        section_jobs = by_status.get(status, [])
        if not section_jobs:
            continue
        lines.append(f"<p><b>{SECTION_TITLES[status]}</b></p>")
        for job in section_jobs:
            lines.append(job_line(n, job, offset, now))
            n += 1
    return "\n".join(lines)


def render_page(
    jobs: list[dict[str, Any]],
    offset: int,
    total: int,
    now: datetime | None = None,
    counts: dict[str, int] | None = None,
    epics: list[dict[str, Any]] | None = None,
) -> tuple[InputRichMessage, InlineKeyboardMarkup, int]:
    if now is None:
        now = datetime.now(UTC)
    size = PAGE_SIZE
    html = page_html(jobs[:size], offset, total, size, now, counts, epics)
    if len(html) > TEXT_LIMIT:
        size = SMALL_PAGE_SIZE
        html = page_html(jobs[:size], offset, total, size, now, counts, epics)
    keyboard_rows: list[list[InlineKeyboardButton]] = []
    keyboard_rows.append([InlineKeyboardButton(text="Обновить", callback_data="dj:p:0")])
    return InputRichMessage(html=html), InlineKeyboardMarkup(inline_keyboard=keyboard_rows), size


def render_card(
    job: dict[str, Any],
    offset: int,
    now: datetime | None = None,
    confirm_stop: bool = False,
) -> tuple[InputRichMessage, InlineKeyboardMarkup]:
    if now is None:
        now = datetime.now(UTC)

    job_id = str(job.get(protocol.FIELD_ID, ""))
    status = job.get(protocol.FIELD_STATUS, "")
    jtype = job_type(job)
    project = job.get("project") or ""
    title = job.get(protocol.FIELD_TITLE) or ""
    model = job.get(protocol.FIELD_MODEL) or ""
    role_str = _role(job)

    status_display = escape(status)

    lines = [
        f"<p>Задание <code>{escape(job_id)}</code> · {jtype} · {status_display}</p>",
        f"<p>Проект: {escape(project)}</p>",
        f"<p>Заголовок: {escape(title)}</p>",
        f"<p>Модель: {escape(model)}</p>",
    ]
    if role_str:
        lines.append(f"<p>Роль: {escape(role_str)}</p>")

    html = "\n".join(lines)

    keyboard_rows: list[list[InlineKeyboardButton]] = []
    keyboard_rows.append([InlineKeyboardButton(text="⬅️ К списку", callback_data="dj:p:0")])

    return InputRichMessage(html=html), InlineKeyboardMarkup(inline_keyboard=keyboard_rows)
