from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.bot.jobs_view import render_card, render_page


@pytest.fixture
def sample_jobs():
    return [
        {
            protocol.FIELD_ID: "job-001",
            protocol.FIELD_STATUS: protocol.STATUS_RUNNING,
            protocol.FIELD_KIND: protocol.JOB_KIND_AGENT,
            protocol.FIELD_TITLE: "Fix login bug",
            protocol.FIELD_MODEL: "model-alpha",
            "project": "sa-home-node",
            "created": None,
            "started": None,
        },
        {
            protocol.FIELD_ID: "job-002",
            protocol.FIELD_STATUS: protocol.STATUS_QUEUED,
            protocol.FIELD_KIND: protocol.JOB_KIND_AGENT,
            protocol.FIELD_TITLE: "Add tests",
            protocol.FIELD_MODEL: "model-beta",
            "project": "sa-home-devlab",
            "created": None,
            "started": None,
        },
    ]


@pytest.fixture
def fake_ctx(sample_jobs):
    async def command(action, payload, **kwargs):
        if action == protocol.ACTION_OWNER_JOBS:
            return {
                protocol.FIELD_JOBS: sample_jobs,
                protocol.FIELD_TOTAL: len(sample_jobs),
            }
        return sample_jobs[0]

    ctx = MagicMock()
    ctx.node_link = MagicMock()
    ctx.node_link.command = AsyncMock(side_effect=command)
    return ctx


@pytest.mark.asyncio
async def test_jobs_command_sends_rich_message_with_keyboard(sample_jobs, fake_ctx):
    from sa_home_devlab.bot.handlers import handle_jobs

    fake_message = MagicMock()
    fake_message.answer = AsyncMock()
    fake_message.answer_rich = AsyncMock()

    await handle_jobs(fake_message, fake_ctx)

    expected_rich, expected_keyboard, _ = render_page(sample_jobs, 0, len(sample_jobs), now=datetime.now(UTC))
    fake_message.answer_rich.assert_awaited_once_with(
        rich_message=expected_rich, reply_markup=expected_keyboard
    )
    fake_message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_dj_p_callback_redraws_rich_page(sample_jobs, fake_ctx):
    from sa_home_devlab.bot.handlers import handle_dj_p

    fake_callback = MagicMock()
    fake_callback.data = "dj:p:0"
    fake_callback.message = MagicMock()
    fake_callback.message.edit_text = AsyncMock()
    fake_callback.answer = AsyncMock()

    await handle_dj_p(fake_callback, fake_ctx)

    expected_rich, expected_keyboard, _ = render_page(
        sample_jobs, 0, len(sample_jobs), now=datetime.now(UTC)
    )
    fake_callback.message.edit_text.assert_awaited_once_with(
        rich_message=expected_rich, reply_markup=expected_keyboard
    )


@pytest.mark.asyncio
async def test_dj_c_callback_redraws_rich_card(sample_jobs, fake_ctx):
    from sa_home_devlab.bot.handlers import handle_dj_c

    fake_callback = MagicMock()
    fake_callback.data = "dj:c:job-001"
    fake_callback.message = MagicMock()
    fake_callback.message.edit_text = AsyncMock()
    fake_callback.answer = AsyncMock()

    await handle_dj_c(fake_callback, fake_ctx)

    expected_rich, expected_keyboard = render_card(sample_jobs[0], 0, now=datetime.now(UTC))
    fake_callback.message.edit_text.assert_awaited_once_with(
        rich_message=expected_rich, reply_markup=expected_keyboard
    )
