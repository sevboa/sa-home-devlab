from __future__ import annotations

import hashlib
import json
import logging
import secrets
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any

from sa_home_node.db import Database
from sa_home_node.time import utc_now

from sa_home_devlab import protocol
from sa_home_devlab.hub import queue, repos
from sa_home_devlab.hub.epics import HubEpics
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.lost_jobs import LostJobs
from sa_home_devlab.hub.poll_memory import PollMemory
from sa_home_devlab.hub.schema import migrate
from sa_home_devlab.hub.task_advices import TaskAdvices
from sa_home_devlab.hub.watch import HubWatch

log = logging.getLogger(__name__)

WATCHING_SQL = "SELECT watched_id FROM watch_subscriptions WHERE chat_id = ? ORDER BY watched_id"

HUB_DB_NAME = "hub.sqlite"
GIT_DIR_NAME = "git"
LOGS_DIR_NAME = "logs"
TOKEN_BYTES = 32
NAME_MAX_CHARS = 64
HEARTBEAT_FRESH_S = 120
QUOTA_UNLOCK_KEY = "quota_unlock"


@dataclass(frozen=True)
class Principal:
    name: str
    role: str
    node: str = ""
    tools: tuple[str, ...] = ()


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def new_token() -> str:
    return protocol.TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def token_scope(name: str, tools: Sequence[str], node: str) -> tuple[tuple[str, ...], str]:
    from sa_home_devlab.hub import mcp_tools

    if not tools:
        if node and name != node:
            raise HubError("token_node_name", node=node, name=name)
        return (), ""
    granted = tuple(dict.fromkeys(tool.strip() for tool in tools))
    unknown = [tool for tool in granted if tool not in mcp_tools.TOOLS_BY_NAME]
    if unknown:
        raise HubError("tool_unknown", tools=", ".join(repr(tool) for tool in unknown))
    if not node:
        raise HubError("token_needs_node", tools=", ".join(granted))
    if name == node:
        raise HubError("token_name_equals_node", name=name, node=node)
    return granted, node


