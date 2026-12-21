from __future__ import annotations

from sa_home_node.process import run

ADDRESS_TIMEOUT_S = 60.0


async def resolve_bind_address(bind_host: str, address_command: list[str]) -> str:
    if bind_host:
        return bind_host
    if not address_command:
        raise RuntimeError("bind_host пуст и address_command не задан")
    try:
        result = await run(address_command, timeout=ADDRESS_TIMEOUT_S)
    except (OSError, TimeoutError) as exc:
        raise RuntimeError(f"команда адреса не удалась: {exc}") from exc
    if result.returncode != 0:
        raise RuntimeError(f"команда адреса вернула код {result.returncode}")
    for line in result.stdout_text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped.split()[0]
    raise RuntimeError("команда адреса не дала непустого вывода")
