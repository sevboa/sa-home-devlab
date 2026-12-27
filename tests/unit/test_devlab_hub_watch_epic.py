from __future__ import annotations

import pytest

from sa_home_devlab import protocol as S
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.watch import HubWatch
from sa_home_devlab.hub.webui import WebUiClient

PROJECT = "demo"
MODEL = "test-model"
EXECUTOR = "worker-node"
CLIENT = "claude-laptop"
TASK = "# цель\nсделать"

CHAT_PHONE = "chat-phone"
CHAT_LAPTOP = "chat-laptop"
EPIC_SPLIT = "epic-split"
EPIC_OTHER = "epic-other"

WEBUI_TOKEN = "webui-token"
WEBUI_MODEL = "webui-model"


class RecordingSender:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    async def send(self, chat_id: str, event_id: str, text: str) -> bool:
        self.calls.append((chat_id, event_id, text))
        return True

    async def __call__(self, chat_id: str, event_id: str, text: str) -> bool:
        return await self.send(chat_id, event_id, text)


class RecordingWebUiResponse:
    def __init__(self, payload: dict) -> None:
        self.status = 200
        self._payload = payload

    async def __aenter__(self) -> RecordingWebUiResponse:
        return self

    async def __aexit__(self, *exc_info: object) -> bool:
        return False

    async def json(self) -> dict:
        return self._payload


class RecordingWebUiSession:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str]] = []

    def get(self, url: str, **kwargs: object) -> RecordingWebUiResponse:
        self.requests.append(("GET", url))
        return RecordingWebUiResponse({"chat": {"history": {"currentId": "parent-message"}}})

    def post(self, url: str, **kwargs: object) -> RecordingWebUiResponse:
        self.requests.append(("POST", url))
        return RecordingWebUiResponse({})


@pytest.fixture
async def hub(tmp_path):
    store = HubStore(tmp_path)
    await store.open()
    await store.add_project(PROJECT)
    yield store
    await store.close()


@pytest.fixture
async def watch(hub):
    return HubWatch(hub._db)


@pytest.fixture
def sender():
    return RecordingSender()


@pytest.fixture
async def push(watch, sender):
    from sa_home_devlab.hub.watch_push import HubWatchPush

    return HubWatchPush(watch, sender)


async def job_of_epic(store: HubStore, epic_id: str, epic_status: str) -> str:
    job = await store.queue.submit(CLIENT, PROJECT, MODEL, TASK)
    await store.queue.dispatch.claim(EXECUTOR, [MODEL])
    async with store.queue.transactions.db.transaction() as conn:
        await conn.execute(
            "INSERT INTO epics (id, client, project, base_branch, branch, status, created)"
            " VALUES (?, ?, ?, ?, ?, ?, '')",
            (epic_id, CLIENT, PROJECT, "base/main", f"epic/{epic_id}", epic_status),
        )
        await conn.execute(
            "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths,"
            " depends_on, job_id, outcome, commit_sha, failures)"
            " VALUES (?, 0, 't', 'task', ?, '', '[]', '[]', ?, '', '', 0)",
            (epic_id, MODEL, job.id),
        )
    return job.id


async def test_epic_done_reaches_the_chat_watching_the_epic(hub, watch, sender, push):
    await job_of_epic(hub, EPIC_SPLIT, S.EPIC_DONE)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    await push.on_epic_done(EPIC_SPLIT)
    assert sender.calls == [(CHAT_PHONE, f"epic:{EPIC_SPLIT}:done", f"[devlab] {EPIC_SPLIT}: эпик готов")]


async def test_chat_watching_another_epic_gets_nothing(hub, watch, sender, push):
    await job_of_epic(hub, EPIC_SPLIT, S.EPIC_DONE)
    await watch.watch(CHAT_LAPTOP, [EPIC_OTHER])
    await push.on_epic_done(EPIC_SPLIT)
    assert sender.calls == []


async def test_stopped_epic_reaches_no_chat(hub, watch, sender, push):
    await job_of_epic(hub, EPIC_SPLIT, S.EPIC_STOPPED)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    await push.on_epic_done(EPIC_SPLIT)
    assert sender.calls == []


async def test_epic_done_without_webui_url_goes_nowhere(hub, watch):
    await job_of_epic(hub, EPIC_SPLIT, S.EPIC_DONE)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    session = RecordingWebUiSession()
    client = WebUiClient(
        webui_url="",
        webui_token=WEBUI_TOKEN,
        webui_model=WEBUI_MODEL,
        session=session,
    )
    from sa_home_devlab.hub.watch_push import HubWatchPush

    await HubWatchPush(watch, client).on_epic_done(EPIC_SPLIT)
    assert session.requests == []
