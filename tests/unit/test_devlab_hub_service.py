from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.store import HubStore


@pytest.fixture
async def store(tmp_path):
    hub_store = HubStore(tmp_path)
    await hub_store.open()
    yield hub_store
    await hub_store.close()


@pytest.fixture
async def service(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    return HubService(store, FakeNodes())


def test_task_title_import():
    from sa_home_devlab.hub.service import task_title
    assert callable(task_title)


@pytest.mark.parametrize(
    ("task", "title"),
    [("# Цель\nтекст", "Цель"), ("\n\n## Второй\n", "Второй"), ("", ""), ("x" * 200, "x" * 120)],
)
def test_task_title(task, title):
    from sa_home_devlab.hub.service import task_title
    assert task_title(task) == title


def test_token_actions_exist():
    from sa_home_devlab.hub.service import TOKEN_ACTIONS
    assert isinstance(TOKEN_ACTIONS, tuple)
    assert len(TOKEN_ACTIONS) == 2


def test_owner_actions_exist():
    from sa_home_devlab.hub.service import OWNER_ACTIONS
    assert isinstance(OWNER_ACTIONS, tuple)
    assert len(OWNER_ACTIONS) == 6


async def test_issue_and_revoke_through_service(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    issued = await service.run_command(
        protocol.ACTION_ISSUE_TOKEN, {"name": "pc", "role": protocol.ROLE_CLIENT}
    )
    assert (await store.authenticate(issued["token"])).role == protocol.ROLE_CLIENT
    assert (await service.get_state())["active_tokens"] == 1
    await service.run_command(protocol.ACTION_REVOKE_TOKEN, {"name": "pc"})
    assert await store.authenticate(issued["token"]) is None
    reissued = await service.run_command(
        protocol.ACTION_ISSUE_TOKEN, {"name": "pc", "role": protocol.ROLE_GATEWAY}
    )
    assert reissued["token"] != issued["token"]


@pytest.mark.parametrize(
    ("action", "args"),
    [
        (protocol.ACTION_ISSUE_TOKEN, {"name": "pc", "role": "root"}),
        (protocol.ACTION_ISSUE_TOKEN, {"name": "", "role": protocol.ROLE_CLIENT}),
        (protocol.ACTION_REVOKE_TOKEN, {"name": "nobody"}),
    ],
)
async def test_service_rejects_bad_requests(store, action, args):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    with pytest.raises(HubError):
        await service.run_command(action, args)


async def test_duplicate_active_name_rejected(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    args = {"name": "pc", "role": protocol.ROLE_CLIENT}
    await service.run_command(protocol.ACTION_ISSUE_TOKEN, args)
    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_ISSUE_TOKEN, args)


async def test_node_directory_protocol():
    from sa_home_devlab.hub.nodes import NodeDirectory
    
    class FakeNodes:
        async def addresses(self):
            return {"node1": frozenset({"192.168.1.1"})}
    
    nodes = FakeNodes()
    assert isinstance(nodes, NodeDirectory)
    result = await nodes.addresses()
    assert "node1" in result


async def test_owner_inbox_empty(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    result = await service.run_command(protocol.ACTION_OWNER_INBOX, {"since": 0})
    assert result[protocol.FIELD_MESSAGES] == []
    assert result[protocol.FIELD_CURSOR] == 0


async def test_owner_inbox_with_messages(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.post_from_executor(job.id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "Question?"})
    
    result = await service.run_command(protocol.ACTION_OWNER_INBOX, {"since": 0})
    assert len(result[protocol.FIELD_MESSAGES]) == 1
    msg = result[protocol.FIELD_MESSAGES][0]
    assert msg[protocol.FIELD_JOB][protocol.FIELD_TITLE] == "Task"
    assert result[protocol.FIELD_CURSOR] > 0


async def test_owner_inbox_with_limit(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    
    for i in range(3):
        await queue.post_from_executor(job.id, protocol.MSG_STEP_DONE, {protocol.PAYLOAD_TEXT: f"Step {i}"})
    
    result = await service.run_command(protocol.ACTION_OWNER_INBOX, {"since": 0, "limit": 2})
    assert len(result[protocol.FIELD_MESSAGES]) == 2


async def test_owner_inbox_rejects_zero_limit(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_OWNER_INBOX, {"since": 0, "limit": 0})


async def test_owner_job_not_found(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    
    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_OWNER_JOB, {"id": "nonexistent"})


async def test_owner_job_with_question(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task Title\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.post_from_executor(job.id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "First?"})
    await queue.post_from_client("client1", job.id, protocol.MSG_ANSWER, {protocol.PAYLOAD_TEXT: "Answer"})
    await queue.post_from_executor(job.id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "Second?"})
    
    view = await service.run_command(protocol.ACTION_OWNER_JOB, {"id": job.id})
    assert view[protocol.FIELD_QUESTION] == "Second?"
    assert view[protocol.FIELD_TITLE] == "Task Title"
    assert view[protocol.FIELD_STATUS] == protocol.STATUS_WAITING_OWNER
    assert protocol.FIELD_TASK not in view


async def test_owner_task_returns_full_text(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task Title\nFull body text")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.post_from_executor(job.id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "?"})
    
    result = await service.run_command(protocol.ACTION_OWNER_TASK, {"id": job.id})
    assert result[protocol.FIELD_ID] == job.id
    assert result[protocol.FIELD_TITLE] == "Task Title"
    assert result[protocol.FIELD_TASK] == "# Task Title\nFull body text"


async def test_owner_task_not_found(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    
    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_OWNER_TASK, {"id": "nonexistent"})


async def test_owner_post_answer(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.post_from_executor(job.id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "?"})
    
    result = await service.run_command(
        protocol.ACTION_OWNER_POST,
        {"id": job.id, "kind": protocol.MSG_ANSWER, "text": "Do it"}
    )
    assert result[protocol.FIELD_STATUS] == protocol.STATUS_RUNNING
    assert result[protocol.FIELD_SEQ] > 0


async def test_owner_post_resume_with_model(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.post_from_executor(job.id, protocol.MSG_FAILED, {})
    
    result = await service.run_command(
        protocol.ACTION_OWNER_POST,
        {"id": job.id, "kind": protocol.MSG_RESUME, "model": "model2"}
    )
    assert result[protocol.FIELD_STATUS] == protocol.STATUS_QUEUED
    updated_job = await queue.lookup.get_job(job.id)
    assert updated_job.model == "model2"


async def test_owner_post_stop(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    
    result = await service.run_command(
        protocol.ACTION_OWNER_POST,
        {"id": job.id, "kind": protocol.MSG_STOP}
    )
    assert result[protocol.FIELD_STATUS] == protocol.STATUS_STOPPED


@pytest.mark.parametrize(
    ("args", "should_fail"),
    [
        ({"kind": protocol.MSG_ANSWER, "text": "  "}, True),
        ({"kind": protocol.MSG_ANSWER, "text": "x"}, False),
        ({"kind": protocol.MSG_STARTED}, True),
        ({"kind": protocol.MSG_RESUME, "model": ""}, True),
    ],
)
async def test_owner_post_rejects_bad_requests(store, args, should_fail):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    job = await queue.submit("client1", "demo", "model1", "# Task\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.post_from_executor(job.id, protocol.MSG_QUESTION, {protocol.PAYLOAD_TEXT: "?"})
    
    if should_fail:
        with pytest.raises(HubError):
            await service.run_command(protocol.ACTION_OWNER_POST, {"id": job.id, **args})
    else:
        result = await service.run_command(protocol.ACTION_OWNER_POST, {"id": job.id, **args})
        assert result[protocol.FIELD_SEQ] > 0


async def test_owner_jobs_empty(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    result = await service.run_command(protocol.ACTION_OWNER_JOBS, {})
    assert result[protocol.FIELD_JOBS] == []
    assert result[protocol.FIELD_TOTAL] == 0
    assert result[protocol.FIELD_OFFSET] == 0


async def test_owner_jobs_with_pagination(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    await queue.submit("client1", "demo", "model1", "# Task 1\nBody")
    await queue.submit("client2", "demo", "model2", "# Task 2\nBody")
    await queue.dispatch.claim("executor1", ["model1"])
    await queue.dispatch.claim("executor1", ["model2"])
    
    result = await service.run_command(protocol.ACTION_OWNER_JOBS, {})
    assert len(result[protocol.FIELD_JOBS]) == 2
    assert result[protocol.FIELD_TOTAL] == 2
    
    page = await service.run_command(protocol.ACTION_OWNER_JOBS, {"offset": 1, "limit": 1})
    assert len(page[protocol.FIELD_JOBS]) == 1
    assert page[protocol.FIELD_TOTAL] == 2


async def test_owner_jobs_rejects_zero_limit(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    queue = store.queue
    await queue.projects.add("demo")
    
    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_OWNER_JOBS, {"limit": 0})


async def test_describe_method(store):
    from sa_home_devlab.hub.service import HubService
    
    class FakeNodes:
        async def addresses(self):
            return {}
    
    service = HubService(store, FakeNodes())
    description = service.describe()
    
    assert description is not None
    issue_action = description.find_action(protocol.ACTION_ISSUE_TOKEN)
    assert issue_action is not None
    
    revoke_action = description.find_action(protocol.ACTION_REVOKE_TOKEN)
    assert revoke_action is not None

    unlock_action = description.find_action(protocol.ACTION_QUOTA_UNLOCK)
    assert unlock_action is not None


async def test_quota_unlock_known_and_unknown_model(store):
    from datetime import date

    from sa_home_devlab.hub.service import HubService

    class FakeNodes:
        async def addresses(self):
            return {}

    day = date(2026, 6, 15)
    store._today = lambda: day
    service = HubService(store, FakeNodes())
    token = await store.issue_token("exec1", protocol.ROLE_EXECUTOR)
    principal = await store.authenticate(token)
    await store.heartbeat(
        principal,
        {
            protocol.FIELD_MODELS: [
                {protocol.MODEL_NAME: "cli-one", protocol.MODEL_KIND: protocol.MODEL_KIND_EXTERNAL},
                {protocol.MODEL_NAME: "model-small", protocol.MODEL_KIND: protocol.MODEL_KIND_LLAMACPP},
            ]
        },
    )
    await store._db.conn.execute(
        "UPDATE heartbeats SET seen = '2020-01-01T00:00:00+00:00' WHERE name = 'exec1'"
    )
    await store._db.conn.commit()

    result = await service.run_command(
        protocol.ACTION_QUOTA_UNLOCK, {protocol.FIELD_MODEL: "cli-one"}
    )
    assert result == {protocol.FIELD_MODEL: "cli-one", protocol.FIELD_DAY: "2026-06-15"}
    assert await store.quota_unlocked() == {"cli-one": "2026-06-15"}

    store._today = lambda: date(2026, 6, 16)
    assert await store.quota_unlocked() == {}

    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_QUOTA_UNLOCK, {protocol.FIELD_MODEL: "model-small"})

    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_QUOTA_UNLOCK, {protocol.FIELD_MODEL: "no-such"})

    with pytest.raises(HubError):
        await service.run_command(protocol.ACTION_QUOTA_UNLOCK, {protocol.FIELD_MODEL: ""})
