from __future__ import annotations

import pytest
from sa_home_node.db import Database

from sa_home_devlab import protocol
from sa_home_devlab.hub import schema
from sa_home_devlab.hub.epic_plan import PlanTask
from sa_home_devlab.hub.errors import HubError
from tests.unit.support import epic_env
from tests.unit.support.epic_env import (
    BASE,
    CLIENT,
    EXECUTOR,
    MODEL,
    S,
    claim,
    commit,
    executor_finishes,
    final_run_ends,
    git,
    plan,
    submit,
)

store = epic_env.store


def review_plan(count=3, review_index=0):
    tasks = plan(count)
    for index, task in enumerate(tasks):
        task["review"] = index == review_index
    return tasks


def question_text(epic_id, index, title, job_id):
    return (
        f"Эпик {epic_id}, задача {index} ({title}), задание {job_id}: сдано и ждёт одобрения."
        f" Одобрить: devlab_epic_resume(id=\"{epic_id}\", approve=\"{job_id}\")."
        f" Вернуть: devlab_resume(id=\"{job_id}\", text=замечания)."
    )


async def head(store, epic_id):
    view = await store.epics.view(CLIENT, epic_id)
    return await git(store, "rev-parse", S.HEADS_REF_PREFIX + view["branch"])


async def waiting_messages(store):
    inbox = await store.queue.inbox.for_client(CLIENT)
    return [m for m in inbox if m.kind == S.MSG_EPIC_WAITING]


def test_review_is_a_plan_key_and_a_task_field():
    assert "review" in protocol.EPIC_TASK_KEYS


def test_plan_task_review_defaults_to_false():
    task = PlanTask(title="t", task="body", model="m")
    assert task.review is False


def test_schema_version_is_five():
    assert schema.SCHEMA_VERSION == 5


async def _columns(db: Database, table: str) -> set[str]:
    cur = await db.conn.execute(f"PRAGMA table_info({table})")
    return {row["name"] for row in await cur.fetchall()}


async def test_new_database_has_review_column(tmp_path):
    db = Database(tmp_path / "hub.sqlite")
    await db.open()
    try:
        assert await schema.migrate(db) == schema.SCHEMA_VERSION
        assert "review" in await _columns(db, "epic_tasks")
    finally:
        await db.close()


async def test_database_of_version_four_gains_review_column_with_zero_for_tasks(tmp_path):
    db = Database(tmp_path / "hub_v4.sqlite")
    await db.open()
    try:
        await db.conn.executescript(schema.SCHEMA)
        await db.conn.execute("ALTER TABLE epic_tasks DROP COLUMN review")
        await db.conn.execute(
            "INSERT INTO epics (id, client, project, base_branch, branch, status, question,"
            " created) VALUES ('e1', 'c1', 'demo', 'main', 'epic/e1', 'waiting_owner', 'q',"
            " '2026-12-01T00:00:00+00:00')"
        )
        for index in (0, 1):
            await db.conn.execute(
                "INSERT INTO epic_tasks (epic_id, idx, title, task, model, profile, paths,"
                " depends_on, job_id, outcome, commit_sha, marked, failures)"
                f" VALUES ('e1', {index}, 'шаг {index}', 't', 'm', 'dev', '[]', '[]', NULL, '',"
                " '', NULL, 0)"
            )
        await db.conn.execute("PRAGMA user_version = 4")
        await db.conn.commit()
        assert "review" not in await _columns(db, "epic_tasks")
        assert await schema.migrate(db) == 5
        assert "review" in await _columns(db, "epic_tasks")
        rows = await db.fetch_all("SELECT idx, review FROM epic_tasks ORDER BY idx")
        assert [(row["idx"], row["review"]) for row in rows] == [(0, 0), (1, 0)]
        assert await db.fetch_one("SELECT id, status, question FROM epics") == {
            "id": "e1",
            "status": "waiting_owner",
            "question": "q",
        }
    finally:
        await db.close()


@pytest.mark.parametrize("value", ["yes", 1, None])
async def test_review_flag_that_is_not_boolean_rejects_plan(store, value):
    tasks = review_plan(2)
    tasks[0]["review"] = value
    with pytest.raises(HubError) as info:
        await submit(store, tasks)
    assert info.value.phrase.key == "plan_rejected"
    reasons = info.value.phrase.values["reasons"]
    assert any(item.key == "task_review_flag" for item in reasons.items)
    assert await store.queue.lookup.list_jobs(CLIENT) == []


