from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.executor.silence_relay import MAIN_DEMAND_FIELD, SilenceRelay
from sa_home_devlab.hub.store import HubStore, Principal
from sa_home_devlab.silence import SilenceService

CLIENT = "claude-laptop"
EXECUTOR = "worker-node"
GATEWAY = "gpu-gateway"
MODEL = "test-model"
PROJECT = "demo"
TASK = "# цель\nсделать"
MINUTES = 45
LOOPBACK = "127.0.0.1"
FIXED_NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
MANUAL_UNTIL = "2026-12-10T18:30:00+00:00"
HUB_SILENCE_PATH = protocol.HTTP_API_PREFIX + "silence"
STRATA_SILENCE_PATH = "/v1/silence"
STRATA_STATUS_PATH = "/v1/switch/status"

S = protocol


def _fixed_clock():
    return FIXED_NOW


class MovableClock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


@dataclass
class StrataSwitch:
    url: str
    bodies: list = field(default_factory=list)
    status: dict = field(default_factory=dict)


def _silence_action():
    return protocol.ACTION_SILENCE


async def _bearer_headers(store, name, role):
    token = await store.issue_token(name, role)
    return {"Authorization": f"Bearer {token}"}


class HubServiceStub:
    def __init__(self, store):
        from sa_home_devlab.hub.service import HubService

        class FakeNodes:
            async def addresses(self):
                return {}

        self._service = HubService(store, FakeNodes())

    async def run_command(self, action, args):
        return await self._service.run_command(action, args)


def build_hub(store, nodes, silence=None):
    from sa_home_devlab.hub.app import build_hub_app

    return build_hub_app(store, nodes, silence=silence)


@pytest.fixture
def hub_dir(tmp_path):
    return tmp_path


@pytest.fixture
async def store(hub_dir):
    hub_store = HubStore(hub_dir)
    await hub_store.open()
    await hub_store.queue.projects.add_project(PROJECT)
    yield hub_store
    await hub_store.close()


@pytest.fixture
def nodes():
    class FakeNodes:
        async def addresses(self):
            return {name: frozenset({LOOPBACK}) for name in (CLIENT, EXECUTOR, GATEWAY)}

    return FakeNodes()


@pytest.fixture
async def client_headers(store):
    return await _bearer_headers(store, CLIENT, S.ROLE_CLIENT)


@pytest.fixture
async def executor_headers(store):
    return await _bearer_headers(store, EXECUTOR, S.ROLE_EXECUTOR)


@pytest.fixture
async def local_model_job(store, queued_job):
    await store.heartbeat(
        Principal(GATEWAY, S.ROLE_GATEWAY),
        {
            S.FIELD_MODELS: [{S.MODEL_NAME: MODEL, S.MODEL_REMOTE: False}],
            S.FIELD_URL: LOOPBACK,
        },
    )
    return queued_job


@pytest.fixture
async def queued_job(store):
    return await store.queue.submit(CLIENT, PROJECT, MODEL, TASK)


@pytest.fixture
async def strata():
    switch = StrataSwitch(url="", status={S.FIELD_SILENCE: None})

    async def silence_handler(request):
        body = await request.json()
        switch.bodies.append(body)
        switch.status[S.FIELD_SILENCE] = body[S.FIELD_SILENCE]
        return web.json_response({"ok": True})

    async def status_handler(request):
        return web.json_response(switch.status)

    app = web.Application()
    app.router.add_post(STRATA_SILENCE_PATH, silence_handler)
    app.router.add_get(STRATA_STATUS_PATH, status_handler)
    server = TestServer(app)
    await server.start_server()
    try:
        switch.url = f"http://{server.host}:{server.port}"
        yield switch
    finally:
        await server.close()


async def test_silence_survives_store_reopen(hub_dir):
    hub_store = HubStore(hub_dir)
    await hub_store.open()
    service = SilenceService(hub_store, clock=_fixed_clock)
    try:
        state = await service.start(MINUTES, set_by=EXECUTOR)
    finally:
        await hub_store.close()

    reopened = HubStore(hub_dir)
    await reopened.open()
    try:
        loaded = await SilenceService(reopened, clock=_fixed_clock).load()
    finally:
        await reopened.close()

    assert loaded == state
    assert loaded.until == FIXED_NOW + timedelta(minutes=MINUTES)
    assert loaded.set_by == EXECUTOR


async def test_silence_action_sets_for_minutes(store):
    reply = await HubServiceStub(store).run_command(_silence_action(), {"minutes": MINUTES})
    until = datetime.fromisoformat(reply["silence"]["until"])
    assert timedelta(minutes=MINUTES - 1) < until - datetime.now(tz=UTC) <= timedelta(minutes=MINUTES)


async def test_silence_action_without_deadline_keeps_silence_open(store):
    reply = await HubServiceStub(store).run_command(_silence_action(), {"minutes": None})
    assert reply["silence"] == {S.FIELD_SILENCE_UNTIL: None}


async def test_silence_action_off_reports_no_silence(store):
    service = HubServiceStub(store)
    await service.run_command(_silence_action(), {"minutes": MINUTES})
    reply = await service.run_command(_silence_action(), {"off": True})
    assert reply["silence"] is None


async def test_silence_http_post_then_get_as_client(store, nodes, client_headers):
    app = build_hub(store, nodes)
    async with TestClient(TestServer(app)) as client:
        started = await client.post(HUB_SILENCE_PATH, json={"minutes": MINUTES}, headers=client_headers)
        assert started.status == 200
        until = (await started.json())["silence"]["until"]

        shown = await client.get(HUB_SILENCE_PATH, headers=client_headers)
        assert shown.status == 200
        assert (await shown.json())["silence"]["until"] == until


