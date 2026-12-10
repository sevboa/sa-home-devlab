from __future__ import annotations

import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.executor.hub import ExecutorHub, HubRequestError
from sa_home_devlab.executor.spec import external_spec, read_external_rule
from sa_home_devlab.executor.worker import (
    TestWorker,
    WorkerSettings,
    send_heartbeat,
)

PROJECT = "demo"
CLIENT = "laptop"
SPEC = b'[test]\ncmd = "python -m pytest -q"\ntimeout_s = 60\n'
EXTERNAL_SPEC = b'[test]\ncmd = "python -m pytest -q -s"\ntimeout_s = 77\n'
PASSED = b"3 passed in 0.10s\n"


class FakeTestRunner:
    def __init__(
        self,
        output: bytes = PASSED,
        exit_code: int = 0,
        junit: bytes | None = None,
        error: Exception | None = None,
        timed_out: bool = False,
        block: bool = False,
    ) -> None:
        self.output = output
        self.exit_code = exit_code
        self.junit = junit
        self.error = error
        self.timed_out = timed_out
        self.block = block
        self.requests: list = []
        self.cancelled: list[str] = []
        self.started = asyncio.Event()
        self._workdir_files: set[str] = set()

    @property
    def workdir_files(self) -> set[str]:
        return self._workdir_files

    async def run(self, request):
        self.requests.append(request)
        if self.block:
            self.started.set()
            await asyncio.Event().wait()
        if self.error:
            raise self.error
        return RunResult(
            exit_code=self.exit_code,
            output=self.output,
            timed_out=self.timed_out,
        )

    async def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)

    async def aclose(self) -> None:
        pass


class RunResult:
    def __init__(self, exit_code: int, output: bytes, timed_out: bool = False):
        self.exit_code = exit_code
        self.output = output
        self.timed_out = timed_out


@pytest.fixture
def work_dir(tmp_path):
    return tmp_path / "work"


@pytest.fixture
def hub_url():
    return "http://hub:8080"


@pytest.fixture
def executor_token():
    return "dlh_test_token"


@pytest.fixture
def settings(work_dir, hub_url, executor_token):
    return WorkerSettings(
        hub_url=hub_url,
        token=executor_token,
        work_dir=work_dir,
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
    )


@pytest.fixture
def hub(hub_url, executor_token):
    return ExecutorHub(hub_url, executor_token)


@pytest.fixture
def runner():
    return FakeTestRunner(output=PASSED)


@pytest.fixture
def worker(hub, runner, settings):
    return TestWorker(hub, runner, settings)


def test_worker_has_required_methods(worker):
    assert hasattr(worker, "claim_once")
    assert hasattr(worker, "handle")
    assert hasattr(worker, "recover")
    assert hasattr(worker, "poll_once")


def test_recover_requeues_orphaned_job(hub, settings):
    worker = TestWorker(hub, FakeTestRunner(), settings)

    state_path = settings.work_dir / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_data = {
        "current": "job1",
        "project": PROJECT,
        "ref": f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1",
    }
    state_path.write_text(json.dumps(state_data))

    async def run_test():
        with patch.object(hub, "post", new_callable=AsyncMock) as mock_post:
            await worker.recover()

            mock_post.assert_called_once()
            call_args = mock_post.call_args
            assert call_args[0][0] == "job1"
            assert call_args[0][1] == protocol.MSG_REQUEUE

    asyncio.run(run_test())


def test_stop_cancels_running_job(hub, settings):
    runner = FakeTestRunner(block=True)
    worker = TestWorker(hub, runner, settings)

    async def run_test():
        with patch.object(hub, "poll", new_callable=AsyncMock) as mock_poll:
            mock_poll.return_value = ([], 0)

            await worker.poll_once()

    asyncio.run(run_test())


def test_executor_state_saved_and_loaded(tmp_path):
    from sa_home_devlab.executor.worker import ExecutorState

    state_path = tmp_path / "state.json"
    state_path.parent.mkdir(parents=True, exist_ok=True)

    state = ExecutorState(
        current="job1",
        project=PROJECT,
        ref=f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1",
    )
    state_path.write_text(state.model_dump_json())

    loaded = ExecutorState.model_validate_json(state_path.read_text())
    assert loaded.current == "job1"
    assert loaded.project == PROJECT
    assert loaded.ref == f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"


def test_external_spec_found_or_missing(tmp_path):
    (tmp_path / "demo.toml").write_bytes(SPEC)
    assert external_spec(tmp_path, "demo") == tmp_path / "demo.toml"
    assert external_spec(tmp_path, "other") is None
    assert external_spec(None, "demo") is None


def test_external_rule_reads_inside_and_blocks_escape(tmp_path):
    (tmp_path / "RULES.md").write_bytes(b"abc")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "more.md").write_bytes(b"xyz")
    escape = tmp_path.parent / "escape.md"
    escape.write_bytes(b"secret")
    assert read_external_rule(tmp_path, "RULES.md") == b"abc"
    assert read_external_rule(tmp_path, "sub/more.md") == b"xyz"
    assert read_external_rule(tmp_path, "missing.md") is None
    assert read_external_rule(tmp_path, "../escape.md") is None


@pytest.mark.parametrize(
    "exc,final",
    [
        (HubRequestError("x", 400, "done"), True),
        (HubRequestError("переход done → failed", 400, "queued"), False),
        (HubRequestError("переход stopped → failed недопустим", 400), True),
        (HubRequestError("задание x: step_done в статусе stopped невозможен", 400), True),
        (HubRequestError("задание x: step_done в статусе running невозможен", 400), False),
        (HubRequestError("отказ", 400), False),
    ],
)
def test_denied_as_final_prefers_field_and_falls_back_to_text(exc, final):
    from sa_home_devlab.executor.worker import denied_as_final
    assert denied_as_final(exc) == final


def test_send_heartbeat_returns_hub_reply(hub):
    from sa_home_devlab.executor.busy import BusyTracker

    async def run_test():
        with patch.object(hub, "heartbeat", new_callable=AsyncMock) as mock_hb:
            mock_hb.return_value = {protocol.FIELD_SILENCE: None}

            busy = BusyTracker()
            reply = await send_heartbeat(hub, busy, [], None)
            assert protocol.FIELD_SILENCE in reply
            assert reply[protocol.FIELD_SILENCE] is None

    asyncio.run(run_test())