async def test_review_defaults_to_false_in_plan_and_view(store):
    view = await submit(store, review_plan(2))
    assert [task["review"] for task in view["tasks"]] == [True, False]


async def test_review_task_waits_with_question_of_section_two(store):
    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    assert job.params[S.PARAM_EPIC_INDEX] == 0
    branch_before = await head(store, epic_id)
    await executor_finishes(store, job.id, name="r.txt")
    now = await store.epics.view(CLIENT, epic_id)
    question = question_text(epic_id, 0, tasks[0]["title"], job.id)
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert now["question"] == question
    assert now["tasks"][0]["outcome"] == ""
    assert now["tasks"][0]["commit"] == ""
    assert now["tasks"][1]["job_id"] is None
    assert await store.queue.dispatch.claim(EXECUTOR, [MODEL]) is None
    assert await head(store, epic_id) == branch_before
    waiting = await waiting_messages(store)
    assert len(waiting) == 1
    assert waiting[0].payload[S.PAYLOAD_TEXT] == question
    await store.epics.resume_all()
    assert await store.epics.view(CLIENT, epic_id) == now
    assert len(await waiting_messages(store)) == 1


async def test_approve_of_waiting_job_merges_branch_and_starts_next(store):
    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    sha = await executor_finishes(store, job.id, name="r.txt")
    result = await store.epics.resume(epic_id, approve=job.id)
    now = await store.epics.view(CLIENT, epic_id)
    assert result["status"] == S.EPIC_RUNNING
    assert now["status"] == S.EPIC_RUNNING
    assert now["question"] == ""
    assert now["tasks"][0]["commit"] == sha
    assert await head(store, epic_id) == sha
    assert now["tasks"][1]["job_id"] is not None


async def test_approve_of_last_task_merges_and_starts_final_run(store):
    tasks = review_plan(2, review_index=1)
    view = await submit(store, tasks)
    epic_id = view["id"]
    first = await claim(store)
    await executor_finishes(store, first.id, name="r0.txt")
    last = await claim(store)
    assert last.params[S.PARAM_EPIC_INDEX] == 1
    last_sha = await executor_finishes(store, last.id, name="r1.txt")
    now = await store.epics.view(CLIENT, epic_id)
    assert now["status"] == S.EPIC_WAITING_OWNER
    result = await store.epics.resume(epic_id, approve=last.id)
    assert result["status"] == S.EPIC_RUNNING
    assert await head(store, epic_id) == last_sha
    jobs = await store.queue.lookup.list_jobs(CLIENT)
    assert jobs[-1].kind == S.JOB_KIND_TEST


async def test_resume_without_approve_keeps_waiting_question(store):
    tasks = review_plan(2)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    before = await store.epics.view(CLIENT, epic_id)
    branch_before = await head(store, epic_id)
    await store.epics.resume(epic_id)
    assert await store.epics.view(CLIENT, epic_id) == before
    assert await head(store, epic_id) == branch_before


async def test_wrong_approve_names_both_jobs_and_changes_nothing(store):
    tasks = review_plan(2)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    before = await store.epics.view(CLIENT, epic_id)
    with pytest.raises(HubError) as info:
        await store.epics.resume(epic_id, approve="zzzzzz")
    assert info.value.phrase.key == "epic_approve_wrong"
    assert job.id in str(info.value)
    assert "zzzzzz" in str(info.value)
    assert await store.epics.view(CLIENT, epic_id) == before


async def test_approve_of_already_approved_job_is_wrong(store):
    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    await store.epics.resume(epic_id, approve=job.id)
    approved = await store.epics.view(CLIENT, epic_id)
    with pytest.raises(HubError) as info:
        await store.epics.resume(epic_id, approve=job.id)
    assert info.value.phrase.key == "epic_approve_wrong"
    assert await store.epics.view(CLIENT, epic_id) == approved


async def test_approve_of_job_returned_to_work_is_wrong(store):
    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    await store.queue.post_from_client(
        CLIENT, job.id, S.MSG_RESUME, {S.PAYLOAD_TEXT: "замечания"}
    )
    before = await store.epics.view(CLIENT, epic_id)
    assert before["status"] == S.EPIC_RUNNING
    with pytest.raises(HubError) as info:
        await store.epics.resume(epic_id, approve=job.id)
    assert info.value.phrase.key == "epic_approve_wrong"
    assert await store.epics.view(CLIENT, epic_id) == before