class HubStore:
    def __init__(
        self,
        data_dir: Path,
        bench_windows: Collection[str] = (),
        *,
        emitter: Any = None,
        today: Callable[[], date] = date.today,
        architect_model: str = "",
    ) -> None:
        self.db_path = data_dir / HUB_DB_NAME
        self._db = Database(self.db_path)
        self._today = today
        self.git_root = data_dir / GIT_DIR_NAME
        self.logs_root = data_dir / LOGS_DIR_NAME
        self.queue = queue.HubQueue(
            self._db, self.logs_root, self.git_root, bench_windows, emitter=emitter
        )
        self.epics = HubEpics(
            self._db, self.queue, self.git_root, architect_model=architect_model
        )
        self.watches = HubWatch(self._db)
        self.advices = TaskAdvices(self._db)
        self.poll_memory = PollMemory()
        self.lost_jobs = LostJobs(self.queue)

    async def watching(self, chat_id: str) -> list[str]:
        cur = await self._db.conn.execute(WATCHING_SQL, (chat_id,))
        return [str(row["watched_id"]) for row in await cur.fetchall()]

    async def open(self) -> None:
        await self._db.open(synchronous="FULL", quick_check=True)
        await migrate(self._db)

    async def add_project(self, name: str) -> Path:
        name = await self.queue.projects.add(name)
        try:
            return await repos.init_bare(self.git_root, name)
        except (HubError, OSError):
            await self.queue.projects.remove(name)
            raise

    async def close(self) -> None:
        await self._db.close()

    async def get_state(self, key: str) -> str | None:
        cur = await self._db.conn.execute("SELECT value FROM state WHERE key = ?", (key,))
        row = await cur.fetchone()
        return row["value"] if row else None

    async def update_state(self, key: str, update: Callable[[str | None], str | None]) -> None:
        async with self._db.transaction() as conn:
            cur = await conn.execute("SELECT value FROM state WHERE key = ?", (key,))
            row = await cur.fetchone()
            value = update(row["value"] if row else None)
            if value is None:
                await conn.execute("DELETE FROM state WHERE key = ?", (key,))
            else:
                await conn.execute(
                    "INSERT INTO state (key, value) VALUES (?, ?)"
                    " ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (key, value),
                )

    async def issue_token(
        self,
        name: str,
        role: str,
        replace: bool = False,
        tools: Sequence[str] = (),
        node: str = "",
    ) -> str:
        name = name.strip()
        if not name or len(name) > NAME_MAX_CHARS:
            raise HubError("token_name_length", limit=NAME_MAX_CHARS)
        if role not in protocol.ROLES:
            raise HubError("role_unknown", role=role, known=", ".join(protocol.ROLES))
        granted, source = token_scope(name, tools, node.strip())
        token = new_token()
        async with self._db.transaction() as conn:
            cur = await conn.execute(
                "SELECT revoked FROM tokens WHERE name = ? AND role = ?", (name, role)
            )
            row = await cur.fetchone()
            if row is not None and row["revoked"] is None and not replace:
                raise HubError("token_exists", name=name)
            await conn.execute("DELETE FROM tokens WHERE name = ? AND role = ?", (name, role))
            await conn.execute(
                "INSERT INTO tokens (name, role, hash, created, tools, node) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    name,
                    role,
                    hash_token(token),
                    utc_now().isoformat(),
                    json.dumps(granted),
                    source,
                ),
            )
        return token

    async def revoke_token(self, name: str, role: str = "") -> None:
        name = name.strip()
        async with self._db.transaction() as conn:
            cur = await conn.execute(
                "SELECT role FROM tokens WHERE name = ? AND revoked IS NULL", (name,)
            )
            active = [row["role"] for row in await cur.fetchall()]
            if not active:
                raise HubError("token_not_active", name=name)
            if not role and len(active) > 1:
                raise HubError("token_roles_ambiguous", name=name, roles=", ".join(sorted(active)))
            target = role or active[0]
            if target not in active:
                raise HubError("token_role_not_active", name=name, role=target)
            await conn.execute(
                "UPDATE tokens SET revoked = ? WHERE name = ? AND role = ?",
                (utc_now().isoformat(), name, target),
            )

    async def authenticate(self, token: str) -> Principal | None:
        cur = await self._db.conn.execute(
            "SELECT name, role, tools, node FROM tokens WHERE hash = ? AND revoked IS NULL",
            (hash_token(token),),
        )
        row = await cur.fetchone()
        if row is None:
            return None
        return Principal(
            row["name"],
            row["role"],
            row["node"],
            tuple(json.loads(row["tools"] or "[]")),
        )

    async def count_active(self) -> int:
        cur = await self._db.conn.execute("SELECT count(*) AS n FROM tokens WHERE revoked IS NULL")
        row = await cur.fetchone()
        return row["n"] if row else 0

    async def heartbeat(self, principal: Principal, data: dict[str, Any]) -> None:
        if principal.role == protocol.ROLE_GATEWAY:
            models = data.get(protocol.FIELD_MODELS)
            if not isinstance(models, list) or not all(
                isinstance(m, dict) and m.get(protocol.MODEL_NAME) for m in models
            ):
                raise HubError("heartbeat_models")
            if not isinstance(data.get(protocol.FIELD_URL, ""), str):
                raise HubError("heartbeat_url")
        async with self._db.transaction() as conn:
            await conn.execute(
                "INSERT INTO heartbeats (name, role, data, seen) VALUES (?, ?, ?, ?)"
                " ON CONFLICT(name, role) DO UPDATE SET data = excluded.data, seen = excluded.seen",
                (
                    principal.name,
                    principal.role,
                    json.dumps(data, ensure_ascii=False),
                    utc_now().isoformat(),
                ),
            )

    async def shared_used(self, gateway: str, day: str) -> dict[str, int]:
        cur = await self._db.conn.execute(
            "SELECT name, data FROM heartbeats WHERE role = ? AND name != ?",
            (protocol.ROLE_GATEWAY, gateway),
        )
        result: dict[str, int] = {}
        for row in await cur.fetchall():
            data = json.loads(row["data"])
            used_today = data.get(protocol.FIELD_USED_TODAY)
            if not isinstance(used_today, dict):
                continue
            if used_today.get("day") != day:
                continue
            requests = used_today.get("requests")
            if not isinstance(requests, dict):
                continue
            for model, count in requests.items():
                if isinstance(count, int):
                    result[model] = result.get(model, 0) + count
        return result

    async def executor_alive(self) -> bool:
        border = (utc_now() - timedelta(seconds=HEARTBEAT_FRESH_S)).isoformat()
        cur = await self._db.conn.execute(
            "SELECT 1 FROM heartbeats WHERE role = ? AND seen >= ?",
            (protocol.ROLE_EXECUTOR, border),
        )
        return await cur.fetchone() is not None

    async def known_external_models(self) -> set[str]:
        cur = await self._db.conn.execute(
            "SELECT data FROM heartbeats WHERE role = ?",
            (protocol.ROLE_EXECUTOR,),
        )
        names: set[str] = set()
        for row in await cur.fetchall():
            data = json.loads(row["data"])
            for model in data.get(protocol.FIELD_MODELS) or ():
                if model.get(protocol.MODEL_KIND) == protocol.MODEL_KIND_EXTERNAL:
                    names.add(model[protocol.MODEL_NAME])
        return names

    async def unlock_quota(self, model: str) -> str:
        target_day = self._today().isoformat()

        def update(raw: str | None) -> str:
            current = {
                k: v for k, v in (json.loads(raw) if raw else {}).items() if v == target_day
            }
            current[model] = target_day
            return json.dumps(current, ensure_ascii=False)

        await self.update_state(QUOTA_UNLOCK_KEY, update)
        return target_day

    async def quota_unlocked(self) -> dict[str, str]:
        target_day = self._today().isoformat()
        raw = await self.get_state(QUOTA_UNLOCK_KEY)
        current = json.loads(raw) if raw else {}
        return {
            model: unlocked_day
            for model, unlocked_day in current.items()
            if unlocked_day == target_day
        }

    async def models(self, with_urls: bool = False) -> list[dict[str, Any]]:
        border = (utc_now() - timedelta(seconds=HEARTBEAT_FRESH_S)).isoformat()
        cur = await self._db.conn.execute(
            "SELECT name, role, data FROM heartbeats"
            " WHERE role IN (?, ?) AND seen >= ? ORDER BY role DESC, name",
            (protocol.ROLE_GATEWAY, protocol.ROLE_EXECUTOR, border),
        )
        catalog: list[dict[str, Any]] = []
        seen_passports: dict[str, tuple[str, tuple[str, bool, bool, str]]] = {}
        for row in await cur.fetchall():
            data = json.loads(row["data"])
            raw_models = data.get(protocol.FIELD_MODELS)
            if not raw_models:
                continue
            limits = data.get(protocol.FIELD_LIMITS)
            is_gateway = row["role"] == protocol.ROLE_GATEWAY
            url = (
                {protocol.MODEL_URL: data.get(protocol.FIELD_URL, "")}
                if with_urls and is_gateway
                else {}
            )
            source_name = row["name"]
            for model in raw_models:
                model_name = model[protocol.MODEL_NAME]
                if is_gateway:
                    passport = (
                        model.get(protocol.MODEL_PROMPT_SET) or protocol.DEFAULT_PROMPT_SET,
                        bool(model.get(protocol.MODEL_INCLUDE_SETTING, False)),
                        bool(model.get(protocol.MODEL_USE_PROMPT_STYLE, False)),
                        model.get(protocol.MODEL_CALL_ADAPTER) or protocol.DEFAULT_CALL_ADAPTER,
                    )
                    prev = seen_passports.get(model_name)
                    if prev is None:
                        seen_passports[model_name] = (source_name, passport)
                    elif prev[1] != passport:
                        log.warning(
                            "Расхождение паспорта модели %s между шлюзами %s и %s: %s != %s",
                            model_name,
                            prev[0],
                            source_name,
                            prev[1],
                            passport,
                        )
                catalog.append(
                    {
                        **model,
                        protocol.MODEL_GATEWAY: source_name,
                        protocol.FIELD_LIMITS: limits,
                        **url,
                    }
                )
        return catalog
