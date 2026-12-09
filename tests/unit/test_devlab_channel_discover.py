from unittest.mock import MagicMock

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.channel import ChannelMcpServer, ChannelServer


@pytest.fixture
def mcp_server():
    async def send(line, event=None):
        pass

    channel = ChannelServer(session="test", detail=protocol.LEVEL_LOW, send=send)
    return ChannelMcpServer(channel)


async def test_discover_declares_channel_and_keeps_server_capabilities(mcp_server):
    entry = mcp_server._server._request_handlers["server/discover"]
    request_context = MagicMock(protocol_version="2026-07-28")
    result = await entry.handler(request_context, None)
    assert result.capabilities.experimental == {"claude/channel": {}}
    assert result.capabilities.tools is not None
    assert "2026-07-28" in result.supported_versions


def test_initialize_declares_channel(mcp_server):
    options = mcp_server._server.create_initialization_options(
        experimental_capabilities={"claude/channel": {}}
    )
    assert options.capabilities.experimental == {"claude/channel": {}}
