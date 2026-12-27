from __future__ import annotations

import pytest

from sa_home_devlab import protocol as S
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.watch import HubWatch

PROJECT = "demo"
MODEL = "test-model"
EXECUTOR = "worker-node"
CLIENT = "claude-laptop"
TASK = "# цель\nсделать"

CHAT_PHONE = "chat-phone"
CHAT_LAPTOP = "chat-laptop"
EPIC_SPLIT = "epic-split"
EPIC_OTHER = "epic-other"


class RecordingSender:
    def __init__(self, result: bool = True) -> None:
        self.result = result
        self.calls: list[tuple[str, str, str]] = []

    async def send(self, chat_id: str, event_id: str, text: str) -> bool:
        self.calls.append((chat_id, event_id, text))
        return self.result

    async def __call__(self, chat_id: str, event_id: str, text: str) -> bool:
        return await self.send(chat_id, event_id, text)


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


async def job_of_epic(store, epic_id: str):
    job = await store.queue.submit(CLIENT, PROJECT, MODEL, TASK)
    await store.queue.dispatch.claim(EXECUTOR, [MODEL])
    async with store.queue.transactions.db.transaction() as conn:
        await conn.execute(
            "INSERT INTO epics (id, client, project, base_branch, branch, status, created)"
            " VALUES (?, ?, ?, ?, ?, ?, '')",
            (epic_id, CLIENT, PROJECT, "base/main", f"epic/{epic_id}", S.EPIC_RUNNING),
        )
        await conn.execute(
            "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths,"
            " depends_on, job_id, outcome, commit_sha, failures)"
            " VALUES (?, 0, 't', 'task', ?, '', '[]', '[]', ?, '', '', 0)",
            (epic_id, MODEL, job.id),
        )
    return job


JOB_STATUS_MESSAGES = (
    (S.STATUS_WAITING_OWNER, "как делать?", "вопрос — как делать?"),
    (S.STATUS_FAILED, "тесты красные", "упало — тесты красные"),
    (S.STATUS_STOPPED, "", "остановлено"),
    (S.STATUS_DONE, "", "готово"),
)


async def test_epic_watch_covers_its_own_job(hub, watch):
    job = await job_of_epic(hub, EPIC_SPLIT)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    rows = await watch.watchers(job.id, EPIC_SPLIT)
    assert rows == [{"chat_id": CHAT_PHONE, "ids": [EPIC_SPLIT]}]


@pytest.mark.parametrize("status, reason, message", JOB_STATUS_MESSAGES)
async def test_job_status_reaches_the_chat_watching_the_epic(
    hub, watch, sender, push, status, reason, message
):
    job = await job_of_epic(hub, EPIC_SPLIT)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    await push.on_job(job.id, status, reason)
    assert sender.calls == [(CHAT_PHONE, f"job:{job.id}:{status}", f"[devlab] {job.id}: {message}")]


@pytest.mark.parametrize("verdict", S.REVIEW_VERDICTS)
async def test_review_verdict_reaches_the_chat_watching_the_epic(hub, watch, sender, push, verdict):
    job = await job_of_epic(hub, EPIC_SPLIT)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    await push.on_review(job.id, verdict)
    assert sender.calls == [
        (CHAT_PHONE, f"review:{job.id}:{verdict}", f"[devlab] {job.id}: ревью — {verdict}")
    ]


async def test_chat_watching_another_id_gets_nothing(hub, watch, sender, push):
    job = await job_of_epic(hub, EPIC_OTHER)
    await watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])
    await push.on_job(job.id, S.STATUS_DONE, "")
    assert sender.calls == []


async def test_unwatched_chat_gets_nothing(hub, watch, sender, push):
    job = await job_of_epic(hub, EPIC_SPLIT)
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    await watch.unwatch(CHAT_PHONE, [EPIC_SPLIT])
    await push.on_review(job.id, S.REVIEW_ACCEPTED)
    assert sender.calls == []


async def test_failed_send_does_not_fail_the_job(hub, watch, sender):
    from sa_home_devlab.hub.watch_push import HubWatchPush

    sender.result = False
    job = await hub.queue.submit(CLIENT, PROJECT, MODEL, TASK)
    await hub.queue.dispatch.claim(EXECUTOR, [MODEL])
    await hub.queue.post_from_executor(job.id, S.MSG_FAILED, {S.PAYLOAD_TEXT: "тесты красные"})
    await watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    await watch.watch(CHAT_PHONE, [job.id])
    await HubWatchPush(watch, sender).on_job(job.id, S.STATUS_FAILED, "тесты красные")
    assert (await hub.queue.lookup.get_job(job.id)).status == S.STATUS_FAILED
