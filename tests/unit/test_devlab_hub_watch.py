from __future__ import annotations

import pytest
from sa_home_node.db import Database

from sa_home_devlab.hub import schema

HUB_DB_NAME = "hub-watch.sqlite"
NOW = "2026-12-22T00:00:00+00:00"
PROJECT = "demo"
CLIENT = "laptop"

CHAT_LAPTOP = "webui-chat-laptop"
CHAT_PHONE = "webui-chat-phone"

EPIC_SPLIT = "epic-content-split"
EPIC_REVIEW = "epic-review-gate"
EPIC_UNKNOWN = "epic-unknown"

JOB_SPLIT_ONE = "job-split-one"
JOB_SPLIT_TWO = "job-split-two"
JOB_UNKNOWN = "job-unknown"


async def seed_epic_with_job(db: Database, epic_id: str, job_id: str, idx: int = 0) -> None:
    await db.conn.execute(
        "INSERT OR IGNORE INTO projects (name, created) VALUES (?, ?)", (PROJECT, NOW)
    )
    await db.conn.execute(
        "INSERT OR IGNORE INTO epics (id, client, project, base_branch, branch, status,"
        " question, created, finished, notes, priority, carried_red)"
        " VALUES (?, ?, ?, 'main', ?, 'active', '', ?, NULL, '', 0, '')",
        (epic_id, CLIENT, PROJECT, f"epic/{epic_id}", NOW),
    )
    await db.conn.execute(
        "INSERT INTO jobs (id, kind, project, client, model, task, base_branch, priority,"
        " status, executor, created, started, finished, tokens, cost_usd, params,"
        " active_seconds, active_since)"
        " VALUES (?, 'agent', ?, ?, 'model-x', 'task', 'main', 0, 'done', 'pc', ?, NULL,"
        " NULL, 0, 0.0, '{}', 0, NULL)",
        (job_id, PROJECT, CLIENT, NOW),
    )
    await db.conn.execute(
        "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths,"
        " depends_on, job_id, outcome, commit_sha, marked, failures, architect_job_id,"
        " architect_answers)"
        " VALUES (?, ?, ?, 'task', 'model-x', 'dev', '[]', '[]', ?, 'done', '', NULL, 0,"
        " NULL, 0)",
        (epic_id, idx, f"step for {job_id}", job_id),
    )
    await db.conn.commit()


@pytest.fixture
async def hub_db(tmp_path):
    db = Database(tmp_path / HUB_DB_NAME)
    await db.open()
    try:
        await schema.migrate(db)
        yield db
    finally:
        await db.close()


async def test_watch_records_subscription_of_the_chat_that_watches_the_epic(hub_db):
    from sa_home_devlab.hub.watch import HubWatch

    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_ONE)
    hub_watch = HubWatch(hub_db)

    await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])
    rows = await hub_watch.watchers(JOB_SPLIT_ONE, EPIC_SPLIT)

    assert len(rows) == 1
    assert rows[0]["chat_id"] == CHAT_LAPTOP
    assert sorted(rows[0]["ids"]) == [EPIC_SPLIT]


async def test_two_chats_watch_one_id_and_both_are_returned(hub_db):
    from sa_home_devlab.hub.watch import HubWatch

    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_ONE)
    hub_watch = HubWatch(hub_db)

    await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])
    await hub_watch.watch(CHAT_PHONE, [EPIC_SPLIT])
    rows = await hub_watch.watchers(JOB_SPLIT_ONE, EPIC_SPLIT)

    assert sorted(row["chat_id"] for row in rows) == [CHAT_LAPTOP, CHAT_PHONE]


async def test_repeated_watch_of_one_id_keeps_a_single_subscription(hub_db):
    from sa_home_devlab.hub.watch import HubWatch

    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_ONE)
    hub_watch = HubWatch(hub_db)

    await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])
    await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])
    rows = await hub_watch.watchers(JOB_SPLIT_ONE, EPIC_SPLIT)

    assert len(rows) == 1


async def test_watch_on_a_job_id_matches_that_job_only(hub_db):
    from sa_home_devlab.hub.watch import HubWatch

    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_ONE)
    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_TWO, idx=1)
    hub_watch = HubWatch(hub_db)

    await hub_watch.watch(CHAT_LAPTOP, [JOB_SPLIT_ONE])
    rows = await hub_watch.watchers(JOB_SPLIT_ONE, EPIC_SPLIT)

    assert len(rows) == 1
    assert rows[0]["chat_id"] == CHAT_LAPTOP
    assert sorted(rows[0]["ids"]) == [JOB_SPLIT_ONE]
    assert await hub_watch.watchers(JOB_SPLIT_TWO, EPIC_SPLIT) == []


async def test_unwatch_one_id_leaves_the_other(hub_db):
    from sa_home_devlab.hub.watch import HubWatch

    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_ONE)
    await seed_epic_with_job(hub_db, EPIC_REVIEW, JOB_SPLIT_TWO)
    hub_watch = HubWatch(hub_db)

    await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT, EPIC_REVIEW])
    await hub_watch.unwatch(CHAT_LAPTOP, [EPIC_SPLIT])

    assert await hub_watch.watchers(JOB_SPLIT_ONE, EPIC_SPLIT) == []
    rows = await hub_watch.watchers(JOB_SPLIT_TWO, EPIC_REVIEW)
    assert len(rows) == 1
    assert rows[0]["chat_id"] == CHAT_LAPTOP


async def test_watchers_of_an_unknown_job_are_empty(hub_db):
    from sa_home_devlab.hub.watch import HubWatch

    await seed_epic_with_job(hub_db, EPIC_SPLIT, JOB_SPLIT_ONE)
    hub_watch = HubWatch(hub_db)

    await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])

    assert await hub_watch.watchers(JOB_UNKNOWN, EPIC_UNKNOWN) == []


async def test_subscriptions_survive_reopening_the_database(tmp_path):
    from sa_home_devlab.hub.watch import HubWatch

    path = tmp_path / HUB_DB_NAME
    db = Database(path)
    await db.open()
    try:
        await schema.migrate(db)
        await seed_epic_with_job(db, EPIC_SPLIT, JOB_SPLIT_ONE)
        await seed_epic_with_job(db, EPIC_REVIEW, JOB_SPLIT_TWO)
        hub_watch = HubWatch(db)
        await hub_watch.watch(CHAT_LAPTOP, [EPIC_SPLIT])
    finally:
        await db.close()

    reopened = Database(path)
    await reopened.open()
    try:
        await schema.migrate(reopened)
        hub_watch = HubWatch(reopened)

        rows = await hub_watch.watchers(JOB_SPLIT_ONE, EPIC_SPLIT)
        assert len(rows) == 1
        assert rows[0]["chat_id"] == CHAT_LAPTOP
        assert sorted(rows[0]["ids"]) == [EPIC_SPLIT]

        rows = await hub_watch.watchers(JOB_SPLIT_TWO, EPIC_REVIEW)
        assert rows == []
    finally:
        await reopened.close()
