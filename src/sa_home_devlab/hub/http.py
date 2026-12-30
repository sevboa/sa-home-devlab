from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from aiohttp import web

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.nodes import NodeDirectory
from sa_home_devlab.hub.store import HubStore, Principal
from sa_home_devlab.hub.task_advisor import TaskAdvisor
from sa_home_devlab.hub.tool_texts import DEFAULT_TOOLS_LANG
from sa_home_devlab.hub.transitions import TransitionRefused
from sa_home_devlab.silence import SilenceSource, SilenceState, silence_period, silence_view

Handler = Callable[[web.Request], Awaitable[web.StreamResponse]]

BEARER_PREFIX = "bearer "
PUBLIC_ATTR = "devlab_public"
ROLES_ATTR = "devlab_roles"
PRINCIPAL_KEY = web.RequestKey("principal", Principal)
STORE_KEY = web.AppKey("store", HubStore)
NODES_KEY = web.AppKey("nodes", NodeDirectory)
SWARM_TOKEN_KEY = web.AppKey("swarm_token", str)
SILENCE_KEY = web.AppKey("silence", SilenceSource)
CONTENT_DIR_KEY = web.AppKey("content_dir", Path)
ALL_JOBS_CLIENTS_KEY = web.AppKey("all_jobs_clients", frozenset)
UPSTREAMS_KEY = web.AppKey("upstreams", dict)
TOOLS_LANG_KEY = web.AppKey("tools_lang", str)
ADVISOR_KEY = web.AppKey("advisor", TaskAdvisor)


async def silence_state(app: web.Application) -> SilenceState | None:
    if SILENCE_KEY not in app:
        return None
    return await app[SILENCE_KEY].load()


def public(handler: Handler) -> Handler:
    setattr(handler, PUBLIC_ATTR, True)
    return handler


def roles(*allowed: str) -> Callable[[Handler], Handler]:
    def mark(handler: Handler) -> Handler:
        setattr(handler, ROLES_ATTR, frozenset(allowed))
        return handler

    return mark


def _bearer(request: web.Request) -> str:
    header = request.headers.get("Authorization", "")
    if header.lower().startswith(BEARER_PREFIX):
        return header[len(BEARER_PREFIX) :].strip()
    return ""


@web.middleware
async def auth_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    if getattr(handler, PUBLIC_ATTR, False):
        return await handler(request)
    token = _bearer(request)
    principal = await request.app[STORE_KEY].authenticate(token) if token else None
    if principal is None:
        raise web.HTTPUnauthorized(headers={"WWW-Authenticate": "Bearer"})
    source = principal.node or principal.name
    node_ips = (await request.app[NODES_KEY].addresses()).get(source, frozenset())
    if request.remote not in node_ips:
        raise web.HTTPForbidden()
    if principal.tools and request.url.path.startswith((protocol.HTTP_API_PREFIX, protocol.HTTP_GIT_PREFIX)):
        raise web.HTTPForbidden()
    allowed = getattr(handler, ROLES_ATTR, None)
    if allowed is not None and principal.role not in allowed:
        raise web.HTTPForbidden()
    request[PRINCIPAL_KEY] = principal
    return await handler(request)


@web.middleware
async def error_middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
    try:
        return await handler(request)
    except HubError as exc:
        body = {protocol.FIELD_ERROR: str(exc)}
        if isinstance(exc, TransitionRefused):
            body[protocol.FIELD_STATUS] = exc.status
        return web.json_response(body, status=400)


@public
async def health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "service": protocol.SERVICE_NAME})


async def silence_body(request: web.Request) -> dict[str, Any]:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HubError("тело запроса: ожидается JSON-объект") from exc
    if not isinstance(body, dict):
        raise HubError("тело запроса: ожидается JSON-объект")
    return body


@roles(protocol.ROLE_CLIENT)
async def show_silence(request: web.Request) -> web.Response:
    state = await silence_state(request.app)
    return web.json_response({protocol.FIELD_SILENCE: silence_view(state)})


@roles(protocol.ROLE_CLIENT)
async def set_silence(request: web.Request) -> web.Response:
    body = await silence_body(request)
    silence = request.app[SILENCE_KEY]
    if body.get(protocol.FIELD_OFF):
        await silence.off()
        state = None
    else:
        state = await silence.start(
            silence_period(body.get(protocol.FIELD_MINUTES)),
            set_by=request[PRINCIPAL_KEY].name,
        )
    return web.json_response({protocol.FIELD_SILENCE: silence_view(state)})


def build_app(
    store: HubStore,
    nodes: NodeDirectory,
    swarm_token: str = "",
    silence: SilenceSource | None = None,
    content_dir: Path | None = None,
    all_jobs_clients: frozenset[str] = frozenset(),
    upstreams: dict[str, str] | None = None,
    tools_lang: str = DEFAULT_TOOLS_LANG,
    advisor: TaskAdvisor | None = None,
) -> web.Application:
    app = web.Application(middlewares=[error_middleware, auth_middleware])
    app[STORE_KEY] = store
    app[NODES_KEY] = nodes
    app[SWARM_TOKEN_KEY] = swarm_token
    if silence is not None:
        app[SILENCE_KEY] = silence
    if content_dir is not None:
        app[CONTENT_DIR_KEY] = content_dir
    app[ALL_JOBS_CLIENTS_KEY] = all_jobs_clients
    app[UPSTREAMS_KEY] = dict(upstreams or {})
    app[TOOLS_LANG_KEY] = tools_lang
    if advisor is not None:
        app[ADVISOR_KEY] = advisor
    app.router.add_get(protocol.HTTP_HEALTH_PATH, health)
    app.router.add_get(protocol.HTTP_SILENCE_PATH, show_silence)
    app.router.add_post(protocol.HTTP_SILENCE_PATH, set_silence)
    return app
