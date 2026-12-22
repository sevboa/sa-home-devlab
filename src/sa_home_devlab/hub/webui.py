from __future__ import annotations

import asyncio
import logging
import uuid

import aiohttp

log = logging.getLogger(__name__)

WEBUI_TIMEOUT = aiohttp.ClientTimeout(total=60)
WEBUI_CHATS_PATH = "/api/v1/chats"
WEBUI_COMPLETIONS_PATH = "/api/chat/completions"
WEBUI_SESSION_PREFIX = "devlab"


class WebUiClient:
    def __init__(
        self,
        webui_url: str,
        webui_token: str,
        webui_model: str,
        session: aiohttp.ClientSession | None = None,
    ) -> None:
        self._url = webui_url.rstrip("/")
        self._token = webui_token
        self._model = webui_model
        self._opened_session = session
        self._delivery_tasks: set[asyncio.Task[None]] = set()

    @property
    def _session(self) -> aiohttp.ClientSession:
        if self._opened_session is None:
            self._opened_session = aiohttp.ClientSession(timeout=WEBUI_TIMEOUT)
        return self._opened_session

    @property
    def url(self) -> str:
        return self._url

    async def close(self) -> None:
        pending_tasks = list(self._delivery_tasks)
        self._delivery_tasks.clear()
        if pending_tasks:
            await asyncio.gather(*pending_tasks, return_exceptions=True)
        if self._opened_session is not None:
            await self._opened_session.close()

    async def send(self, chat_id: str, event_id: str, text: str) -> bool:
        if not self._url:
            log.warning("Адрес Open WebUI не задан: событие %s в чат %s не отправлено", event_id, chat_id)
            return False
        delivery_task = asyncio.create_task(self._deliver(chat_id, event_id, text))
        delivery_task.add_done_callback(self._delivery_tasks.discard)
        self._delivery_tasks.add(delivery_task)
        return True

    async def _deliver(self, chat_id: str, event_id: str, text: str) -> None:
        try:
            headers = {"Authorization": f"Bearer {self._token}"}
            parent_id = await self._chat_current_id(chat_id, headers)
            await self._post_completion(chat_id, event_id, text, parent_id, headers)
        except Exception:
            log.exception("Событие %s в чат %s не доставлено", event_id, chat_id)

    async def _chat_current_id(self, chat_id: str, headers: dict[str, str]) -> str:
        try:
            async with self._session.get(f"{self._url}{WEBUI_CHATS_PATH}/{chat_id}", headers=headers) as resp:
                if resp.status != 200:
                    log.warning("Чат %s в Open WebUI отвергнут: HTTP %d", chat_id, resp.status)
                    return ""
                payload = await resp.json()
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("Чат %s в Open WebUI не прочитан: %s", chat_id, type(exc).__name__)
            return ""
        history = payload.get("chat", {}).get("history", {})
        return str(history.get("currentId", ""))

    async def _post_completion(
        self,
        chat_id: str,
        event_id: str,
        text: str,
        parent_id: str,
        headers: dict[str, str],
    ) -> None:
        body = {
            "id": str(uuid.uuid4()),
            "model": self._model,
            "stream": True,
            "chat_id": chat_id,
            "parent_id": parent_id,
            "session_id": f"{WEBUI_SESSION_PREFIX}:{event_id}",
            "messages": [{"role": "user", "content": text}],
            "user_message": {
                "id": str(uuid.uuid4()),
                "parentId": parent_id,
                "role": "user",
                "content": text,
            },
        }
        try:
            async with self._session.post(
                f"{self._url}{WEBUI_COMPLETIONS_PATH}", json=body, headers=headers
            ) as resp:
                if resp.status != 200:
                    log.warning("Ответ Open WebUI на событие %s отвергнут: HTTP %d", event_id, resp.status)
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.warning("Событие %s в Open WebUI не прошло: %s", event_id, type(exc).__name__)
