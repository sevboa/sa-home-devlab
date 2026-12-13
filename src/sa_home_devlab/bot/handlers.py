from __future__ import annotations

import html
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from aiogram.exceptions import TelegramBadRequest
from aiogram.types import BufferedInputFile
from sa_home_node.proto.wire import ProtoError
from sa_home_telegram.ui import clamp_offset, int_or, redraw_rich

from sa_home_devlab import protocol
from sa_home_devlab.bot.hub_call import call_hub
from sa_home_devlab.bot.jobs_view import (
    CB_JOBS,
    CODE_ACT_RELEASE,
    CODE_ACT_RESUME,
    CODE_ACT_STOP,
    CODE_ACT_STOP_OK,
    CODE_CARD,
    CODE_PAGE,
    CODE_TASK,
    PAGE_SIZE,
    render_card,
    render_page,
)
from sa_home_devlab.bot.notify import (
    CB_EPIC_RESUME,
    CB_EPIC_STOP,
    CB_EPIC_STOP_CONFIRM,
    CB_PREFIX,
    CB_RELEASE,
    CB_RESUME,
    CB_STOP,
    CB_STOP_CONFIRM,
    epic_stop_confirm_keyboard,
    stop_confirm_keyboard,
)

log = logging.getLogger(__name__)

HUB_DOWN_TEXT = "Хаб агентов не отвечает, попробуйте позже."
HUB_REFUSED_TEXT = "Хаб отказал: {reason}"
POSTED_TOAST = "Передал. Статус: {status}"
NO_TASK_TEXT = "Текста задачи нет"
NO_JOBS_TEXT = "Заданий нет."
CAPTION_CHARS = 1000

POST_KINDS = {
    CB_RELEASE: protocol.MSG_RELEASE,
    CB_STOP_CONFIRM: protocol.MSG_STOP,
    CB_RESUME: protocol.MSG_RESUME,
}

EPIC_POST_KINDS = {
    CB_EPIC_RESUME: protocol.MSG_RESUME,
    CB_EPIC_STOP_CONFIRM: protocol.MSG_STOP,
}

JOBS_POST_KINDS = {
    CODE_ACT_STOP_OK: protocol.MSG_STOP,
    CODE_ACT_RELEASE: protocol.MSG_RELEASE,
    CODE_ACT_RESUME: protocol.MSG_RESUME,
}

HUB_UNREACHABLE_ERRORS = (ConnectionError, OSError, TimeoutError, RuntimeError)


@dataclass(frozen=True)
class HubResult:
    reply: dict[str, Any] | None = None
    error: str = ""


async def ask_hub(ctx: Any, action: str, args: dict[str, Any]) -> HubResult:
    try:
        return HubResult(reply=await call_hub(ctx, action, args))
    except ProtoError as exc:
        log.warning("devlab: хаб отказал на %s: %s", action, exc)
        return HubResult(error=HUB_REFUSED_TEXT.format(reason=exc.message))
    except HUB_UNREACHABLE_ERRORS as exc:
        log.warning("devlab: хаб недоступен: %s", exc)
        return HubResult(error=HUB_DOWN_TEXT)


