from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.types import InputRichMessage
from sa_home_telegram.book import SubscriptionBook
from sa_home_telegram.subs import Subscription

from sa_home_devlab import protocol

OWNER = Subscription(
    name="owner", chat_id=12345, event_types=frozenset({"*"}), allowed_commands=frozenset({"*"})
)
OWNER_WITHOUT_DEVLAB = replace(
    OWNER,
    except_event_types=frozenset(
        {protocol.EVENT_OWNER_NOTICE, protocol.EVENT_HUB_DB_CORRUPT, protocol.EVENT_HUB_GIT_CORRUPT}
    ),
)
GROUP = Subscription(name="group", chat_id=-500)
DEVLAB_GROUP = replace(GROUP, event_types=OWNER_WITHOUT_DEVLAB.except_event_types)


@pytest.fixture
def now():
    return datetime(2026, 12, 8, 12, 0, 0, tzinfo=UTC)


@pytest.fixture
def sample_jobs():
    return [
        {
            protocol.FIELD_ID: "job-001",
            protocol.FIELD_STATUS: protocol.STATUS_RUNNING,
            protocol.FIELD_KIND: protocol.JOB_KIND_AGENT,
            protocol.FIELD_TITLE: "Fix login bug",
            protocol.FIELD_MODEL: "claude-4",
            "project": "sa-home-node",
            "created": "2026-12-08T10:00:00+00:00",
            "started": "2026-12-08T10:05:00+00:00",
        },
        {
            protocol.FIELD_ID: "job-002",
            protocol.FIELD_STATUS: protocol.STATUS_QUEUED,
            protocol.FIELD_KIND: protocol.JOB_KIND_AGENT,
            protocol.FIELD_TITLE: "Add tests",
            protocol.FIELD_MODEL: "gpt-4",
            "project": "sa-home-devlab",
            "created": "2026-12-08T11:00:00+00:00",
            "started": None,
        },
    ]


@pytest.fixture
def sample_message():
    return {
        protocol.FIELD_SEQ: 42,
        protocol.FIELD_KIND: protocol.MSG_QUESTION,
        protocol.FIELD_JOB: {
            protocol.FIELD_ID: "job-001",
            protocol.FIELD_KIND: protocol.JOB_KIND_AGENT,
            protocol.FIELD_STATUS: protocol.STATUS_WAITING_OWNER,
            protocol.FIELD_TITLE: "Fix login bug",
            protocol.FIELD_MODEL: "claude-4",
            "project": "sa-home-node",
            protocol.PAYLOAD_TOKENS: 1500,
            protocol.PAYLOAD_COST_USD: 0.05,
        },
        protocol.FIELD_PAYLOAD: {
            protocol.PAYLOAD_TEXT: "What should I do about the edge case?",
        },
    }


@pytest.fixture
def fake_node_link():
    link = MagicMock()
    link.command = AsyncMock()
    return link


@pytest.fixture
def fake_app_state():
    state = MagicMock()
    store = {}
    state.get = AsyncMock(side_effect=lambda key: store.get(key))
    state.set = AsyncMock(side_effect=lambda key, value: store.update({key: value}))
    return state


@pytest.fixture
def fake_notifier():
    notifier = MagicMock()
    notifier.send_direct = AsyncMock()
    return notifier


@pytest.fixture
def fake_ctx(fake_node_link, fake_app_state, fake_notifier):
    ctx = MagicMock()
    ctx.node_link = fake_node_link
    ctx.app_state = fake_app_state
    ctx.notifier = fake_notifier
    ctx.book = SubscriptionBook([OWNER, GROUP])
    ctx.sections = {"devlab_notify": MagicMock(hub_node="test-node", facts_max_chars=1500)}
    return ctx


