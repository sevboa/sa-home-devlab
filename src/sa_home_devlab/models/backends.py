from __future__ import annotations

import abc
from typing import Any

import aiohttp

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabModelConfig

UPSTREAM_CONNECT_S = 15
BEARER = "Bearer "
FALLBACK_FIELDS = frozenset({"models", "route"})


class ModelUnavailableError(Exception):
    pass


class ModelBackend(abc.ABC):
    def __init__(self, name: str, spec: DevlabModelConfig) -> None:
        self.name = name
        self.spec = spec

    @abc.abstractmethod
    async def chat(self, payload: dict[str, Any]) -> aiohttp.ClientResponse: ...

    def loaded(self) -> bool | None:
        return None

    def finished(self) -> None:
        return None

    async def close(self) -> None:
        return None

    async def provider_quota(self) -> tuple[int, int] | None:
        return None


class HttpBackend(ModelBackend):
    def __init__(self, name: str, spec: DevlabModelConfig) -> None:
        super().__init__(name, spec)
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(
                total=None, sock_connect=UPSTREAM_CONNECT_S, sock_read=spec.read_timeout_s
            )
        )

    async def _post(
        self, url: str, payload: dict[str, Any], headers: dict[str, str], proxy: str | None = None
    ) -> aiohttp.ClientResponse:
        return await self._session.post(url, json=payload, headers=headers, proxy=proxy)

    async def close(self) -> None:
        await self._session.close()


class OpenAiBackend(HttpBackend):
    async def chat(self, payload: dict[str, Any]) -> aiohttp.ClientResponse:
        headers = {"Content-Type": "application/json"}
        if self.spec.api_key:
            headers["Authorization"] = BEARER + self.spec.api_key
        url = self.spec.base_url.rstrip("/") + "/chat/completions"
        body = {
            **self.spec.params,
            **{k: v for k, v in payload.items() if k not in FALLBACK_FIELDS},
            **self.spec.override,
        }
        if self.spec.report_cost:
            body["usage"] = {"include": True}
        return await self._post(
            url, {**body, "model": self.spec.model}, headers, self.spec.proxy or None
        )

    async def provider_quota(self) -> tuple[int, int] | None:
        if not self.spec.api_key:
            return None
        url = self.spec.base_url.rstrip("/") + "/key"
        headers = {"Authorization": BEARER + self.spec.api_key}
        timeout = aiohttp.ClientTimeout(total=10)
        try:
            async with self._session.get(
                url, headers=headers, timeout=timeout, proxy=self.spec.proxy or None
            ) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
        except (aiohttp.ClientError, TimeoutError, ValueError):
            return None
        try:
            free = data["data"]["free_model_daily_requests"]
            remaining = int(free["remaining"])
            limit = int(free["limit"])
            return remaining, limit
        except (KeyError, TypeError, ValueError):
            return None


BACKENDS: dict[str, type[ModelBackend]] = {protocol.MODEL_KIND_OPENAI: OpenAiBackend}


def build_backend(
    name: str,
    spec: DevlabModelConfig,
    cfg: Any = None,
    control: Any = None,
) -> ModelBackend:
    return BACKENDS[spec.kind](name, spec)
