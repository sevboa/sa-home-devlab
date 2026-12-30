from __future__ import annotations

from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.mcp_core import Context
from sa_home_devlab.hub.mcp_texts import error_text, tool_texts
from sa_home_devlab.hub.task_advisor import AdviceOutcome, AdviceRequest


async def advice_first(
    ctx: Context, request: AdviceRequest, advice_id: str, advice_reply: str
) -> AdviceOutcome:
    if advice_id:
        await ctx.store.advices.check_reply(advice_id, ctx.client, advice_reply)
        return AdviceOutcome()
    if ctx.advisor is None:
        return AdviceOutcome()
    return await ctx.advisor.advise(request)


def held_view(ctx: Context, outcome: AdviceOutcome) -> dict[str, Any]:
    return {
        protocol.FIELD_CREATED_NOW: False,
        **outcome.view(),
        "next": error_text(ctx, "advice_next", advice_id=outcome.advice_id),
    }


async def created_view(
    ctx: Context,
    outcome: AdviceOutcome,
    advice_id: str,
    advice_reply: str,
    created_id: str,
    warnings: list[str],
) -> dict[str, Any]:
    if advice_id:
        await ctx.store.advices.close(advice_id, advice_reply, created_id)
    if outcome.warning is not None:
        warnings = [*warnings, tool_texts(ctx.tools_lang).phrase(outcome.warning)]
    checks = {protocol.FIELD_ADVICE_CHECKS: outcome.checks} if outcome.checks else {}
    return {"warnings": warnings, **checks}
