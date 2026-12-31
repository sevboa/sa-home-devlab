from __future__ import annotations

import asyncio
import contextlib
import os
import signal
import sys
from collections.abc import Sequence

DEFAULT_PROXY_SOCKET = "/run/proxy/external.sock"
DEFAULT_CLI_BIN = "agy"
CHUNK_BYTES = 65536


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


async def _handle_client(
    tcp_reader: asyncio.StreamReader,
    tcp_writer: asyncio.StreamWriter,
    socket_path: str,
) -> None:
    unix_writer: asyncio.StreamWriter | None = None
    try:
        unix_reader, unix_writer = await asyncio.open_unix_connection(socket_path)
        await asyncio.gather(
            _pipe(tcp_reader, unix_writer),
            _pipe(unix_reader, tcp_writer),
        )
    except (OSError, ConnectionError):
        pass
    finally:
        for writer in (tcp_writer, unix_writer):
            if writer is not None and not writer.is_closing():
                writer.close()
                with contextlib.suppress(OSError, ConnectionError):
                    await writer.wait_closed()


async def run_relay(
    argv: Sequence[str],
    proxy_socket: str = DEFAULT_PROXY_SOCKET,
    cli_bin: str = DEFAULT_CLI_BIN,
) -> int:
    active_tasks: set[asyncio.Task[None]] = set()

    def _on_connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.create_task(_handle_client(reader, writer, proxy_socket))
        active_tasks.add(task)
        task.add_done_callback(active_tasks.discard)

    server = await asyncio.start_server(_on_connect, host="127.0.0.1", port=0)
    port = server.sockets[0].getsockname()[1]
    env = os.environ.copy()
    proxy_url = f"http://127.0.0.1:{port}"
    env["HTTPS_PROXY"] = proxy_url
    env["https_proxy"] = proxy_url

    loop = asyncio.get_running_loop()
    proc: asyncio.subprocess.Process | None = None

    def _forward_sigterm() -> None:
        if proc is not None and proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proc.send_signal(signal.SIGTERM)

    with contextlib.suppress(NotImplementedError):
        loop.add_signal_handler(signal.SIGTERM, _forward_sigterm)

    try:
        proc = await asyncio.create_subprocess_exec(cli_bin, *argv, env=env)
        returncode = await proc.wait()
        return 128 + (-returncode) if returncode < 0 else returncode
    finally:
        with contextlib.suppress(NotImplementedError):
            loop.remove_signal_handler(signal.SIGTERM)
        server.close()
        with contextlib.suppress(OSError):
            await server.wait_closed()
        for task in list(active_tasks):
            task.cancel()
        if active_tasks:
            await asyncio.gather(*active_tasks, return_exceptions=True)


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    proxy_socket = os.environ.get("DEVLAB_PROXY_SOCKET", DEFAULT_PROXY_SOCKET)
    cli_bin = os.environ.get("DEVLAB_CLI_BIN", DEFAULT_CLI_BIN)
    return asyncio.run(run_relay(args, proxy_socket=proxy_socket, cli_bin=cli_bin))


if __name__ == "__main__":
    raise SystemExit(main())