class TestBotSpec:
    def test_bot_spec_has_jobs_command(self):
        from sa_home_devlab.bot.spec import BOT

        command_names = [cmd.name for cmd in BOT.commands]
        assert "jobs" in command_names

    def test_bot_spec_has_routers_with_build(self):
        from sa_home_devlab.bot.spec import BOT

        assert len(BOT.routers) > 0
        for router_spec in BOT.routers:
            assert router_spec.build is not None

    def test_build_router_returns_router_named_devlab(self):
        from aiogram import Router

        from sa_home_devlab.bot.spec import build_router

        ctx = MagicMock()
        router = build_router(ctx)
        assert isinstance(router, Router)
        assert router.name == "devlab"


class TestJobsHandler:
    @pytest.mark.asyncio
    async def test_jobs_handler_shows_job_ids_and_status(self, sample_jobs, fake_ctx):
        from sa_home_devlab.bot.handlers import handle_jobs

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_JOBS: sample_jobs,
            protocol.FIELD_TOTAL: len(sample_jobs),
        }

        message = MagicMock()
        message.answer = AsyncMock()
        message.answer_rich = AsyncMock()

        await handle_jobs(message, fake_ctx)

        message.answer_rich.assert_awaited_once()
        rich_message = message.answer_rich.await_args.kwargs["rich_message"]
        assert "job-001" in rich_message.html
        assert "job-002" in rich_message.html

    @pytest.mark.asyncio
    async def test_jobs_handler_shows_empty_message_when_no_jobs(self, fake_ctx):
        from sa_home_devlab.bot.handlers import handle_jobs

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_JOBS: [],
            protocol.FIELD_TOTAL: 0,
        }

        message = MagicMock()
        message.answer = AsyncMock()

        await handle_jobs(message, fake_ctx)

        message.answer.assert_called_once()
        call_text = message.answer.call_args[0][0] if message.answer.call_args[0] else message.answer.call_args[1].get("text", "")
        assert "нет" in str(call_text).lower() or "пусто" in str(call_text).lower()

    @pytest.mark.asyncio
    async def test_dj_p_callback_pages(self, sample_jobs, fake_ctx):
        from sa_home_devlab.bot.handlers import handle_jobs_callback

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_JOBS: sample_jobs,
            protocol.FIELD_TOTAL: len(sample_jobs),
        }

        callback = MagicMock()
        callback.data = "dj:p:1"
        callback.message = MagicMock()
        callback.message.edit_text = AsyncMock()
        callback.answer = AsyncMock()

        await handle_jobs_callback(callback, fake_ctx)

        callback.answer.assert_called_once()
        callback.message.edit_text.assert_awaited_once()
        assert isinstance(callback.message.edit_text.await_args.kwargs["rich_message"], InputRichMessage)

    @pytest.mark.asyncio
    async def test_dj_c_callback_shows_card_with_job_id(self, sample_jobs, fake_ctx):
        from sa_home_devlab.bot.handlers import handle_jobs_callback

        fake_ctx.node_link.command.return_value = sample_jobs[0]

        callback = MagicMock()
        callback.data = "dj:c:job-001:0"
        callback.message = MagicMock()
        callback.message.edit_text = AsyncMock()
        callback.answer = AsyncMock()

        await handle_jobs_callback(callback, fake_ctx)

        callback.answer.assert_called_once()
        callback.message.edit_text.assert_awaited_once()
        rich_message = callback.message.edit_text.await_args.kwargs["rich_message"]
        assert "job-001" in rich_message.html


