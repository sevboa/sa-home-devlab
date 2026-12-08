from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.bot.hub_call import call_hub
from sa_home_devlab.bot.jobs_view import PAGE_SIZE, render_card, render_page

log = logging.getLogger(__name__)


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
    await message.answer(rich_msg.html, reply_markup=keyboard)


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
    await callback.message.edit_text(rich_msg.html, reply_markup=keyboard)
    await callback.answer()


async def handle_dj_c(callback: Any, ctx: Any) -> None:
    parts = callback.data.split(":")
    job_id = parts[2]
    job = await call_hub(ctx, protocol.ACTION_OWNER_JOB, {protocol.FIELD_ID: job_id})
    now = datetime.now(UTC)
    rich_msg, keyboard = render_card(job, 0, now=now)
    await callback.message.edit_text(rich_msg.html, reply_markup=keyboard)
    await callback.answer()
