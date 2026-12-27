from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.mcp_core import Context
from sa_home_devlab.hub.mcp_limits import INBOX_DEFAULT_LIMIT, INBOX_KINDS, INBOX_MAX_LIMIT
from sa_home_devlab.hub.mcp_views import shortened

INBOX_TEXT_CHARS = 1500
INBOX_FAILURES_SHOWN = 10


def inbox_payload(payload: dict[str, Any]) -> dict[str, Any]:
    compact: dict[str, Any] = {}
    for key, value in payload.items():
        if key == protocol.PAYLOAD_TAIL:
            continue
        if isinstance(value, str):
            value = shortened(value, INBOX_TEXT_CHARS)
        elif key == "failures" and isinstance(value, list):
            value = value[:INBOX_FAILURES_SHOWN]
        compact[key] = value
    return compact


def inbox_row(message: Any) -> dict[str, Any]:
    return {
        protocol.FIELD_SEQ: message.seq,
        "job_id": message.job_id,
        "kind": message.kind,
        "created": message.created,
        "read": message.read,
        "payload": inbox_payload(message.payload),
    }


def utc_moment(field_name: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    try:
        moment = datetime.fromisoformat(value.strip())
    except ValueError:
        raise HubError("bad_date", field=field_name, value=value) from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(UTC).isoformat()


async def inbox(
    ctx: Context,
    job_id: str | None = None,
    unread: bool = True,
    since: int = 0,
    after: str | None = None,
    before: str | None = None,
    kinds: list[str] | None = None,
    limit: int = INBOX_DEFAULT_LIMIT,
) -> Any:
    if since < 0 or not 1 <= limit <= INBOX_MAX_LIMIT:
        raise HubError("inbox_range", limit_max=INBOX_MAX_LIMIT)
    created_after = utc_moment("after", after)
    created_before = utc_moment("before", before)
    owner = ctx.client
    if job_id:
        job = await ctx.store.queue.lookup.get_job(job_id, ctx.job_owner())
        owner = job.client
    messages = await ctx.store.queue.inbox.client_messages(
        owner,
        kinds or INBOX_KINDS,
        job_id=job_id or None,
        unread_only=unread,
        since=since,
        created_after=created_after,
        created_before=created_before,
        limit=limit,
    )
    if unread:
        await ctx.store.queue.inbox.mark_read([m.seq for m in messages])
    reply = {
        protocol.FIELD_MESSAGES: [inbox_row(m) for m in messages],
        protocol.FIELD_CURSOR: messages[-1].seq if messages else since,
    }
    arguments = {
        "job_id": job_id,
        "unread": unread,
        "since": since,
        "after": after,
        "before": before,
        "kinds": kinds,
        "limit": limit,
    }
    return ctx.store.poll_memory.mark(ctx.client, protocol.TOOL_INBOX, arguments, reply)


async def ack(ctx: Context, upto: int) -> Any:
    return {"acked": await ctx.store.queue.inbox.ack(ctx.client, upto)}


async def send(ctx: Context, kind: str, job_id: str, payload: dict[str, Any]) -> Any:
    message = await ctx.store.queue.post_from_client(ctx.job_owner(), job_id, kind, payload)
    job = await ctx.store.queue.lookup.get_job(job_id, ctx.job_owner())
    return {protocol.FIELD_SEQ: message.seq, "status": job.status}


async def answer(ctx: Context, id: str, text: str) -> Any:
    if not text.strip():
        raise HubError("answer_empty")
    return await send(ctx, protocol.MSG_ANSWER, id, {protocol.PAYLOAD_TEXT: text})


def check_watch_ids(ids: list[str]) -> None:
    if not ids:
        raise HubError("watch_ids_empty")


async def watch(ctx: Context, chat_id: str, ids: list[str]) -> Any:
    check_watch_ids(ids)
    await ctx.store.watches.watch(chat_id, ids)
    return {protocol.FIELD_WATCHING: await ctx.store.watching(chat_id)}


async def unwatch(ctx: Context, chat_id: str, ids: list[str]) -> Any:
    check_watch_ids(ids)
    await ctx.store.watches.unwatch(chat_id, ids)
    return {protocol.FIELD_WATCHING: await ctx.store.watching(chat_id)}
