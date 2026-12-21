from __future__ import annotations

import logging

from sa_home_node.proto.wire import ProtoError, ServiceUnavailableError

from sa_home_devlab.hub.nodes import SwarmNodes


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


async def test_swarm_nodes_keeps_own_address_on_service_unavailable(caplog):
    async def broken_state():
        raise ServiceUnavailableError("нет соединения")

    nodes = SwarmNodes(broken_state, "hub", "127.0.0.1")
    with caplog.at_level(logging.WARNING):
        addresses = await nodes.addresses()
    assert addresses == {"hub": frozenset({"127.0.0.1"})}
    assert any("ServiceUnavailableError" in rec.message for rec in caplog.records)


async def test_swarm_nodes_keeps_cached_peers_on_service_unavailable_and_proto_error(caplog):
    clock = _Clock()
    calls = 0

    async def flaky_state():
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"peers": [{"id": "peer-a", "endpoint": "tcp://10.0.0.2:8000"}]}
        if calls == 2:
            raise ServiceUnavailableError("сокет недоступен")
        raise ProtoError("bad_response", "сбой протокола")

    async def fake_resolve(host: str) -> frozenset[str]:
        return frozenset({host})

    nodes = SwarmNodes(flaky_state, "hub", "127.0.0.1", clock=clock, resolve=fake_resolve, ttl_s=10.0)
    expected = {"hub": frozenset({"127.0.0.1"}), "peer-a": frozenset({"10.0.0.2"})}
    assert await nodes.addresses() == expected

    clock.now = 11.0
    with caplog.at_level(logging.WARNING):
        assert await nodes.addresses() == expected
    assert any("ServiceUnavailableError" in rec.message for rec in caplog.records)

    clock.now = 22.0
    with caplog.at_level(logging.WARNING):
        assert await nodes.addresses() == expected
    assert any("ProtoError" in rec.message for rec in caplog.records)
