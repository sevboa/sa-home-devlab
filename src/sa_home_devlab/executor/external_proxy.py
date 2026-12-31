from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import os
import socket
from collections.abc import Awaitable, Callable, Iterable, Sequence
from pathlib import Path

log = logging.getLogger(__name__)

ALLOWED_PORT = 443
DEFAULT_MAX_HEADER_BYTES = 8192
DEFAULT_HEADER_TIMEOUT_S = 10.0
DEFAULT_CONNECT_TIMEOUT_S = 10.0
DEFAULT_MAX_CONNECTIONS = 64
PROXY_DIR_MODE = 0o711
CHUNK_BYTES = 65536
CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")

Resolver = Callable[[str, int], Awaitable[Sequence[str]]]


class _ProxyReject(Exception):
    def __init__(self, status: int, reason: str, host: str = "-", port: int | str = "-") -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.host = host
        self.port = port


def is_global_ip(ip_text: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv4Address) and addr in CGNAT_NETWORK:
        return False
    return (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    )


async def default_resolver(host: str, port: int) -> list[str]:
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return [str(info[4][0]) for info in infos if isinstance(info[4], tuple)]


async def _read_header(
    reader: asyncio.StreamReader,
    max_bytes: int,
    timeout_s: float,
) -> tuple[bytes, bytes]:
    buf = bytearray()
    try:
        async with asyncio.timeout(timeout_s):
            while True:
                idx = buf.find(b"\r\n\r\n")
                if idx >= 0:
                    if idx > max_bytes:
                        raise _ProxyReject(431, "header_too_large")
                    return bytes(buf[:idx]), bytes(buf[idx + 4 :])
                if len(buf) > max_bytes:
                    raise _ProxyReject(431, "header_too_large")
                chunk = await reader.read(min(4096, max_bytes - len(buf) + 4))
                if not chunk:
                    raise _ProxyReject(400, "unexpected_eof")
                buf.extend(chunk)
    except TimeoutError as exc:
        raise _ProxyReject(408, "header_timeout") from exc


def _parse_connect_request(header: bytes) -> tuple[str, int]:
    first_line_bytes = header.split(b"\r\n", 1)[0]
    try:
        first_line = first_line_bytes.decode("ascii")
    except UnicodeDecodeError as exc:
        raise _ProxyReject(400, "invalid_request_line") from exc
    parts = first_line.split(" ")
    if len(parts) != 3 or parts[2] not in ("HTTP/1.0", "HTTP/1.1"):
        raise _ProxyReject(400, "invalid_request_line")
    method, target, _ = parts
    host, port = _parse_target(target)
    if method != "CONNECT":
        raise _ProxyReject(405, "method_not_allowed", host, port)
    return host, port


def _parse_target(target: str) -> tuple[str, int]:
    if not target:
        raise _ProxyReject(400, "invalid_target")
    if target.startswith("["):
        host, sep, port_str = target[1:].partition("]:")
        if not sep:
            raise _ProxyReject(400, "invalid_target")
    else:
        if ":" not in target:
            raise _ProxyReject(400, "missing_port", target.lower().rstrip("."))
        host, port_str = target.rsplit(":", 1)
    host = host.lower().rstrip(".")
    if not host or not port_str.isdigit():
        raise _ProxyReject(400, "invalid_target", host or "-")
    port = int(port_str)
    if port < 1 or port > 65535:
        raise _ProxyReject(400, "invalid_port", host, port)
    return host, port


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await reader.read(CHUNK_BYTES)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (OSError, ConnectionError):
        pass


