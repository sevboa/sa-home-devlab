from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import aiohttp

from sa_home_devlab import protocol
from sa_home_devlab.hub.queue import Job, Message
from sa_home_devlab.hubhttp import HubHttp


class ExecutorHub(HubHttp):
    def __init__(self, hub_url: str, token: str) -> None:
        self._url = hub_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {token}"}
        self._session: aiohttp.ClientSession | None = None

    def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        return self._session

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        session = self._get_session()
        async with session.post(
            self._url + path, json=body, headers=self._headers
        ) as resp:
            return await resp.json(content_type=None)

    async def heartbeat(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self._post(protocol.HTTP_HEARTBEAT_PATH, body)

    async def claim(
        self, kinds: list[str], models: Sequence[str] = (), busy_bases: Sequence[str] = ()
    ) -> Job | None:
        body: dict[str, Any] = {protocol.FIELD_MODELS: list(models), protocol.FIELD_KINDS: kinds}
        if busy_bases:
            body[protocol.FIELD_BUSY_BASES] = list(busy_bases)
        data = await self._post(protocol.HTTP_CLAIM_PATH, body)
        job_data = data.get(protocol.FIELD_JOB)
        return Job(**job_data) if job_data else None

    async def catalog(self) -> list[dict[str, Any]]:
        data = await self._post(protocol.HTTP_CATALOG_PATH, {})
        return data[protocol.FIELD_MODELS]

    async def post(self, job_id: str, kind: str, payload: dict[str, Any]) -> str:
        data = await self._post(
            protocol.HTTP_POST_PATH,
            {
                protocol.FIELD_JOB_ID: job_id,
                protocol.FIELD_KIND: kind,
                protocol.FIELD_PAYLOAD: payload,
            },
        )
        return str(data.get(protocol.FIELD_KIND, kind))

    async def poll(self, since: int) -> tuple[list[Message], int]:
        data = await self._post(protocol.HTTP_POLL_PATH, {protocol.FIELD_SINCE: since})
        messages = [Message(**msg) for msg in data[protocol.FIELD_MESSAGES]]
        return messages, data[protocol.FIELD_CURSOR]
