from __future__ import annotations

from pathlib import Path

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabHubConfig
from sa_home_devlab.hub import app as hub_app
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.http import CONTENT_DIR_KEY
from sa_home_devlab.hub.store import HubStore

NODE_NAME = "workstation"
OTHER_NODE = "backup-node"
CHAT_NAME = "chat-client"
TOOL_NAMES = (protocol.TOOL_GUIDE, protocol.TOOL_LIST)
TOOLS_CSV = ",".join(TOOL_NAMES)


class FakeNodes:
    def __init__(self, nodes: dict[str, frozenset[str]]):
        self._nodes = nodes

    async def addresses(self):
        return self._nodes


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    yield hub_store
    await hub_store.close()


@pytest.fixture
def nodes():
    return FakeNodes({NODE_NAME: frozenset({"127.0.0.1"}), OTHER_NODE: frozenset({"127.0.0.2"})})


@pytest.fixture
def service(store, nodes):
    from sa_home_devlab.hub.service import HubService

    return HubService(store, nodes)


async def test_issue_token_outside_nodes_with_tools_and_node_is_stored(store, service):
    issued = await service.run_command(
        protocol.ACTION_ISSUE_TOKEN,
        {"name": CHAT_NAME, "role": protocol.ROLE_CLIENT, "tools": TOOLS_CSV, "node": NODE_NAME},
    )
    principal = await store.authenticate(issued["token"])
    assert principal is not None
    assert tuple(principal.tools) == TOOL_NAMES
    assert principal.node == NODE_NAME


async def test_issue_token_outside_nodes_without_tools_is_refused(store, service):
    with pytest.raises(HubError):
        await service.run_command(
            protocol.ACTION_ISSUE_TOKEN,
            {"name": CHAT_NAME, "role": protocol.ROLE_CLIENT},
        )


@pytest.mark.parametrize("extra", [{}, {"node": "no-such-node"}])
async def test_issue_token_unknown_node_without_tools_is_refused(store, service, extra):
    with pytest.raises(HubError):
        await service.run_command(
            protocol.ACTION_ISSUE_TOKEN,
            {"name": CHAT_NAME, "role": protocol.ROLE_CLIENT, **extra},
        )


@pytest.mark.parametrize("tools", ["guide", f"{TOOLS_CSV},nope_tool"])
async def test_issue_token_with_unknown_tool_is_refused(store, service, tools):
    with pytest.raises(HubError):
        await service.run_command(
            protocol.ACTION_ISSUE_TOKEN,
            {"name": CHAT_NAME, "role": protocol.ROLE_CLIENT, "tools": tools, "node": NODE_NAME},
        )


def test_describe_declares_tools_and_node_optional(service):
    action = service.describe().find_action(protocol.ACTION_ISSUE_TOKEN)
    params = {param.name: param for param in action.params}
    assert params["tools"].required is False
    assert params["node"].required is False


def test_hub_config_content_dir_defaults_to_empty():
    assert DevlabHubConfig().content_dir == ""


def test_build_hub_app_stores_given_content_dir(store, tmp_path):
    content_dir = tmp_path / "content"
    content_dir.mkdir()
    application = hub_app.build_hub_app(
        store, FakeNodes({NODE_NAME: frozenset({"127.0.0.1"})}), content_dir=content_dir
    )
    assert application[CONTENT_DIR_KEY] == content_dir
    assert isinstance(application[CONTENT_DIR_KEY], Path)


def test_build_hub_app_without_content_dir_has_no_key(store):
    application = hub_app.build_hub_app(store, FakeNodes({NODE_NAME: frozenset({"127.0.0.1"})}))
    assert CONTENT_DIR_KEY not in application
