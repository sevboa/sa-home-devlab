from __future__ import annotations

import asyncio
from dataclasses import dataclass


@dataclass(frozen=True)
class ProcessResult:
    returncode: int
    stdout_text: str
    stderr_text: str


async def run(
    argv: list[str],
    timeout: float = 60.0,
    env: dict[str, str] | None = None,
) -> ProcessResult:
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=env,
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise
    return ProcessResult(
        returncode=proc.returncode or 0,
        stdout_text=stdout.decode(errors="replace"),
        stderr_text=stderr.decode(errors="replace"),
    )
