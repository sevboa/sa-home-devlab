from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

from aiohttp import web


def test_build_hub_app_returns_web_application():
    from sa_home_devlab.hub.app import build_hub_app

    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    app = build_hub_app(store, nodes, swarm_token="test-token")
    assert isinstance(app, web.Application)


def test_build_hub_app_accepts_silence_source():
    from sa_home_devlab.hub.app import build_hub_app

    from sa_home_devlab.hub.http import SILENCE_KEY
    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    silence = AsyncMock()
    app = build_hub_app(store, nodes, swarm_token="test-token", silence=silence)
    assert SILENCE_KEY in app
    assert app[SILENCE_KEY] is silence


def test_build_hub_app_registers_connect_routes():
    from sa_home_devlab.hub.app import build_hub_app

    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    app = build_hub_app(store, nodes, swarm_token="tok")
    routes = [r.resource.canonical for r in app.router.routes() if hasattr(r, "resource")]
    assert any("connect" in r for r in routes)


def test_build_hub_app_registers_git_routes():
    from sa_home_devlab.hub.app import build_hub_app

    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    app = build_hub_app(store, nodes, swarm_token="tok")
    routes = [r.resource.canonical for r in app.router.routes() if hasattr(r, "resource")]
    assert any("git" in r for r in routes)


def test_build_hub_app_registers_executor_routes():
    from sa_home_devlab.hub.app import build_hub_app

    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    app = build_hub_app(store, nodes, swarm_token="tok")
    routes = [r.resource.canonical for r in app.router.routes() if hasattr(r, "resource")]
    assert any("/api/" in r for r in routes)


def test_build_hub_app_registers_mcp_routes():
    from sa_home_devlab.hub.app import build_hub_app

    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    app = build_hub_app(store, nodes, swarm_token="tok")
    routes = [r.resource.canonical for r in app.router.routes() if hasattr(r, "resource")]
    assert any("mcp" in r for r in routes)


def test_run_hub_is_coroutine_function():
    from sa_home_devlab.hub.app import run_hub

    assert asyncio.iscoroutinefunction(run_hub)


def test_http_build_app_uses_silence_source():
    from sa_home_devlab.hub.http import SILENCE_KEY, build_app
    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    silence = AsyncMock()
    app = build_app(store, nodes, swarm_token="tok", silence=silence)
    assert SILENCE_KEY in app
    assert app[SILENCE_KEY] is silence


def test_http_build_app_without_silence_has_no_silence_key():
    from sa_home_devlab.hub.http import SILENCE_KEY, build_app
    from sa_home_devlab.hub.nodes import NodeDirectory
    from sa_home_devlab.hub.store import HubStore

    store = AsyncMock(spec=HubStore)
    nodes = AsyncMock(spec=NodeDirectory)
    app = build_app(store, nodes, swarm_token="tok")
    assert SILENCE_KEY not in app


def test_http_silence_source_protocol_exists():
    from sa_home_devlab.hub.http import SilenceSource

    assert hasattr(SilenceSource, "load")


def test_app_module_imports_silence_service():
    from sa_home_devlab.hub import app as hub_app

    assert hasattr(hub_app, "SilenceService")


def test_app_module_imports_node_link():
    from sa_home_devlab.hub import app as hub_app

    assert hasattr(hub_app, "NodeLink")