class TestDevlabNotifier:
    @pytest.mark.asyncio
    async def test_tick_sends_nonempty_text_with_keyboard(self, sample_message, fake_ctx):
        from sa_home_devlab.bot.notifier import DevlabNotifier
        from sa_home_devlab.bot.notify import CURSOR_KEY

        await fake_ctx.app_state.set(CURSOR_KEY, "0")

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_MESSAGES: [sample_message],
            protocol.FIELD_CURSOR: 42,
        }

        notifier = DevlabNotifier(ctx=fake_ctx)
        notifier._send = AsyncMock()

        await notifier.tick()

        notifier._send.assert_called_once()
        call_kwargs = notifier._send.call_args
        sent_text = call_kwargs[0][0] if call_kwargs[0] else call_kwargs[1].get("text", "")
        assert len(str(sent_text)) > 0
        assert "Вопрос" in str(sent_text) or "вопрос" in str(sent_text)

    @pytest.mark.asyncio
    async def test_cursor_saved_and_prevents_resend_after_restart(self, sample_message, fake_ctx):
        from sa_home_devlab.bot.notifier import DevlabNotifier
        from sa_home_devlab.bot.notify import CURSOR_KEY

        await fake_ctx.app_state.set(CURSOR_KEY, "0")

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_MESSAGES: [sample_message],
            protocol.FIELD_CURSOR: 42,
        }

        notifier1 = DevlabNotifier(ctx=fake_ctx)
        notifier1._send = AsyncMock()

        await notifier1.tick()
        notifier1._send.assert_called_once()

        fake_ctx.app_state.set.assert_called()

        fake_ctx.app_state.get = AsyncMock(return_value="42")

        notifier2 = DevlabNotifier(ctx=fake_ctx)
        notifier2._send = AsyncMock()

        await notifier2.tick()
        notifier2._send.assert_not_called()

    @pytest.mark.asyncio
    async def test_first_run_saves_cursor_and_sends_nothing(self, sample_message, fake_ctx):
        from sa_home_devlab.bot.notifier import DevlabNotifier
        from sa_home_devlab.bot.notify import CURSOR_KEY

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_MESSAGES: [sample_message],
            protocol.FIELD_CURSOR: 42,
        }

        notifier = DevlabNotifier(ctx=fake_ctx)
        notifier._send = AsyncMock()

        result = await notifier.tick()

        assert result == 0
        notifier._send.assert_not_called()
        fake_ctx.app_state.set.assert_called_once_with(CURSOR_KEY, "42")

    @pytest.mark.asyncio
    async def test_tick_uses_compose_text_from_notify_module(self, sample_message, fake_ctx):
        from sa_home_devlab.bot.notifier import DevlabNotifier
        from sa_home_devlab.bot.notify import CURSOR_KEY, compose_text

        await fake_ctx.app_state.set(CURSOR_KEY, "0")

        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_MESSAGES: [sample_message],
            protocol.FIELD_CURSOR: 42,
        }

        notifier = DevlabNotifier(ctx=fake_ctx)
        notifier._send = AsyncMock()

        await notifier.tick()

        expected_text = compose_text(sample_message, max_chars=1500)
        notifier._send.assert_called_once()
        call_kwargs = notifier._send.call_args
        sent_text = call_kwargs[0][0] if call_kwargs[0] else call_kwargs[1].get("text", "")
        assert sent_text == expected_text

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("subscriptions", "recipients"),
        [
            ([OWNER, GROUP], [12345]),
            ([OWNER_WITHOUT_DEVLAB, GROUP], []),
            ([OWNER_WITHOUT_DEVLAB, DEVLAB_GROUP], [-500]),
        ],
    )
    async def test_notice_follows_subscriptions_and_cursor_moves(
        self, subscriptions, recipients, sample_message, fake_ctx
    ):
        from sa_home_devlab.bot.notifier import DevlabNotifier
        from sa_home_devlab.bot.notify import CURSOR_KEY

        fake_ctx.book = SubscriptionBook(subscriptions)
        await fake_ctx.app_state.set(CURSOR_KEY, "0")
        fake_ctx.node_link.command.return_value = {
            protocol.FIELD_MESSAGES: [sample_message],
            protocol.FIELD_CURSOR: 42,
        }

        await DevlabNotifier(ctx=fake_ctx).tick()

        sent = fake_ctx.notifier.send_direct.await_args_list
        assert [call.args[0] for call in sent] == recipients
        assert await fake_ctx.app_state.get(CURSOR_KEY) == "42"
