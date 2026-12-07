from __future__ import annotations

import logging
from typing import Any

import aiohttp

from sa_home_devlab import protocol

log = logging.getLogger(__name__)

HUB_TIMEOUT = aiohttp.ClientTimeout(total=15)


class HubHttp:
    def __init__(
        self, hub_url: str, token: str, session: aiohttp.ClientSession | None = None
    ) -> None:
        self._url = hub_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._session = session or aiohttp.ClientSession(timeout=HUB_TIMEOUT)

    @property
    def url(self) -> str:
        return self._url

    async def close(self) -> None:
        await self._session.close()

    async def heartbeat(self, body: dict[str, Any]) -> dict[str, Any] | None:
        try:
            async with self._session.post(
                self._url + protocol.HTTP_HEARTBEAT_PATH, json=body, headers=self._headers
            ) as resp:
                if resp.status != 200:
                    log.warning("Heartbeat \u0432 \u0445\u0430\u0431 \u043e\u0442\u0432\u0435\u0440\u0433\u043d\u0443\u0442: HTTP %d", resp.status)
                    return None
                return await resp.json()
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("Heartbeat \u0432 \u0445\u0430\u0431 \u043d\u0435 \u043f\u0440\u043e\u0448\u0451\u043b: %s", type(exc).__name__)
            return None