async def test_silence_http_get_without_silence_is_null(store, nodes, client_headers):
    app = build_hub(store, nodes)
    async with TestClient(TestServer(app)) as client:
        shown = await client.get(HUB_SILENCE_PATH, headers=client_headers)
        assert shown.status == 200
        assert (await shown.json())[S.FIELD_SILENCE] is None


async def test_silence_http_post_without_deadline_keeps_silence_open(store, nodes, client_headers):
    app = build_hub(store, nodes)
    async with TestClient(TestServer(app)) as client:
        started = await client.post(HUB_SILENCE_PATH, json={"minutes": None}, headers=client_headers)
        assert started.status == 200
        assert (await started.json())[S.FIELD_SILENCE] == {S.FIELD_SILENCE_UNTIL: None}


async def test_silence_http_post_off_reports_no_silence(store, nodes, client_headers):
    app = build_hub(store, nodes)
    async with TestClient(TestServer(app)) as client:
        await client.post(HUB_SILENCE_PATH, json={"minutes": MINUTES}, headers=client_headers)
        stopped = await client.post(HUB_SILENCE_PATH, json={"off": True}, headers=client_headers)
        assert stopped.status == 200
        assert (await stopped.json())[S.FIELD_SILENCE] is None


@pytest.mark.parametrize(
    ("method", "role", "expected"),
    [
        ("get", None, 401),
        ("post", None, 401),
        ("get", S.ROLE_EXECUTOR, 403),
        ("post", S.ROLE_EXECUTOR, 403),
    ],
)
async def test_silence_http_refuses_missing_token_and_executor(
    store, nodes, executor_headers, method, role, expected
):
    headers = {}
    if role is not None:
        headers = executor_headers
    app = build_hub(store, nodes)
    async with TestClient(TestServer(app)) as client:
        if method == "get":
            response = await client.get(HUB_SILENCE_PATH, headers=headers)
        else:
            response = await client.post(HUB_SILENCE_PATH, json={"minutes": MINUTES}, headers=headers)
        assert response.status == expected


@pytest.mark.parametrize("minutes", [MINUTES, None])
async def test_claim_gives_no_job_for_local_model_while_silence_active(
    store, nodes, local_model_job, executor_headers, client_headers, minutes
):
    app = build_hub(store, nodes, silence=SilenceService(store, clock=_fixed_clock))
    async with TestClient(TestServer(app)) as client:
        started = await client.post(HUB_SILENCE_PATH, json={"minutes": minutes}, headers=client_headers)
        assert started.status == 200
        claimed = await client.post(
            S.HTTP_CLAIM_PATH, json={S.FIELD_MODELS: [MODEL]}, headers=executor_headers
        )
        assert claimed.status == 200
        assert (await claimed.json())[S.FIELD_JOB] is None


async def test_expired_silence_gives_job_to_local_model(
    store, nodes, local_model_job, executor_headers, client_headers
):
    clock = MovableClock(FIXED_NOW)
    app = build_hub(store, nodes, silence=SilenceService(store, clock=clock))
    async with TestClient(TestServer(app)) as client:
        started = await client.post(HUB_SILENCE_PATH, json={"minutes": MINUTES}, headers=client_headers)
        assert started.status == 200
        clock.now += timedelta(minutes=MINUTES + 1)
        claimed = await client.post(
            S.HTTP_CLAIM_PATH, json={S.FIELD_MODELS: [MODEL]}, headers=executor_headers
        )
        assert claimed.status == 200
        assert (await claimed.json())[S.FIELD_JOB]["id"] == local_model_job.id


async def test_relay_push_forwards_silence_to_strata(strata):
    relay = SilenceRelay(strata.url)
    try:
        await relay.push({S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: FIXED_NOW.isoformat()}})
    finally:
        await relay.close()
    assert strata.bodies == [{S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: FIXED_NOW.isoformat()}}]


async def test_relay_push_forwards_silence_without_deadline(strata):
    relay = SilenceRelay(strata.url)
    try:
        await relay.push({S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: None}})
    finally:
        await relay.close()
    assert strata.bodies == [{S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: None}}]


async def test_relay_push_null_after_own_silence_clears_it(strata):
    relay = SilenceRelay(strata.url)
    try:
        await relay.push({S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: FIXED_NOW.isoformat()}})
        await relay.push({S.FIELD_SILENCE: None})
    finally:
        await relay.close()
    assert strata.bodies[1] == {S.FIELD_SILENCE: None}


async def test_relay_push_null_without_own_silence_keeps_manual_strata_silence(strata):
    strata.status = {S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: MANUAL_UNTIL}}
    relay = SilenceRelay(strata.url)
    try:
        await relay.push({S.FIELD_SILENCE: None, S.FIELD_LOCAL_DEMAND: True})
    finally:
        await relay.close()
    assert strata.bodies == [
        {
            S.FIELD_SILENCE: {S.FIELD_SILENCE_UNTIL: MANUAL_UNTIL},
            MAIN_DEMAND_FIELD: True,
        }
    ]


async def test_relay_push_repeated_null_keeps_manual_strata_silence(strata):
    manual = {S.FIELD_SILENCE_UNTIL: MANUAL_UNTIL}
    strata.status = {S.FIELD_SILENCE: manual}
    relay = SilenceRelay(strata.url)
    try:
        await relay.push({S.FIELD_SILENCE: None})
        await relay.push({S.FIELD_SILENCE: None})
    finally:
        await relay.close()
    assert [body[S.FIELD_SILENCE] for body in strata.bodies] == [manual, manual]