def counts_by_status(jobs: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for job in jobs:
        status = job.get(protocol.FIELD_STATUS, "")
        counts[status] = counts.get(status, 0) + 1
    return counts


def page_from_reply(reply: dict[str, Any], offset: int) -> tuple[Any, Any]:
    jobs = reply.get(protocol.FIELD_JOBS, [])
    rich_message, keyboard, _ = render_page(
        jobs,
        offset,
        reply.get(protocol.FIELD_TOTAL, 0),
        now=datetime.now(UTC),
        counts=counts_by_status(jobs),
        epics=reply.get(protocol.FIELD_EPICS, []),
    )
    return rich_message, keyboard


def page_args(offset: int) -> dict[str, Any]:
    return {protocol.FIELD_OFFSET: offset, protocol.FIELD_LIMIT: PAGE_SIZE}


async def handle_jobs(message: Any, ctx: Any) -> None:
    result = await ask_hub(ctx, protocol.ACTION_OWNER_JOBS, page_args(0))
    if result.reply is None:
        await message.answer(result.error)
        return
    if not result.reply.get(protocol.FIELD_JOBS) and not result.reply.get(protocol.FIELD_EPICS):
        await message.answer(NO_JOBS_TEXT)
        return
    rich_message, keyboard = page_from_reply(result.reply, 0)
    await message.answer_rich(rich_message=rich_message, reply_markup=keyboard)


async def show_page(callback: Any, ctx: Any, offset: int) -> None:
    result = await ask_hub(ctx, protocol.ACTION_OWNER_JOBS, page_args(offset))
    if result.reply is None:
        await callback.answer(result.error, show_alert=True)
        return
    total = result.reply.get(protocol.FIELD_TOTAL, 0)
    if not result.reply.get(protocol.FIELD_JOBS) and total > 0:
        clamped = clamp_offset(offset, PAGE_SIZE, total)
        if clamped != offset:
            await show_page(callback, ctx, clamped)
            return
    rich_message, keyboard = page_from_reply(result.reply, offset)
    await redraw_rich(callback, rich_message, keyboard)
    await callback.answer()


async def show_card(
    callback: Any,
    ctx: Any,
    job_id: str,
    offset: int,
    confirm_stop: bool = False,
    answer: bool = True,
) -> None:
    result = await ask_hub(ctx, protocol.ACTION_OWNER_JOB, {protocol.FIELD_ID: job_id})
    if result.reply is None:
        if answer:
            await callback.answer(result.error, show_alert=True)
        return
    rich_message, keyboard = render_card(
        result.reply, offset, now=datetime.now(UTC), confirm_stop=confirm_stop
    )
    await redraw_rich(callback, rich_message, keyboard)
    if answer:
        await callback.answer()


async def send_task_file(callback: Any, ctx: Any, job_id: str) -> None:
    result = await ask_hub(ctx, protocol.ACTION_OWNER_TASK, {protocol.FIELD_ID: job_id})
    if result.reply is None:
        await callback.answer(result.error, show_alert=True)
        return
    task_text = result.reply.get(protocol.FIELD_TASK, "")
    if not task_text:
        await callback.answer(NO_TASK_TEXT, show_alert=True)
        return
    title = result.reply.get(protocol.FIELD_TITLE, "")
    caption = html.escape(title[:CAPTION_CHARS]) if title else ""
    document = BufferedInputFile(task_text.encode("utf-8"), filename=f"task-{job_id}.md")
    await callback.message.answer_document(document, caption=caption)
    await callback.answer()


async def post_from_card(callback: Any, ctx: Any, job_id: str, offset: int, kind: str) -> None:
    result = await ask_hub(
        ctx, protocol.ACTION_OWNER_POST, {protocol.FIELD_ID: job_id, protocol.FIELD_KIND: kind}
    )
    if result.reply is None:
        await callback.answer(result.error, show_alert=True)
        return
    await callback.answer(POSTED_TOAST.format(status=result.reply.get(protocol.FIELD_STATUS, "")))
    await show_card(callback, ctx, job_id, offset, answer=False)


async def handle_jobs_callback(callback: Any, ctx: Any) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 2 or parts[0] != CB_JOBS or callback.message is None:
        await callback.answer()
        return
    code = parts[1]
    if code == CODE_PAGE:
        await show_page(callback, ctx, int_or(parts[2] if len(parts) > 2 else None, 0))
        return
    if code == CODE_TASK and len(parts) >= 3:
        await send_task_file(callback, ctx, parts[2])
        return
    if len(parts) < 4:
        await callback.answer()
        return
    job_id = parts[2]
    offset = int_or(parts[3], 0)
    if code == CODE_CARD:
        await show_card(callback, ctx, job_id, offset)
    elif code == CODE_ACT_STOP:
        await show_card(callback, ctx, job_id, offset, confirm_stop=True)
    elif code in JOBS_POST_KINDS:
        await post_from_card(callback, ctx, job_id, offset, JOBS_POST_KINDS[code])
    else:
        await callback.answer()


async def replace_markup(callback: Any, keyboard: Any) -> None:
    try:
        await callback.message.edit_reply_markup(reply_markup=keyboard)
    except TelegramBadRequest as exc:
        log.info("devlab: кнопки не поправить: %s", exc)


async def handle_dl_callback(callback: Any, ctx: Any) -> None:
    parts = (callback.data or "").split(":")
    if len(parts) < 3 or parts[0] != CB_PREFIX or callback.message is None:
        await callback.answer()
        return
    code = parts[1]
    entity_id = parts[2]
    if code == CB_STOP:
        await replace_markup(callback, stop_confirm_keyboard(entity_id))
        await callback.answer()
        return
    if code == CB_EPIC_STOP:
        await replace_markup(callback, epic_stop_confirm_keyboard(entity_id))
        await callback.answer()
        return
    if code in POST_KINDS:
        action = protocol.ACTION_OWNER_POST
        kind = POST_KINDS[code]
    elif code in EPIC_POST_KINDS:
        action = protocol.ACTION_OWNER_EPIC_POST
        kind = EPIC_POST_KINDS[code]
    else:
        await callback.answer()
        return
    result = await ask_hub(ctx, action, {protocol.FIELD_ID: entity_id, protocol.FIELD_KIND: kind})
    if result.reply is None:
        await callback.answer(result.error, show_alert=True)
        return
    await callback.answer(POSTED_TOAST.format(status=result.reply.get(protocol.FIELD_STATUS, "")))
    await replace_markup(callback, None)
