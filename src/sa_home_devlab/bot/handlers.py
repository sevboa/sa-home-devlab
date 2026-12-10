from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sa_home_telegram.ui import redraw_rich

from sa_home_devlab import protocol
from sa_home_devlab.bot.hub_call import call_hub
from sa_home_devlab.bot.jobs_view import PAGE_SIZE, render_card, render_page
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

POST_KINDS = {
    CB_RELEASE: protocol.MSG_RELEASE,
    CB_STOP_CONFIRM: protocol.MSG_STOP,
    CB_RESUME: protocol.MSG_RESUME,
}

EPIC_POST_KINDS = {
    CB_EPIC_RESUME: protocol.MSG_RESUME,
    CB_EPIC_STOP_CONFIRM: protocol.MSG_STOP,
}


async def handle_jobs(message: Any, ctx: Any) -> None:
    result = await call_hub(ctx, protocol.ACTION_OWNER_JOBS, {
        protocol.FIELD_OFFSET: 0,
        protocol.FIELD_LIMIT: PAGE_SIZE,
    })
    jobs = result.get(protocol.FIELD_JOBS, [])
    total = result.get(protocol.FIELD_TOTAL, 0)
    if not jobs:
        await message.answer("Заданий нет.")
        return
    now = datetime.now(UTC)
    rich_msg, keyboard, _ = render_page(jobs, 0, total, now=now)
    await message.answer_rich(rich_message=rich_msg, reply_markup=keyboard)


async def handle_dj_p(callback: Any, ctx: Any) -> None:
    parts = callback.data.split(":")
    offset = int(parts[2]) if len(parts) > 2 else 0
    result = await call_hub(ctx, protocol.ACTION_OWNER_JOBS, {
        protocol.FIELD_OFFSET: offset,
        protocol.FIELD_LIMIT: PAGE_SIZE,
    })
    jobs = result.get(protocol.FIELD_JOBS, [])
    total = result.get(protocol.FIELD_TOTAL, 0)
    now = datetime.now(UTC)
    rich_msg, keyboard, _ = render_page(jobs, offset, total, now=now)
    await redraw_rich(callback, rich_msg, keyboard)
    await callback.answer()


async def handle_dj_c(callback: Any, ctx: Any) -> None:
    parts = callback.data.split(":")
    job_id = parts[2]
    job = await call_hub(ctx, protocol.ACTION_OWNER_JOB, {protocol.FIELD_ID: job_id})
    now = datetime.now(UTC)
    rich_msg, keyboard = render_card(job, 0, now=now)
    await redraw_rich(callback, rich_msg, keyboard)
    await callback.answer()


async def handle_dl_callback(callback: Any, ctx: Any) -> None:
    data = callback.data or ""
    parts = data.split(":")
    if len(parts) < 3 or parts[0] != CB_PREFIX:
        await callback.answer()
        return
    code = parts[1]
    entity_id = parts[2]

    if code == CB_STOP:
        await callback.message.edit_reply_markup(reply_markup=stop_confirm_keyboard(entity_id))
        await callback.answer()
        return

    if code == CB_EPIC_STOP:
        await callback.message.edit_reply_markup(reply_markup=epic_stop_confirm_keyboard(entity_id))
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

    try:
        await call_hub(ctx, action, {protocol.FIELD_ID: entity_id, protocol.FIELD_KIND: kind})
    except (ConnectionError, OSError, TimeoutError, RuntimeError) as exc:
        await callback.answer(str(exc), show_alert=True)
        return

    await callback.answer()
    await callback.message.edit_reply_markup(reply_markup=None)
