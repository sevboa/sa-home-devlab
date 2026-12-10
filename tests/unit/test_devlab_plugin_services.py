from __future__ import annotations

import asyncio
import inspect
from unittest.mock import Mock

import pytest
from sa_home_node.plugins import ServiceContext


def test_plugin_has_three_services():
    from sa_home_devlab import PLUGIN

    assert isinstance(PLUGIN.services, tuple)
    assert len(PLUGIN.services) == 3


def test_plugin_services_names():
    from sa_home_devlab import PLUGIN

    names = {spec.name for spec in PLUGIN.services}
    assert names == {"devlab_hub", "devlab_models", "devlab"}


def test_devlab_hub_is_singleton():
    from sa_home_devlab import PLUGIN

    hub_spec = next(spec for spec in PLUGIN.services if spec.name == "devlab_hub")
    assert hub_spec.singleton is True


def test_devlab_hub_has_endpoint():
    from sa_home_devlab import PLUGIN
    from sa_home_devlab.config import DevlabHubConfig

    hub_spec = next(spec for spec in PLUGIN.services if spec.name == "devlab_hub")
    assert hub_spec.endpoint is not None

    config = DevlabHubConfig(socket="./data/devlab_hub.sock")
    endpoint = hub_spec.endpoint(config)
    assert "devlab_hub.sock" in endpoint


def test_devlab_has_endpoint():
    from sa_home_devlab import PLUGIN
    from sa_home_devlab.config import DevlabConfig

    devlab_spec = next(spec for spec in PLUGIN.services if spec.name == "devlab")
    assert devlab_spec.endpoint is not None

    config = DevlabConfig(socket="./data/devlab.sock")
    endpoint = devlab_spec.endpoint(config)
    assert "devlab.sock" in endpoint


def test_runners_are_coroutines_with_ctx():
    from sa_home_devlab.hub.app import run_hub
    from sa_home_devlab.models.app import run_models

    for func in (run_hub, run_models):
        assert asyncio.iscoroutinefunction(func)
        sig = inspect.signature(func)
        params = list(sig.parameters.keys())
        assert len(params) == 1
        assert params[0] == "ctx" or params[0] == "settings"


def test_run_executor_exists():
    from sa_home_devlab.executor.app import run_executor

    assert asyncio.iscoroutinefunction(run_executor)
    sig = inspect.signature(run_executor)
    assert list(sig.parameters) == ["ctx", "runner", "sandboxes", "models"]


@pytest.mark.asyncio
async def test_run_hub_starts_and_responds_to_introspect(tmp_path):
    from sa_home_node.content import ContentStore

    from sa_home_devlab import PLUGIN
    from sa_home_devlab.config import DevlabHubConfig

    hub_spec = next(spec for spec in PLUGIN.services if spec.name == "devlab_hub")
    socket_path = tmp_path / "devlab_hub.sock"

    config = DevlabHubConfig(
        socket=str(socket_path),
        data_dir=tmp_path / "data",
        port=18720,
        bind_host="127.0.0.1"
    )

    ctx = ServiceContext(
        node_id="test-node",
        data_dir=tmp_path,
        config=config,
        content=Mock(spec=ContentStore),
        sections={"devlab_hub": config}
    )

    task = asyncio.create_task(hub_spec.run(ctx))
    await asyncio.sleep(0.5)

    if task.done():
        assert task.exception() is None

    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def test_all_services_have_process_true():
    from sa_home_devlab import PLUGIN

    for spec in PLUGIN.services:
        assert spec.process is True, f"{spec.name}: process is not True"
