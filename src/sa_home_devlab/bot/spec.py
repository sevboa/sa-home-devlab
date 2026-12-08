from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command as AiogramCommand
from sa_home_telegram.commands import Command
from sa_home_telegram.context import BotContext
from sa_home_telegram.spec import BotSpec, RouterSpec

from sa_home_devlab.bot.handlers import handle_dj_c, handle_dj_p, handle_dl_callback, handle_jobs
from sa_home_devlab.bot.notify import CB_PREFIX


def build_router(ctx: BotContext) -> Router:
    router = Router(name="devlab")

    @router.message(AiogramCommand(commands=["jobs"]))
    async def _jobs(message, **kwargs):
        await handle_jobs(message, ctx)

    @router.callback_query(F.data.startswith("dj:p:"))
    async def _dj_p(callback, **kwargs):
        await handle_dj_p(callback, ctx)

    @router.callback_query(F.data.startswith("dj:c:"))
    async def _dj_c(callback, **kwargs):
        await handle_dj_c(callback, ctx)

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
    on_start=_on_start,
    on_stop=_on_stop,
)