class ExternalConnectProxy:
    def __init__(
        self,
        socket_path: str | Path,
        allow_hosts: Iterable[str],
        *,
        resolver: Resolver = default_resolver,
        max_header_bytes: int = DEFAULT_MAX_HEADER_BYTES,
        header_timeout_s: float = DEFAULT_HEADER_TIMEOUT_S,
        connect_timeout_s: float = DEFAULT_CONNECT_TIMEOUT_S,
        max_connections: int = DEFAULT_MAX_CONNECTIONS,
        socket_mode: int = 0o666,
        dir_mode: int = PROXY_DIR_MODE,
    ) -> None:
        self._socket_path = Path(socket_path)
        self._allow_hosts = frozenset(
            host.strip().lower().rstrip(".") for host in allow_hosts if host.strip()
        )
        self._resolver = resolver
        self._max_header_bytes = max_header_bytes
        self._header_timeout_s = header_timeout_s
        self._connect_timeout_s = connect_timeout_s
        self._max_connections = max_connections
        self._socket_mode = socket_mode
        self._dir_mode = dir_mode
        self._server: asyncio.Server | None = None
        self._active_connections = 0
        self._tasks: set[asyncio.Task[None]] = set()

    @property
    def socket_path(self) -> Path:
        return self._socket_path

    async def start(self) -> None:
        if self._server is not None:
            return
        self._socket_path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self._socket_path.parent, self._dir_mode)
        self._socket_path.unlink(missing_ok=True)
        self._server = await asyncio.start_unix_server(
            self._on_client,
            path=str(self._socket_path),
        )
        os.chmod(self._socket_path, self._socket_mode)

    async def aclose(self) -> None:
        if self._server is not None:
            self._server.close()
            with contextlib.suppress(OSError):
                await self._server.wait_closed()
            self._server = None
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        self._socket_path.unlink(missing_ok=True)

    async def __aenter__(self) -> ExternalConnectProxy:
        await self.start()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    def _on_client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(self._handle_client(reader, writer))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle_client(
        self,
        client_reader: asyncio.StreamReader,
        client_writer: asyncio.StreamWriter,
    ) -> None:
        if self._active_connections >= self._max_connections:
            log.warning("Прокси отклонил запрос (too_many_connections): -:-")
            await self._send_error_and_close(client_writer, 503)
            return

        self._active_connections += 1
        remote_writer: asyncio.StreamWriter | None = None
        try:
            header, leftover = await _read_header(
                client_reader, self._max_header_bytes, self._header_timeout_s
            )
            host, port = _parse_connect_request(header)
            if port != ALLOWED_PORT:
                raise _ProxyReject(403, "port_not_allowed", host, port)
            if host not in self._allow_hosts:
                raise _ProxyReject(403, "host_not_allowed", host, port)

            resolved = await self._resolve_verified(host, port)
            remote_reader, remote_writer = await self._connect_verified(host, port, resolved)

            client_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await client_writer.drain()
            if leftover:
                remote_writer.write(leftover)
                await remote_writer.drain()

            await asyncio.gather(
                _pipe(client_reader, remote_writer),
                _pipe(remote_reader, client_writer),
            )
        except _ProxyReject as exc:
            log.warning("Прокси отклонил запрос (%s): %s:%s", exc.reason, exc.host, exc.port)
            await self._send_error_and_close(client_writer, exc.status)
        except (OSError, ConnectionError):
            pass
        finally:
            self._active_connections -= 1
            for writer in (remote_writer, client_writer):
                if writer is not None and not writer.is_closing():
                    writer.close()
                    with contextlib.suppress(OSError, ConnectionError):
                        await writer.wait_closed()

    async def _resolve_verified(self, host: str, port: int) -> list[str]:
        try:
            async with asyncio.timeout(self._connect_timeout_s):
                ips = list(dict.fromkeys(await self._resolver(host, port)))
        except TimeoutError as exc:
            raise _ProxyReject(504, "resolve_timeout", host, port) from exc
        except OSError as exc:
            raise _ProxyReject(502, "resolve_failed", host, port) from exc
        if not ips:
            raise _ProxyReject(502, "empty_resolve", host, port)
        for ip_text in ips:
            if not is_global_ip(ip_text):
                raise _ProxyReject(403, "non_global_ip", host, port)
        return ips

    async def _connect_verified(
        self, host: str, port: int, ips: Sequence[str]
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
        last_error: Exception | None = None
        for ip_text in ips:
            try:
                async with asyncio.timeout(self._connect_timeout_s):
                    return await asyncio.open_connection(ip_text, port)
            except (TimeoutError, OSError) as exc:
                last_error = exc
        if isinstance(last_error, TimeoutError):
            raise _ProxyReject(504, "connect_timeout", host, port)
        raise _ProxyReject(502, "connect_failed", host, port)

    @staticmethod
    async def _send_error_and_close(writer: asyncio.StreamWriter, status: int) -> None:
        if writer.is_closing():
            return
        with contextlib.suppress(OSError, ConnectionError):
            writer.write(f"HTTP/1.1 {status} Rejected\r\nConnection: close\r\n\r\n".encode("ascii"))
            await writer.drain()
