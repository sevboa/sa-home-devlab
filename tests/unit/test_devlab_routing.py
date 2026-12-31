from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.executor.agent_job_setup import ModelUnavailable, check_model
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.routing import (
    MODELS_ANY,
    MODELS_EXTERNAL,
    MODELS_LOCAL,
    MODELS_REMOTE,
    CatalogEntry,
    ModelCatalog,
)
from sa_home_devlab.executor.spec import AgentSection, ProjectSpec
from sa_home_devlab.wire import Job
from tests.unit import test_devlab_executor_flow as executor_tests
from tests.unit.support.agent_fakes import StaticCatalog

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
            ],
            protocol.FIELD_LIMITS: {"cli-one": {protocol.LIMIT_QUOTA_OK: True}},
        },
    )
    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)
    catalog = ModelCatalog(hub)

    assert await catalog.names(MODELS_LOCAL) == ["model-local"]
    assert await catalog.names(MODELS_REMOTE) == ["model-remote"]
    assert await catalog.names(MODELS_ANY) == ["model-local", "model-remote"]
    assert await catalog.names(MODELS_EXTERNAL) == ["cli-one"]


@pytest.mark.parametrize(
    ("limits", "expected_names"),
    [
        (None, []),
        ({}, []),
        ({protocol.LIMIT_QUOTA_OK: False}, []),
        ({protocol.LIMIT_QUOTA_OK: True}, ["cli-one"]),
    ],
)
async def test_catalog_external_quota_and_entries_without_url(env, limits, expected_names):
    exec_principal = await env.store.authenticate(env.executor_token)
    beat = {
        protocol.FIELD_MODELS: [
            {
                protocol.MODEL_NAME: "cli-one",
                protocol.MODEL_KIND: protocol.MODEL_KIND_EXTERNAL,
                protocol.MODEL_REMOTE: True,
            }
        ]
    }
    if limits is not None:
        beat[protocol.FIELD_LIMITS] = {"cli-one": limits}
    await env.store.heartbeat(exec_principal, beat)
    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)
    catalog = ModelCatalog(hub)

    assert await catalog.names(MODELS_EXTERNAL) == expected_names
    found = await catalog.entries("cli-one")
    assert len(found) == 1
    assert found[0].kind == protocol.MODEL_KIND_EXTERNAL
    assert found[0].url == ""


async def test_check_model_skips_prompt_set_for_external():
    entry = CatalogEntry(
        name="cli-one",
        gateway="pc",
        url="",
        kind=protocol.MODEL_KIND_EXTERNAL,
        remote=True,
        prompt_set="missing-set",
    )
    job = Job(
        id="j1",
        kind=protocol.JOB_KIND_AGENT,
        project="p",
        client="c",
        model="cli-one",
        task="t",
        base_branch="base/j1",
        priority=0,
        status=protocol.STATUS_RUNNING,
        executor="pc",
        created="",
        started=None,
        finished=None,
        tokens=0,
        cost_usd=0.0,
        params={},
    )
    allowed = ProjectSpec(agent=AgentSection(allow_remote_models=True))
    assert await check_model(StaticCatalog(entry), job, allowed) == [entry]
    forbidden = ProjectSpec(agent=AgentSection(allow_remote_models=False))
    with pytest.raises(ModelUnavailable):
        await check_model(StaticCatalog(entry), job, forbidden)
