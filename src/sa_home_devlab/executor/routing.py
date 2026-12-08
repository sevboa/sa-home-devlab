from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from sa_home_devlab import protocol
from sa_home_devlab.agent.prompt import DEFAULT_STYLE
from sa_home_devlab.executor.hub import ExecutorHub

log = logging.getLogger(__name__)

CATALOG_TTL_S = 15.0
MODELS_ANY = "any"
MODELS_LOCAL = "local"
MODELS_REMOTE = "remote"
MODEL_KINDS = (MODELS_ANY, MODELS_LOCAL, MODELS_REMOTE)


def parse_context(raw: Any) -> int:
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        return 0
    try:
        return max(int(raw), 0)
    except (ValueError, OverflowError):
        return 0


def _exhausted(used: dict[str, Any]) -> bool:
    def zero(key: str) -> bool:
        value = used.get(key)
        return isinstance(value, int) and not isinstance(value, bool) and value == 0

    return any(zero(key) for key in (protocol.LIMIT_RPD_LEFT, protocol.LIMIT_PROVIDER_LEFT))


@dataclass(frozen=True)
class CatalogEntry:
    name: str
    gateway: str
    url: str
    free: bool = False
    price_in: float = 0.0
    price_out: float = 0.0
    remote: bool = True
    context: int = 0
    exhausted: bool = False

    @classmethod
    def from_hub(cls, data: dict[str, Any]) -> CatalogEntry:
        limits = data.get(protocol.FIELD_LIMITS)
        used = limits.get(data[protocol.MODEL_NAME]) if isinstance(limits, dict) else None
        return cls(
            name=data[protocol.MODEL_NAME],
            gateway=data.get(protocol.MODEL_GATEWAY, ""),
            url=data.get(protocol.MODEL_URL) or "",
            free=bool(data.get(protocol.MODEL_FREE)),
            price_in=float(data.get(protocol.MODEL_PRICE_IN) or 0),
            price_out=float(data.get(protocol.MODEL_PRICE_OUT) or 0),
            remote=bool(data.get(protocol.MODEL_REMOTE, True)),
            context=parse_context(data.get(protocol.MODEL_CONTEXT)),
            exhausted=isinstance(used, dict) and _exhausted(used),
        )

    def price(self, tokens_in: int, tokens_out: int) -> float:
        if self.free:
            return 0.0
        return (tokens_in * self.price_in + tokens_out * self.price_out) / 1_000_000


class Catalog(Protocol):
    async def names(self, kind: str = MODELS_ANY) -> list[str]: ...

    async def entries(self, model: str, fresh: bool = False) -> list[CatalogEntry]: ...


class ModelCatalog:
    def __init__(
        self,
        hub: ExecutorHub,
        ttl_s: float = CATALOG_TTL_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._hub = hub
        self._ttl_s = ttl_s
        self._clock = clock
        self._loaded_at: float | None = None
        self._cache: list[CatalogEntry] = []

    async def _all(self, fresh: bool = False) -> list[CatalogEntry]:
        now = self._clock()
        if fresh or self._loaded_at is None or now - self._loaded_at >= self._ttl_s:
            try:
                raw = await self._hub.catalog()
            except Exception as exc:
                if self._loaded_at is None:
                    raise
                log.warning("Каталог моделей не обновлён, беру прошлый: %s", exc)
                return self._cache
            self._cache = [CatalogEntry.from_hub(item) for item in raw]
            self._loaded_at = now
        return self._cache

    async def names(self, kind: str = MODELS_ANY) -> list[str]:
        all_entries = await self._all()
        if kind == MODELS_LOCAL:
            filtered = [e for e in all_entries if e.url and not e.remote and not e.exhausted]
        elif kind == MODELS_REMOTE:
            filtered = [e for e in all_entries if e.url and e.remote and not e.exhausted]
        else:
            filtered = [e for e in all_entries if e.url and not e.exhausted]
        return sorted({entry.name for entry in filtered})

    async def entries(self, model: str, fresh: bool = False) -> list[CatalogEntry]:
        return [e for e in await self._all(fresh) if e.name == model and e.url]


class GatewayModels:
    def __init__(self, catalog: Catalog, token: str) -> None:
        self._catalog = catalog
        self._token = token

    def __call__(
        self,
        model: str,
        job_id: str,
        prompt_style: str = DEFAULT_STYLE,
        reminder: str | None = None,
        on_wait: Callable[[bool], None] | None = None,
    ) -> Any:
        return None

    async def close(self) -> None:
        pass
