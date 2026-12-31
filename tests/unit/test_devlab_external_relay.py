from __future__ import annotations

import asyncio
import os
import signal
import sys
from pathlib import Path

import pytest

from sa_home_devlab.executor import external_relay


@pytest.mark.parametrize("exit_code", [0, 7])
async def test_relay_propagates_child_exit_code_and_stdio(tmp_path: Path, exit_code: int) -> None:
    sock = tmp_path / "proxy.sock"
    env = os.environ.copy()
    env["DEVLAB_PROXY_SOCKET"] = str(sock)
    env["DEVLAB_CLI_BIN"] = sys.executable

    child_code = (
        "import sys; "
        "data = sys.stdin.read(); "
        "sys.stdout.write('out:' + data); sys.stdout.flush(); "
        "sys.stderr.write('err'); sys.stderr.flush(); "
        f"sys.exit({exit_code})"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        external_relay.__file__,
        "-c",
        child_code,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(b"ping"), timeout=10)
    assert proc.returncode == exit_code
    assert stdout == b"out:ping"
    assert stderr == b"err"


async def test_relay_forwards_bytes_both_ways(tmp_path: Path) -> None:
    sock = tmp_path / "proxy.sock"

    async def handle_unix(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            incoming = await reader.read(1024)
            writer.write(b"from-proxy:" + incoming)
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    server = await asyncio.start_unix_server(handle_unix, path=str(sock))
    env = os.environ.copy()
    env["DEVLAB_PROXY_SOCKET"] = str(sock)
    env["DEVLAB_CLI_BIN"] = sys.executable

    child_code = (
        "import os, socket, sys\n"
        "from urllib.parse import urlparse\n"
        "u = urlparse(os.environ['HTTPS_PROXY'])\n"
        "assert u.hostname == '127.0.0.1'\n"
        "with socket.create_connection((u.hostname, u.port), timeout=5) as s:\n"
        "    s.sendall(b'from-child')\n"
        "    s.shutdown(socket.SHUT_WR)\n"
        "    chunks = []\n"
        "    while True:\n"
        "        chunk = s.recv(1024)\n"
        "        if not chunk:\n"
        "            break\n"
        "        chunks.append(chunk)\n"
        "sys.stdout.buffer.write(b''.join(chunks))\n"
        "sys.stdout.buffer.flush()\n"
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            external_relay.__file__,
            "-c",
            child_code,
            env=env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
        assert proc.returncode == 0, stderr.decode()
        assert stdout == b"from-proxy:from-child"
    finally:
        server.close()
        await server.wait_closed()


async def test_relay_forwards_sigterm_to_child(tmp_path: Path) -> None:
    sock = tmp_path / "proxy.sock"
    env = os.environ.copy()
    env["DEVLAB_PROXY_SOCKET"] = str(sock)
    env["DEVLAB_CLI_BIN"] = sys.executable

    child_code = (
        "import signal, sys, time\n"
        "def on_term(signum, frame):\n"
        "    sys.stdout.write('got-sigterm\\n')\n"
        "    sys.stdout.flush()\n"
        "    sys.exit(42)\n"
        "signal.signal(signal.SIGTERM, on_term)\n"
        "sys.stdout.write('ready\\n')\n"
        "sys.stdout.flush()\n"
        "time.sleep(30)\n"
    )
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        external_relay.__file__,
        "-c",
        child_code,
        env=env,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    assert proc.stdout is not None
    ready = await asyncio.wait_for(proc.stdout.readline(), timeout=10)
    assert ready == b"ready\n"
    proc.send_signal(signal.SIGTERM)
    rest, stderr = await asyncio.wait_for(proc.communicate(), timeout=10)
    assert proc.returncode == 42, stderr.decode()
    assert rest == b"got-sigterm\n"
