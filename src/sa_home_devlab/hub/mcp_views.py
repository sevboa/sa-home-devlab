from __future__ import annotations

from typing import Any

from sa_home_devlab import limit_watch, protocol
from sa_home_devlab.hub.mcp_core import Context
from sa_home_devlab.hub.task_parts import title_of
from sa_home_devlab.wire import wire_job


def job_view(job: Any, with_task: bool = True) -> dict[str, Any]:
    data = wire_job(job)
    data[protocol.FIELD_ACTIVE_S] = job.active_s()
    data[protocol.FIELD_TITLE] = title_of(job.task)
    if not with_task:
        del data["task"]
    return data


def live_fields(job: Any, live: dict[str, Any]) -> dict[str, Any]:
    fields: dict[str, Any] = {protocol.PAYLOAD_TOKENS: max(job.tokens, live.get(protocol.PAYLOAD_TOKENS, 0))}
    for key in protocol.LIVE_VIEW_FIELDS:
        if key in live:
            fields[key] = live[key]
    if job.status == protocol.STATUS_RUNNING and live.get(protocol.FIELD_PHASE):
        fields[protocol.FIELD_PHASE] = live[protocol.FIELD_PHASE]
    if job.status == protocol.STATUS_RUNNING and job.kind == protocol.JOB_KIND_AGENT:
        resources = limit_watch.near(live)
        if resources:
            fields[protocol.FIELD_NEAR_LIMIT] = resources
    if not live.get(protocol.FIELD_USAGE_KNOWN, True) and not fields[protocol.PAYLOAD_TOKENS]:
        fields[protocol.FIELD_USAGE_KNOWN] = False
    return fields


JOB_STATUS_MESSAGE: dict[str, tuple[str, str]] = {
    protocol.STATUS_WAITING_OWNER: (protocol.MSG_QUESTION, "question"),
    protocol.STATUS_FAILED: (protocol.MSG_FAILED, "reason"),
}


def shortened(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


async def status_message(ctx: Context, job: Any, chars: int | None = None) -> dict[str, str]:
    wanted = JOB_STATUS_MESSAGE.get(job.status)
    if wanted is None:
        return {}
    kind, field_name = wanted
    message = await ctx.store.queue.lookup.last_message(job.id, kind)
    text = message.payload.get(protocol.PAYLOAD_TEXT) if message else None
    if not text:
        return {}
    view: dict[str, Any] = {field_name: shortened(text, chars) if chars else text}
    if message and message.payload.get(protocol.PAYLOAD_CRANE):
        view[protocol.FIELD_CRANE] = True
    return view
