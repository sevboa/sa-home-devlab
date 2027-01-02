from __future__ import annotations

from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.mcp_advice import advice_first, created_view, held_view
from sa_home_devlab.hub.mcp_core import Context
from sa_home_devlab.hub.mcp_texts import model_warnings
from sa_home_devlab.hub.task_advisor import AdviceRequest


async def epic_submit(
    ctx: Context,
    project: str,
    base_branch: str,
    tasks: list[dict[str, Any]],
    notes: str = "",
    replaces: str = "",
    priority: int = 0,
    advice_id: str = "",
    advice_reply: str = "",
) -> Any:
    plan = await ctx.store.epics.checked_tasks(project, base_branch, tasks)
    request = AdviceRequest(ctx.client, project, base_branch, plan[0].title, plan)
    outcome = await advice_first(ctx, request, advice_id, advice_reply)
    if outcome.advices:
        return held_view(ctx, outcome)
    carried = ""
    carried_red: list[str] | None = None
    if replaces:
        carried = (await ctx.store.epics.view(ctx.client, replaces))[protocol.FIELD_NOTES]
        carried_red = await ctx.store.epics.collect_carried_red(replaces)
    view = await ctx.store.epics.submit(
        ctx.client,
        project,
        base_branch,
        tasks,
        notes=notes or carried,
        priority=priority,
        carried_red=carried_red,
    )
    if replaces:
        await ctx.store.epics.delete(replaces)
    models = sorted({t["model"] for t in tasks if isinstance(t.get("model"), str)})
    warnings = [w for name in models for w in await model_warnings(ctx, name)]
    return {
        "epic": view,
        **await created_view(
            ctx, outcome, advice_id, advice_reply, view[protocol.FIELD_ID], warnings
        ),
    }


async def epic(ctx: Context, id: str) -> Any:
    return await ctx.store.epics.view(ctx.job_owner(), id)


async def epic_resume(ctx: Context, id: str, approve: str = "") -> Any:
    await ctx.store.epics.view(ctx.job_owner(), id)
    return await ctx.store.epics.resume(id, approve=approve)


async def epic_stop(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.job_owner(), id)
    return await ctx.store.epics.stop(id)


async def epic_delete(ctx: Context, id: str) -> Any:
    await ctx.store.epics.view(ctx.job_owner(), id)
    return await ctx.store.epics.delete(id)
