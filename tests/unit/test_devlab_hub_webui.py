from __future__ import annotations

import asyncio
import uuid

import aiohttp
import pytest

from tests.unit.support.waiting import wait_until

WEBUI_URL = "https://webui.example"
WEBUI_TOKEN = "webui-secret-token"
WEBUI_MODEL = "webui-answer-model"
CHAT_ID = "chat-abc"
EVENT_ID = "event-123"
EVENT_TEXT = "[devlab] job 42 reached waiting_owner"
OTHER_EVENT_ID = "event-456"
OTHER_EVENT_TEXT = "[devlab] job 43 reached done"
PARENT_ID = "parent-message-1"
CHATS_PATH = "/api/v1/chats"
COMPLETIONS_PATH = "/api/chat/completions"
CHAT_PAYLOAD = {"chat": {"history": {"currentId": PARENT_ID}}}
BODY_KEYS = {
    "model",
    "stream",
    "chat_id",
    "parent_id",
    "session_id",
    "messages",
    "user_message",
    "id",
}
CALL_TIMEOUT = 3.0


class RecordedRequest:
    def __init__(self, method: str, url: str, kwargs: dict) -> None:
        self.method = method
        self.url = url
        self.kwargs = kwargs

    @property
    def json(self) -> dict:
        return self.kwargs["json"]

    @property
    def headers(self) -> dict:
        return self.kwargs["headers"]


class FakeWebUiResponse:
    def __init__(self, payload: dict, status: int = 200) -> None:
        self._payload = payload
        self.status = status
        self.stream_read = False

    async def json(self) -> dict:
        return self._payload

    async def text(self) -> str:
        self.stream_read = True
        return ""

    async def read(self) -> bytes:
        self.stream_read = True
        return b""

    async def _body(self):
        self.stream_read = True
        yield b""

    def __aiter__(self):
        return self._body()


class FakeWebUiSession:
    def __init__(self, chat_payload: dict = CHAT_PAYLOAD) -> None:
        self._chat_payload = chat_payload
        self.requests: list[RecordedRequest] = []
        self.responses: list[FakeWebUiResponse] = []
        self.post_released = asyncio.Event()
        self.post_status = 200
        self.post_error: BaseException | None = None
        self.closed = False

    def release_post(self) -> None:
        self.post_released.set()

    async def close(self) -> None:
        self.closed = True

    def _request(self, method: str, url: str, kwargs: dict) -> _RequestContext:
        return _RequestContext(self, method, url, kwargs)

    def get(self, url: str, **kwargs) -> _RequestContext:
        return self._request("GET", url, kwargs)

    def post(self, url: str, **kwargs) -> _RequestContext:
        return self._request("POST", url, kwargs)

    async def _enter(self, request: RecordedRequest):
        if request.method == "POST":
            await self.post_released.wait()
            if self.post_error is not None:
                self.requests.append(request)
                raise self.post_error
        response = FakeWebUiResponse(self._chat_payload, self.post_status)
        self.requests.append(request)
        self.responses.append(response)
        return response


class _RequestContext:
    def __init__(self, session: FakeWebUiSession, method: str, url: str, kwargs: dict) -> None:
        self._session = session
        self._request = RecordedRequest(method, url, kwargs)

    async def __aenter__(self) -> FakeWebUiResponse:
        return await self._session._enter(self._request)

    async def __aexit__(self, *exc_info) -> bool:
        return False


def make_client(session: FakeWebUiSession, webui_url: str = WEBUI_URL):
    from sa_home_devlab.hub.webui import WebUiClient

    return WebUiClient(webui_url, WEBUI_TOKEN, WEBUI_MODEL, session)


@pytest.fixture
def session() -> FakeWebUiSession:
    return FakeWebUiSession()


@pytest.fixture
def client(session: FakeWebUiSession):
    return make_client(session)


async def send_event(client, event_id: str = EVENT_ID, text: str = EVENT_TEXT) -> bool:
    async with asyncio.timeout(CALL_TIMEOUT):
        return await client.send(CHAT_ID, event_id, text)


async def deliver_queued_send(client, session: FakeWebUiSession) -> list[dict]:
    session.release_post()
    async with asyncio.timeout(CALL_TIMEOUT):
        await client.close()
    return [request.json for request in session.requests if request.method == "POST"]


def get_request(session: FakeWebUiSession) -> RecordedRequest:
    matches = [request for request in session.requests if request.method == "GET"]
    assert len(matches) == 1
    return matches[0]


def post_body_of(session: FakeWebUiSession) -> dict:
    matches = [request.json for request in session.requests if request.method == "POST"]
    assert len(matches) == 1
    return matches[0]


def post_request(session: FakeWebUiSession) -> RecordedRequest:
    matches = [request for request in session.requests if request.method == "POST"]
    assert len(matches) == 1
    return matches[0]


def methods_of(session: FakeWebUiSession) -> list[str]:
    return [request.method for request in session.requests]


def user_message_of(body: dict) -> dict:
    assert not isinstance(body["user_message"], str)
    return body["user_message"]


