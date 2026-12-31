from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from sa_home_devlab.executor.external_proxy import ExternalConnectProxy


async def _send_raw(socket_path: Path, payload: bytes) -> bytes:
    reader, writer = await asyncio.open_unix_connection(str(socket_path))
    try:
        writer.write(payload)
        await writer.drain()
        return await reader.read(4096)
    finally:
        writer.close()
        await writer.wait_closed()


async def test_proxy_removes_stale_socket_and_tunnels_allowed_host(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sock = tmp_path / "proxy.sock"
    sock.write_text("stale", encoding="utf-8")

    async def handle_echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            data = await reader.read(1024)
            writer.write(b"echo:" + data)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    echo_server = await asyncio.start_server(handle_echo, host="127.0.0.1", port=0)
    echo_port = echo_server.sockets[0].getsockname()[1]

    real_open_connection = asyncio.open_connection
    connected_targets: list[tuple[str, int]] = []

    async def fake_open_connection(host: str, port: int, **kwargs):
        connected_targets.append((host, port))
        return await real_open_connection("127.0.0.1", echo_port, **kwargs)

    monkeypatch.setattr(asyncio, "open_connection", fake_open_connection)

    async def fake_resolver(host: str, port: int) -> list[str]:
        assert host == "example.com"
        assert port == 443
        return ["93.184.216.34"]

    async with ExternalConnectProxy(sock, ["example.com"], resolver=fake_resolver):
        reader, writer = await asyncio.open_unix_connection(str(sock))
        try:
            writer.write(b"CONNECT example.com:443 HTTP/1.1\r\nHost: example.com:443\r\n\r\n")
            await writer.drain()
            status_line = await reader.readuntil(b"\r\n\r\n")
            assert status_line.startswith(b"HTTP/1.1 200 ")
            writer.write(b"ping")
            await writer.drain()
            assert await reader.read(1024) == b"echo:ping"
        finally:
            writer.close()
            await writer.wait_closed()

    echo_server.close()
    await echo_server.wait_closed()
    assert connected_targets == [("93.184.216.34", 443)]
    assert not sock.exists()


@pytest.mark.parametrize(
    ("request_bytes", "resolved_ips", "expected_status", "log_fragment"),
    [
        (
            b"CONNECT other.example.net:443 HTTP/1.1\r\nSecret: top-secret\r\n\r\n",
            ["93.184.216.34"],
            b"403",
            "other.example.net:443",
        ),
        (
            b"CONNECT sub.example.com:443 HTTP/1.1\r\n\r\n",
            ["93.184.216.34"],
            b"403",
            "sub.example.com:443",
        ),
        (
            b"CONNECT example.com:8443 HTTP/1.1\r\n\r\n",
            ["93.184.216.34"],
            b"403",
            "example.com:8443",
        ),
        (
            b"GET example.com:443 HTTP/1.1\r\n\r\n",
            ["93.184.216.34"],
            b"405",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
            ["127.0.0.1"],
            b"403",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
            ["10.0.0.1"],
            b"403",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
            ["192.168.1.5"],
            b"403",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
            ["169.254.10.1"],
            b"403",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
            ["100.64.0.1"],
            b"403",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\n\r\n",
            ["93.184.216.34", "172.16.0.1"],
            b"403",
            "example.com:443",
        ),
        (
            b"CONNECT example.com:443 HTTP/1.1\r\nX-Pad: " + b"a" * 300 + b"\r\n\r\n",
            ["93.184.216.34"],
            b"431",
            "-:-",
        ),
    ],
)
async def test_proxy_rejects_disallowed_requests_and_logs_without_headers(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    request_bytes: bytes,
    resolved_ips: list[str],
    expected_status: bytes,
    log_fragment: str,
) -> None:
    sock = tmp_path / "proxy.sock"

    async def fake_resolver(host: str, port: int) -> list[str]:
        return resolved_ips

    async with ExternalConnectProxy(
        sock,
        ["example.com"],
        resolver=fake_resolver,
        max_header_bytes=128,
    ):
        with caplog.at_level("WARNING"):
            response = await _send_raw(sock, request_bytes)

    assert response.startswith(b"HTTP/1.1 " + expected_status)
    assert log_fragment in caplog.text
    assert "top-secret" not in caplog.text


async def test_proxy_sets_dir_mode_0o711_without_changing_work_dir(tmp_path: Path) -> None:
    work_dir = tmp_path / "exec"
    work_dir.mkdir(mode=0o700)
    work_dir.chmod(0o700)
    sock = work_dir / "proxy" / "external.sock"

    async with ExternalConnectProxy(sock, ["example.com"]):
        assert sock.parent.stat().st_mode & 0o777 == 0o711
        assert work_dir.stat().st_mode & 0o777 == 0o700
