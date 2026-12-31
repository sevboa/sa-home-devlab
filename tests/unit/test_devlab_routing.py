from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.routing import (
    MODELS_ANY,
    MODELS_EXTERNAL,
    MODELS_LOCAL,
    MODELS_REMOTE,
    CatalogEntry,
    ModelCatalog,
)
from tests.unit import test_devlab_executor_flow as executor_tests

env = executor_tests.env


@pytest.mark.parametrize(
    "limits,exhausted",
    [
        (None, False),
        ({}, False),
        ({protocol.LIMIT_RPD_LEFT: 0}, True),
        ({protocol.LIMIT_PROVIDER_LEFT: 0}, True),
        ({protocol.LIMIT_RPD_LEFT: None, protocol.LIMIT_PROVIDER_LEFT: None}, False),
        ({protocol.LIMIT_RPD_LEFT: 5}, False),
    ],
)
def test_catalog_entry_reads_exhausted_from_hub(limits, exhausted):
    data = {protocol.MODEL_NAME: "m"}
    if limits is not None:
        data[protocol.FIELD_LIMITS] = {data[protocol.MODEL_NAME]: limits}
    entry = CatalogEntry.from_hub(data)

    assert entry.exhausted is exhausted


@pytest.mark.parametrize(
    ("relay2_left", "expected"), [(None, ["glm"]), (0, [])], ids=("one-left", "both-exhausted")
)
async def test_catalog_names_skip_exhausted(env, relay2_left, expected):
    model = "glm"
    gateways = (("relay2", "http://w:8721", relay2_left), ("relay1", "http://j:8721", 0))
    for name, url, left in gateways:
        token = await env.store.issue_token(name, protocol.ROLE_GATEWAY)
        principal = await env.store.authenticate(token)
        beat = {
            protocol.FIELD_MODELS: [{protocol.MODEL_NAME: model, protocol.MODEL_REMOTE: True}],
            protocol.FIELD_URL: url,
        }
        if left is not None:
            beat[protocol.FIELD_LIMITS] = {model: {protocol.LIMIT_RPD_LEFT: left}}
        await env.store.heartbeat(principal, beat)
    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)

    assert await ModelCatalog(hub).names() == expected


async def test_catalog_names_filters_by_slot_kind(env):
    gw_token = await env.store.issue_token("gw1", protocol.ROLE_GATEWAY)
    gw_principal = await env.store.authenticate(gw_token)
    await env.store.heartbeat(
        gw_principal,
        {
            protocol.FIELD_URL: "http://gw1:8721",
            protocol.FIELD_MODELS: [
                {
                    protocol.MODEL_NAME: "model-local",
                    protocol.MODEL_KIND: protocol.MODEL_KIND_LLAMACPP,
                    protocol.MODEL_REMOTE: False,
                },
                {
                    protocol.MODEL_NAME: "model-remote",
                    protocol.MODEL_KIND: protocol.MODEL_KIND_OPENAI,
                    protocol.MODEL_REMOTE: True,
                },
            ],
        },
    )
    exec_principal = await env.store.authenticate(env.executor_token)
    await env.store.heartbeat(
        exec_principal,
        {
            protocol.FIELD_MODELS: [
                {
                    protocol.MODEL_NAME: "cli-one",
                    protocol.MODEL_KIND: protocol.MODEL_KIND_EXTERNAL,
                    protocol.MODEL_REMOTE: True,
                }
            ]
        },
    )
    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)
    catalog = ModelCatalog(hub)

    assert await catalog.names(MODELS_LOCAL) == ["model-local"]
    assert await catalog.names(MODELS_REMOTE) == ["model-remote"]
    assert await catalog.names(MODELS_ANY) == ["model-local", "model-remote"]
    assert await catalog.names(MODELS_EXTERNAL) == ["cli-one"]