def reply_id_of(body: dict) -> str:
    reply_id = body["id"]
    assert isinstance(reply_id, str)
    return reply_id


async def test_send_returns_true_before_the_chat_read_and_the_post(client, session):
    assert await send_event(client) is True
    assert session.requests == []


@pytest.mark.parametrize("webui_url", [""])
async def test_empty_webui_url_sends_nothing_and_returns_false(webui_url):
    fake_session = FakeWebUiSession()
    client = make_client(fake_session, webui_url)
    assert await send_event(client) is False
    await client.close()
    assert fake_session.requests == []


async def test_queued_send_reads_chat_current_id_as_the_parent_of_the_post(client, session):
    assert await send_event(client) is True
    await deliver_queued_send(client, session)
    assert get_request(session).url == f"{WEBUI_URL}{CHATS_PATH}/{CHAT_ID}"
    assert post_body_of(session)["parent_id"] == PARENT_ID


async def test_send_posts_a_body_with_exactly_the_open_webui_keys(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    request = post_request(session)
    assert request.url == f"{WEBUI_URL}{COMPLETIONS_PATH}"
    assert set(request.json) == BODY_KEYS


async def test_send_posts_the_event_text_as_the_only_message(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert post_body_of(session)["messages"] == [{"role": "user", "content": EVENT_TEXT}]


async def test_send_posts_the_user_message_with_role_and_event_text(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    user_message = user_message_of(post_body_of(session))
    assert user_message["role"] == "user"
    assert user_message["content"] == EVENT_TEXT


async def test_send_sets_the_user_message_parent_id_from_the_chat_read(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert user_message_of(post_body_of(session))["parentId"] == PARENT_ID


async def test_send_gives_every_event_its_own_fresh_user_message_id(client, session):
    assert await send_event(client) is True
    assert await send_event(client, OTHER_EVENT_ID, OTHER_EVENT_TEXT) is True
    bodies = await deliver_queued_send(client, session)
    user_message_ids = [user_message_of(body)["id"] for body in bodies]
    assert [uuid.UUID(user_message_id).version for user_message_id in user_message_ids] == [4, 4]
    assert user_message_ids[0] != user_message_ids[1]


async def test_send_gives_every_event_its_own_fresh_reply_id(client, session):
    assert await send_event(client) is True
    assert await send_event(client, OTHER_EVENT_ID, OTHER_EVENT_TEXT) is True
    bodies = await deliver_queued_send(client, session)
    reply_ids = [reply_id_of(body) for body in bodies]
    assert [uuid.UUID(reply_id).version for reply_id in reply_ids] == [4, 4]
    assert reply_ids[0] != reply_ids[1]


async def test_send_sets_the_reply_id_differently_from_the_user_message_id(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    body = post_body_of(session)
    assert reply_id_of(body) != user_message_of(body)["id"]


async def test_send_keeps_the_session_id_of_the_event(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert post_body_of(session)["session_id"] == f"devlab:{EVENT_ID}"


@pytest.mark.parametrize(
    ("body_key", "expected"),
    [("model", WEBUI_MODEL), ("chat_id", CHAT_ID), ("stream", True)],
)
async def test_send_keeps_the_hub_answers_in_the_posted_body(client, session, body_key, expected):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert post_body_of(session)[body_key] == expected


@pytest.mark.parametrize("index", [0, 1])
async def test_send_sends_bearer_token_on_every_request(client, session, index):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert session.requests[index].headers["Authorization"] == f"Bearer {WEBUI_TOKEN}"


async def test_close_waits_the_queued_send_and_the_post_lands_after_the_release(client, session):
    assert await send_event(client) is True
    closing = asyncio.create_task(client.close())
    await wait_until(lambda: methods_of(session) == ["GET"])
    assert closing.done() is False
    session.release_post()
    async with asyncio.timeout(CALL_TIMEOUT):
        await closing
    assert methods_of(session) == ["GET", "POST"]


async def test_close_closes_the_session_after_the_queued_send(client, session):
    assert await send_event(client) is True
    await deliver_queued_send(client, session)
    assert session.closed is True


async def test_send_creates_no_new_chat(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert [(request.method, request.url) for request in session.requests] == [
        ("GET", f"{WEBUI_URL}{CHATS_PATH}/{CHAT_ID}"),
        ("POST", f"{WEBUI_URL}{COMPLETIONS_PATH}"),
    ]


@pytest.mark.parametrize(
    ("post_status", "post_error"),
    [(503, None), (200, aiohttp.ClientConnectionError("обрыв связи"))],
)
async def test_failing_post_raises_nothing(session, post_status, post_error):
    session.post_status = post_status
    session.post_error = post_error
    client = make_client(session)
    assert await send_event(client) is True
    session.release_post()
    async with asyncio.timeout(CALL_TIMEOUT):
        await client.close()
    assert post_body_of(session)["session_id"] == f"devlab:{EVENT_ID}"


async def test_send_leaves_answer_stream_unread(client, session):
    await send_event(client)
    await deliver_queued_send(client, session)
    assert session.responses[1].stream_read is False
