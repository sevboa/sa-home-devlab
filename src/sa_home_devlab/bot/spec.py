from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command as AiogramCommand
from sa_home_node.proto.wire import Envelope
from sa_home_telegram.commands import Command
from sa_home_telegram.context import BotContext
from sa_home_telegram.spec import BotSpec, EventRoute, RouterSpec

from sa_home_devlab import protocol
from sa_home_devlab.bot.handlers import handle_dl_callback, handle_jobs, handle_jobs_callback
from sa_home_devlab.bot.jobs_view import CB_JOBS
from sa_home_devlab.bot.notify import CB_PREFIX, render_db_corrupt, render_git_corrupt


def build_router(ctx: BotContext) -> Router:
    router = Router(name="devlab")

    @router.message(AiogramCommand(commands=["jobs"]))
    async def _jobs(message, **kwargs):
        await handle_jobs(message, ctx)

    @router.callback_query(F.data.startswith(f"{CB_JOBS}:"))
    async def _jobs_callback(callback, **kwargs):
        await handle_jobs_callback(callback, ctx)

    @router.callback_query(F.data.startswith(f"{CB_PREFIX}:"))
    async def _dl(callback, **kwargs):
        await handle_dl_callback(callback, ctx)

    return router


_notifier_instance = None


async def _on_start(ctx: BotContext) -> None:
    global _notifier_instance
    from sa_home_devlab.bot.notifier import DevlabNotifier
    owner_ids = [sub.chat_id for sub in ctx.book.all() if sub.is_owner]
    _notifier_instance = DevlabNotifier(
        ctx=ctx,
        owner_ids=owner_ids,
    )
    await _notifier_instance.start()


async def _on_stop(ctx: BotContext) -> None:
    global _notifier_instance
    if _notifier_instance is not None:
        await _notifier_instance.stop()
        _notifier_instance = None


async def _handle_db_corrupt(ctx: BotContext, env: Envelope) -> None:
    data = env.payload.get("data") or {}
    text = render_db_corrupt(data)
    for sub in ctx.book.all():
        if sub.is_owner:
            await ctx.notifier.send_direct(
                sub.chat_id,
                text,
                dedup_key=f"devlab-db-corrupt:{env.id}",
            )


async def _handle_git_corrupt(ctx: BotContext, env: Envelope) -> None:
    data = env.payload.get("data") or {}
    text = render_git_corrupt(data)
    for sub in ctx.book.all():
        if sub.is_owner:
            await ctx.notifier.send_direct(
                sub.chat_id,
                text,
                dedup_key=f"devlab-git-corrupt:{env.id}",
            )


BOT = BotSpec(
    commands=(
        Command(
            name="jobs",
            description="Задания devlab",
            universal=False,
            menu=True,
            right=None,
            callback_codes=("dj",),
        ),
    ),
    routers=(
        RouterSpec(order=50, build=build_router),
    ),
    event_routes=(
        EventRoute(
            names=frozenset({protocol.EVENT_HUB_DB_CORRUPT}),
            handle=_handle_db_corrupt,
        ),
        EventRoute(
            names=frozenset({protocol.EVENT_HUB_GIT_CORRUPT}),
            handle=_handle_git_corrupt,
        ),
    ),
    on_start=_on_start,
    on_stop=_on_stop,
)
