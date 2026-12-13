from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.bot.handlers import HUB_DOWN_TEXT
from sa_home_devlab.bot.notify import CB_PREFIX

JOB_ID = "job-42"
EPIC_ID = "epic-7"


@pytest.fixture
def fake_node_link():
    link = MagicMock()
    link.command = AsyncMock(return_value={})
    return link


@pytest.fixture
def fake_ctx(fake_node_link):
    ctx = MagicMock()
    ctx.node_link = fake_node_link
    ctx.sections = {"devlab_hub": SimpleNamespace(hub_node="test-node")}
    return ctx


def _make_callback(data):
    cb = MagicMock()
    cb.data = data
    cb.answer = AsyncMock()
    cb.message = MagicMock()
    cb.message.edit_text = AsyncMock()
    cb.message.edit_reply_markup = AsyncMock()
    return cb


@pytest.mark.asyncio
async def test_release_calls_hub_release(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:rel:{JOB_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_called_once()
    call_args = fake_node_link.command.call_args
    assert call_args[0][0] == protocol.ACTION_OWNER_POST
    assert call_args[0][1] == {protocol.FIELD_ID: JOB_ID, protocol.FIELD_KIND: protocol.MSG_RELEASE}


@pytest.mark.asyncio
async def test_resume_calls_hub_resume(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:res:{JOB_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_called_once()
    call_args = fake_node_link.command.call_args
    assert call_args[0][0] == protocol.ACTION_OWNER_POST
    assert call_args[0][1] == {protocol.FIELD_ID: JOB_ID, protocol.FIELD_KIND: protocol.MSG_RESUME}


@pytest.mark.asyncio
async def test_stop_shows_confirmation(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:stop:{JOB_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_not_called()
    cb.message.edit_reply_markup.assert_called_once()
    cb.answer.assert_called_once()


@pytest.mark.asyncio
async def test_stop_confirm_calls_hub_stop(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:stopc:{JOB_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_called_once()
    call_args = fake_node_link.command.call_args
    assert call_args[0][0] == protocol.ACTION_OWNER_POST
    assert call_args[0][1] == {protocol.FIELD_ID: JOB_ID, protocol.FIELD_KIND: protocol.MSG_STOP}


@pytest.mark.asyncio
async def test_epic_resume_calls_hub_epic_resume(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:epr:{EPIC_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_called_once()
    call_args = fake_node_link.command.call_args
    assert call_args[0][0] == protocol.ACTION_OWNER_EPIC_POST
    assert call_args[0][1] == {protocol.FIELD_ID: EPIC_ID, protocol.FIELD_KIND: protocol.MSG_RESUME}


@pytest.mark.asyncio
async def test_epic_stop_shows_confirmation(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:eps:{EPIC_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_not_called()
    cb.message.edit_reply_markup.assert_called_once()
    cb.answer.assert_called_once()


@pytest.mark.asyncio
async def test_epic_stop_confirm_calls_hub_epic_stop(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    cb = _make_callback(f"{CB_PREFIX}:epsc:{EPIC_ID}")
    await handle_dl(cb, fake_ctx)
    fake_node_link.command.assert_called_once()
    call_args = fake_node_link.command.call_args
    assert call_args[0][0] == protocol.ACTION_OWNER_EPIC_POST
    assert call_args[0][1] == {protocol.FIELD_ID: EPIC_ID, protocol.FIELD_KIND: protocol.MSG_STOP}


@pytest.mark.asyncio
async def test_hub_error_shown_to_owner(fake_ctx, fake_node_link):
    handle_dl = pytest.importorskip(
        "sa_home_devlab.bot.handlers",
        reason="обработчик dl:* ещё не добавлен в handlers.py",
    ).handle_dl_callback
    fake_node_link.command = AsyncMock(side_effect=RuntimeError("hub down"))
    cb = _make_callback(f"{CB_PREFIX}:rel:{JOB_ID}")
    await handle_dl(cb, fake_ctx)
    cb.answer.assert_called_once()
    call_args = cb.answer.call_args
    assert call_args[0][0] == HUB_DOWN_TEXT
