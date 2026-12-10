from types import SimpleNamespace

import pytest
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS, MODERN_PROTOCOL_VERSIONS

from sa_home_devlab import protocol
from sa_home_devlab.channel import CHANNEL_CAPABILITIES, ChannelMcpServer, ChannelServer

HANDSHAKE_REQUEST_VERSION = "2025-11-25"
CHANNEL_NOTIFICATION_METHOD = "notifications/claude/channel"
NOTIFICATION_CONTENT = "devlab_job job_id=job-7 kind=step_done text=шаг сделан"
NOTIFICATION_META = {"job_id": "job-7", "kind": "step_done", "level": "low"}


class RecordingConnection:
    def __init__(self) -> None:
        self.notifications: list[tuple[str, dict]] = []

    async def notify(self, method: str, params: dict) -> None:
        self.notifications.append((method, params))


async def drop_event_line(line: str, event: dict | None = None) -> None:
    return None


@pytest.fixture
def mcp_server():
    channel = ChannelServer(session="test-session", detail=protocol.LEVEL_LOW, send=drop_event_line)
    return ChannelMcpServer(channel)


async def discover_result(mcp_server: ChannelMcpServer):
    entry = mcp_server._server._request_handlers["server/discover"]
    request_context = SimpleNamespace(protocol_version=HANDSHAKE_REQUEST_VERSION)
    return await entry.handler(request_context, None)


@pytest.mark.parametrize("modern_version", MODERN_PROTOCOL_VERSIONS)
async def test_discover_supported_versions_exclude_modern(mcp_server, modern_version):
    result = await discover_result(mcp_server)
    assert modern_version not in result.supported_versions


async def test_discover_supported_versions_are_handshake_versions(mcp_server):
    result = await discover_result(mcp_server)
    assert result.supported_versions == list(HANDSHAKE_PROTOCOL_VERSIONS)


async def test_discover_declares_channel_experimental(mcp_server):
    result = await discover_result(mcp_server)
    assert result.capabilities.experimental == {"claude/channel": {}}


def test_initialize_options_declare_channel_experimental(mcp_server):
    server = mcp_server._server
    options = server.create_initialization_options(experimental_capabilities=CHANNEL_CAPABILITIES)
    assert options.capabilities.experimental == {"claude/channel": {}}


async def test_send_notification_uses_connection_notify(mcp_server):
    connection = RecordingConnection()
    mcp_server._connection = connection

    await mcp_server._send_notification(NOTIFICATION_CONTENT, NOTIFICATION_META)

    assert connection.notifications == [
        (CHANNEL_NOTIFICATION_METHOD, {"content": NOTIFICATION_CONTENT, "meta": NOTIFICATION_META})
    ]