async def test_approve_of_task_without_review_is_wrong(store):
    tasks = review_plan(3, review_index=2)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    current = await claim(store)
    assert current.params[S.PARAM_EPIC_INDEX] == 1
    before = await store.epics.view(CLIENT, epic_id)
    assert before["tasks"][1]["job_id"] == current.id
    with pytest.raises(HubError) as info:
        await store.epics.resume(epic_id, approve=current.id)
    assert info.value.phrase.key == "epic_approve_wrong"
    assert await store.epics.view(CLIENT, epic_id) == before


async def test_approve_after_stop_merges_and_continues(store):
    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    sha = await executor_finishes(store, job.id, name="r.txt")
    assert (await store.epics.stop(epic_id))["status"] == S.EPIC_STOPPED
    await store.epics.resume(epic_id, approve=job.id)
    now = await store.epics.view(CLIENT, epic_id)
    assert now["status"] == S.EPIC_RUNNING
    assert now["tasks"][0]["commit"] == sha
    assert now["tasks"][1]["job_id"] is not None


async def test_approve_of_done_epic_is_refused(store):
    tasks = review_plan(1)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    await store.epics.resume(epic_id, approve=job.id)
    await final_run_ends(store)
    assert (await store.epics.view(CLIENT, epic_id))["status"] == S.EPIC_DONE
    with pytest.raises(HubError, match="завершён"):
        await store.epics.resume(epic_id, approve=job.id)


async def test_returned_job_is_requeued_and_waits_again_with_new_message(store):
    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    await executor_finishes(store, job.id, name="r.txt")
    question = (await store.epics.view(CLIENT, epic_id))["question"]
    await store.queue.post_from_client(
        CLIENT, job.id, S.MSG_RESUME, {S.PAYLOAD_TEXT: "замечания"}
    )
    now = await store.epics.view(CLIENT, epic_id)
    assert now["status"] == S.EPIC_RUNNING
    assert now["question"] == ""
    assert now["tasks"][1]["job_id"] is None
    assert (await store.queue.lookup.get_job(job.id)).status == S.STATUS_QUEUED
    again = await claim(store)
    assert again.id == job.id
    await executor_finishes(store, job.id, name="r.txt")
    second = await store.epics.view(CLIENT, epic_id)
    assert second["status"] == S.EPIC_WAITING_OWNER
    assert second["question"] == question
    assert len(await waiting_messages(store)) == 2


async def test_mcp_epic_resume_passes_approve(store):
    from sa_home_devlab.hub import mcp_core, mcp_epics

    tasks = review_plan(3)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    sha = await executor_finishes(store, job.id, name="r.txt")
    ctx = mcp_core.Context(store, CLIENT)
    result = await mcp_epics.epic_resume(ctx, epic_id, approve=job.id)
    assert result["status"] == S.EPIC_RUNNING
    assert (await store.epics.view(CLIENT, epic_id))["tasks"][0]["commit"] == sha


async def test_conflicting_merge_with_review_waits_for_owner(store):
    tasks = review_plan(2)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    base = await git(store, "rev-parse", S.HEADS_REF_PREFIX + BASE)
    await git(
        store,
        "update-ref",
        S.HEADS_REF_PREFIX + view["branch"],
        await commit(store, base, "a.txt", "left"),
    )
    await executor_finishes(store, job.id, name="a.txt", parent=base, content="right")
    before = await waiting_messages(store)
    await store.epics.resume(epic_id, approve=job.id)
    now = await store.epics.view(CLIENT, epic_id)
    question = now["question"]
    assert now["status"] == S.EPIC_WAITING_OWNER
    assert "слить" in question
    assert now["tasks"][1]["job_id"] is None
    after = await waiting_messages(store)
    assert len(after) == len(before) + 1
    assert after[-1].payload[S.PAYLOAD_TEXT] == question


async def test_wrong_approve_when_no_job_waits_has_english_text_without_cyrillic(store):
    from sa_home_devlab.hub.tool_texts import load_catalog

    tasks = review_plan(3, review_index=0)
    view = await submit(store, tasks)
    epic_id = view["id"]
    job = await claim(store)
    before = await store.epics.view(CLIENT, epic_id)
    with pytest.raises(HubError) as info:
        await store.epics.resume(epic_id, approve=job.id)
    assert info.value.phrase.key == "epic_approve_wrong"
    english = info.value.phrase.render(load_catalog("en"))
    assert not any("\u0400" <= char <= "\u04ff" for char in english)
    assert await store.epics.view(CLIENT, epic_id) == before
