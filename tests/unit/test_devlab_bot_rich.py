from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.bot.handlers import (
    HUB_DOWN_TEXT,
    counts_by_status,
    handle_jobs,
    handle_jobs_callback,
)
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
    fake_message = MagicMock()
    fake_message.answer = AsyncMock()
    fake_message.answer_rich = AsyncMock()

    await handle_jobs(fake_message, fake_ctx)

    expected_rich, expected_keyboard, _ = render_page(
        sample_jobs, 0, len(sample_jobs), now=datetime.now(UTC), counts=counts_by_status(sample_jobs)
    )
    fake_message.answer_rich.assert_awaited_once_with(
        rich_message=expected_rich, reply_markup=expected_keyboard
    )
    fake_message.answer.assert_not_awaited()


@pytest.mark.asyncio
async def test_dj_p_callback_redraws_rich_page(sample_jobs, fake_ctx):
    fake_callback = MagicMock()
    fake_callback.data = "dj:p:0"
    fake_callback.message = MagicMock()
    fake_callback.message.edit_text = AsyncMock()
    fake_callback.answer = AsyncMock()

    await handle_jobs_callback(fake_callback, fake_ctx)

    expected_rich, expected_keyboard, _ = render_page(
        sample_jobs, 0, len(sample_jobs), now=datetime.now(UTC), counts=counts_by_status(sample_jobs)
    )
    fake_callback.message.edit_text.assert_awaited_once_with(
        rich_message=expected_rich, reply_markup=expected_keyboard
    )


@pytest.mark.asyncio
async def test_dj_c_callback_redraws_rich_card(sample_jobs, fake_ctx):
    fake_callback = MagicMock()
    fake_callback.data = "dj:c:job-001:0"
    fake_callback.message = MagicMock()
    fake_callback.message.edit_text = AsyncMock()
    fake_callback.answer = AsyncMock()

    await handle_jobs_callback(fake_callback, fake_ctx)

    expected_rich, expected_keyboard = render_card(sample_jobs[0], 0, now=datetime.now(UTC))
    fake_callback.message.edit_text.assert_awaited_once_with(
        rich_message=expected_rich, reply_markup=expected_keyboard
    )


def _jobs_callback(data: str) -> MagicMock:
    callback = MagicMock()
    callback.data = data
    callback.message = MagicMock()
    callback.message.edit_text = AsyncMock()
    callback.message.answer_document = AsyncMock()
    callback.answer = AsyncMock()
    return callback


def test_page_line_links_to_card_and_card_has_task_and_stop_buttons(sample_jobs):
    rich_message, _, _ = render_page(sample_jobs, 0, len(sample_jobs), now=datetime.now(UTC))
    assert 'data="dj:c:job-001:0"' in rich_message.html
    _, keyboard = render_card(sample_jobs[0], 0, now=datetime.now(UTC))
    datas = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "dj:t:job-001" in datas
    assert "dj:s:job-001:0" in datas
    assert "dj:p:0" in datas


def test_page_shows_epics_on_first_page_only(sample_jobs):
    epics = [{protocol.FIELD_ID: "ep-1", protocol.FIELD_TITLE: "Переезд", "done": 1, "total": 3}]
    first, _, _ = render_page(sample_jobs, 0, 2, now=datetime.now(UTC), epics=epics)
    later, _, _ = render_page(sample_jobs, 20, 22, now=datetime.now(UTC), epics=epics)
    assert "ep-1" in first.html and "1/3" in first.html
    assert "ep-1" not in later.html


@pytest.mark.asyncio
async def test_stop_asks_confirmation_on_card(fake_ctx):
    callback = _jobs_callback("dj:s:job-001:0")
    await handle_jobs_callback(callback, fake_ctx)
    keyboard = callback.message.edit_text.await_args.kwargs["reply_markup"]
    datas = [button.callback_data for row in keyboard.inline_keyboard for button in row]
    assert "dj:S:job-001:0" in datas
    fake_ctx.node_link.command.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("code", "kind"),
    [("S", protocol.MSG_STOP), ("r", protocol.MSG_RELEASE), ("u", protocol.MSG_RESUME)],
)
async def test_card_action_posts_to_hub_and_redraws_card(fake_ctx, code, kind):
    callback = _jobs_callback(f"dj:{code}:job-001:0")
    await handle_jobs_callback(callback, fake_ctx)
    first_call = fake_ctx.node_link.command.await_args_list[0]
    assert first_call.args[0] == protocol.ACTION_OWNER_POST
    assert first_call.args[1] == {protocol.FIELD_ID: "job-001", protocol.FIELD_KIND: kind}
    callback.message.edit_text.assert_awaited_once()


@pytest.mark.asyncio
async def test_task_button_sends_task_file(fake_ctx):
    fake_ctx.node_link.command = AsyncMock(
        return_value={protocol.FIELD_TITLE: "Задача", protocol.FIELD_TASK: "# текст"}
    )
    callback = _jobs_callback("dj:t:job-001")
    await handle_jobs_callback(callback, fake_ctx)
    document = callback.message.answer_document.await_args.args[0]
    assert document.filename == "task-job-001.md"


@pytest.mark.asyncio
async def test_hub_down_on_page_alerts_owner(fake_ctx):
    fake_ctx.node_link.command = AsyncMock(side_effect=ConnectionError("нет связи"))
    callback = _jobs_callback("dj:p:0")
    await handle_jobs_callback(callback, fake_ctx)
    callback.answer.assert_awaited_once_with(HUB_DOWN_TEXT, show_alert=True)
