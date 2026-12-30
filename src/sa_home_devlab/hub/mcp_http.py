from __future__ import annotations

import json
from typing import Any

from aiohttp import web

from sa_home_devlab import protocol
from sa_home_devlab.hub import mcp_core, mcp_texts, mcp_tools
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.http import (
    ADVISOR_KEY,
    ALL_JOBS_CLIENTS_KEY,
    CONTENT_DIR_KEY,
    PRINCIPAL_KEY,
    STORE_KEY,
    TOOLS_LANG_KEY,
    UPSTREAMS_KEY,
    roles,
)
from sa_home_devlab.hub.tool_texts import DEFAULT_TOOLS_LANG, ToolTexts

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


def reply(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": protocol.MCP_JSONRPC, "id": request_id, "result": result}


def failure(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": protocol.MCP_JSONRPC,
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def initialize(params: dict[str, Any], texts: ToolTexts) -> dict[str, Any]:
    asked = params.get("protocolVersion")
    version = asked if asked in protocol.MCP_PROTOCOL_VERSIONS else protocol.MCP_PROTOCOL_VERSIONS[0]
    return {
        "protocolVersion": version,
        "capabilities": {"tools": {}, "resources": {}},
        "serverInfo": {"name": protocol.MCP_SERVER_NAME, "version": "1"},
        "instructions": texts.instructions(),
    }


def tools_list(granted: tuple[str, ...], texts: ToolTexts) -> dict[str, Any]:
    return {
        "tools": [
            {
                "name": tool.name,
                "description": tool.description(texts),
                "inputSchema": tool.schema(texts),
            }
            for tool in mcp_tools.visible_tools(granted)
        ]
    }


def text_result(text: str, is_error: bool) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


async def tools_call(ctx: mcp_core.Context, params: dict[str, Any], texts: ToolTexts) -> dict[str, Any]:
    tool = mcp_tools.TOOLS_BY_NAME.get(params.get("name", ""))
    if tool is None:
        raise RpcError(INVALID_PARAMS, texts.error("no_tool", tool=params.get("name")))
    if ctx.tools and tool.name not in ctx.tools:
        return text_result(texts.error("no_access", tool=tool.name, client=ctx.client), True)
    arguments = params.get("arguments") or {}
    if not isinstance(arguments, dict):
        raise RpcError(INVALID_PARAMS, texts.error("arguments_not_object"))
    try:
        result = await tool.handler(ctx, **tool.check(arguments))
    except HubError as exc:
        return text_result(texts.phrase(exc.phrase), True)
    return text_result(json.dumps(result, ensure_ascii=False, indent=2), False)


def resources_list(texts: ToolTexts) -> dict[str, Any]:
    return {
        "resources": [
            {
                "uri": uri,
                "name": texts.resource(uri)["name"],
                "description": texts.resource(uri)["description"],
                "mimeType": mcp_tools.MARKDOWN_MIME,
            }
            for uri in mcp_tools.RESOURCE_URIS
        ]
    }


def resources_read(params: dict[str, Any], texts: ToolTexts) -> dict[str, Any]:
    uri = params.get("uri", "")
    if uri not in mcp_tools.RESOURCE_URIS:
        raise RpcError(INVALID_PARAMS, texts.error("resource_missing", uri=uri))
    return {
        "contents": [
            {
                "uri": uri,
                "mimeType": mcp_tools.MARKDOWN_MIME,
                "text": mcp_tools.read_resource(uri, texts),
            }
        ]
    }


async def dispatch(ctx: mcp_core.Context, method: str, params: dict[str, Any]) -> dict[str, Any]:
    texts = mcp_texts.tool_texts(ctx.tools_lang)
    if method == protocol.MCP_METHOD_INITIALIZE:
        return initialize(params, texts)
    if method == protocol.MCP_METHOD_PING:
        return {}
    if method == protocol.MCP_METHOD_TOOLS_LIST:
        return tools_list(ctx.tools, texts)
    if method == protocol.MCP_METHOD_TOOLS_CALL:
        return await tools_call(ctx, params, texts)
    if method == protocol.MCP_METHOD_RESOURCES_LIST:
        return resources_list(texts)
    if method == protocol.MCP_METHOD_RESOURCES_READ:
        return resources_read(params, texts)
    raise RpcError(METHOD_NOT_FOUND, texts.error("method_unsupported", method=method))


@roles(protocol.ROLE_CLIENT)
async def mcp_post(request: web.Request) -> web.Response:
    tools_lang = request.app.get(TOOLS_LANG_KEY, DEFAULT_TOOLS_LANG)
    texts = mcp_texts.tool_texts(tools_lang)
    try:
        body = json.loads(await request.read())
    except (json.JSONDecodeError, UnicodeDecodeError):
        return web.json_response(failure(None, PARSE_ERROR, texts.error("body_not_json")), status=400)
    if not isinstance(body, dict) or not isinstance(body.get("method"), str):
        return web.json_response(
            failure(None, INVALID_REQUEST, texts.error("request_not_single")), status=400
        )
    if "id" not in body:
        return web.Response(status=202)
    params = body.get("params") or {}
    if not isinstance(params, dict):
        return web.json_response(failure(body["id"], INVALID_PARAMS, texts.error("params_not_object")))
    principal = request[PRINCIPAL_KEY]
    ctx = mcp_core.Context(
        request.app[STORE_KEY],
        principal.name,
        request.headers.get("X-Devlab-Session", ""),
        principal.tools,
        request.app.get(CONTENT_DIR_KEY),
        principal.role,
        principal.name in request.app.get(ALL_JOBS_CLIENTS_KEY, frozenset()),
        request.app.get(UPSTREAMS_KEY, {}),
        tools_lang,
        request.app.get(ADVISOR_KEY),
    )
    try:
        return web.json_response(reply(body["id"], await dispatch(ctx, body["method"], params)))
    except RpcError as exc:
        return web.json_response(failure(body["id"], exc.code, str(exc)))


def add_routes(app: web.Application) -> None:
    app.router.add_post(protocol.HTTP_MCP_PATH, mcp_post)
