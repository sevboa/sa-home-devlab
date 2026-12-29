from __future__ import annotations

import asyncio

import pytest
from aiohttp.test_utils import TestClient, TestServer

from sa_home_devlab import protocol
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.runner import JUNIT_FILE, RunRequest, RunResult
from sa_home_devlab.executor.worker import TestWorker, WorkerSettings
from sa_home_devlab.hub.app import build_hub_app
from sa_home_devlab.hub.store import HubStore
from tests.unit.support.agent_fakes import FakeNodes
from tests.unit.test_devlab_e2e import Mcp
from tests.unit.test_devlab_git import arun_git, auth, run_git

PROJECT = "demo"
CLIENT = "laptop"
SPEC = b'[test]\ncmd = "python -m pytest -q -n auto"\ntimeout_s = 60\n'
UNIT_SPEC = b'[test]\ncmd = "python -m unittest discover -v"\ntimeout_s = 60\n'

TEST_A = "tests/unit/test_a.py::test_b"
TEST_C = "tests/unit/test_a.py::test_c"
FIRST_FAILURE = {"name": TEST_A, "excerpt": "assert 1 == 2"}
SECOND_FAILURE = {"name": TEST_C, "excerpt": "boom c"}

ONE_FAILED = b"FAILED tests/unit/test_a.py::test_b - assert 1 == 2\n1 failed in 0.10s\n"
TWO_FAILED = (
    b"FAILED tests/unit/test_a.py::test_b - assert 1 == 2\n"
    b"FAILED tests/unit/test_a.py::test_c - boom c\n"
    b"2 failed in 0.10s\n"
)
RERUN_PASSED_A = b"1 passed in 0.05s\n"
RERUN_TWO = b"FAILED tests/unit/test_a.py::test_c - boom c\n1 failed, 1 passed in 0.05s\n"
RERUN_TIMED_OUT = RunResult(-9, b"slow rerun", timed_out=True)
GREEN = b"2 passed in 0.10s\n"
SIX_FAILED = (
    b"".join(f"FAILED tests/unit/test_a.py::test_{i} - boom\n".encode() for i in range(1, 7))
    + b"6 failed in 0.10s\n"
)
COLLECTION_ERROR = b"ERROR tests/unit/test_broken.py - ImportError: boom\n1 passed, 1 error in 0.01s\n"
UNIT_FAILED = b"FAILED tests/unit/test_a.py::test_b - boom\n1 failed in 0.01s\n"

JUNIT_RUN_FIRST = (
    b'<testsuites><testsuite name="pytest" tests="5" failures="2" errors="0">'
    b'<testcase classname="tests.unit.test_a.TestX" name="test_b[1-a/b]">'
    b'<failure message="assert 1 == 2">assert 1 == 2</failure></testcase>'
    b'<testcase classname="tests.unit.test_a" name="test_c">'
    b'<failure message="boom c">boom c</failure></testcase>'
    b'<testcase classname="tests.unit.test_a" name="test_a"/>'
    b'<testcase classname="tests.unit.test_a" name="test_d"/>'
    b'<testcase classname="tests.unit.test_a" name="test_e"/>'
    b"</testsuite></testsuites>"
)
JUNIT_RUN_RERUN = (
    b'<testsuites><testsuite name="pytest" tests="2" failures="1" errors="0">'
    b'<testcase classname="tests.unit.test_a.TestX" name="test_b[1-a/b]"/>'
    b'<testcase classname="tests.unit.test_a" name="test_c">'
    b'<failure message="boom c">boom c</failure></testcase>'
    b"</testsuite></testsuites>"
)
OUTPUT_RUN_FIRST = (
    b"FAILED tests/unit/test_a.py::TestX::test_b[1-a/b] - assert 1 == 2\n"
    b"FAILED tests/unit/test_a.py::test_c - boom c\n"
    b"3 passed, 2 failed in 0.10s\n"
)
OUTPUT_RUN_RERUN = b"FAILED tests/unit/test_a.py::test_c - boom c\n1 failed, 1 passed in 0.05s\n"


class ScriptedTestRunner:
    def __init__(self, *results: RunResult) -> None:
        self.results = list(results)
        self.requests: list[RunRequest] = []

    async def run(self, request) -> RunResult:
        self.requests.append(request)
        return self.results.pop(0)

    async def cancel(self, job_id: str) -> None:
        pass

    async def aclose(self) -> None:
        pass


class JunitWritingRunner(ScriptedTestRunner):
    def __init__(self, *runs: tuple[RunResult, bytes]) -> None:
        super().__init__(*(result for result, _ in runs))
        self.junits = [junit for _, junit in runs]

    async def run(self, request) -> RunResult:
        self.requests.append(request)
        result = self.results.pop(0)
        (request.workdir / JUNIT_FILE).write_bytes(self.junits[len(self.requests) - 1])
        return result


def run(exit_code: int, output: bytes) -> RunResult:
    return RunResult(exit_code, output)


class Env:
    def __init__(
        self, client: TestClient, store: HubStore, tmp_path, client_token: str, executor_token: str
    ) -> None:
        self.client = client
        self.store = store
        self.tmp_path = tmp_path
        self.client_token = client_token
        self.executor_token = executor_token
        self.mcp = Mcp(client, client_token)
        self.hubs: list[ExecutorHub] = []

    async def start(self) -> None:
        added = await self.mcp.call(protocol.TOOL_PROJECT_ADD, name=PROJECT)
        self.git_url = str(self.client.make_url(added["git_path"]))

    async def push(self, branch: str, files: dict[str, bytes]) -> str:
        work = self.tmp_path / f"snap-{branch.replace('/', '-')}"
        work.mkdir()
        run_git(work, "init", "-q", "-b", "main")
        for name, data in files.items():
            (work / name).write_bytes(data)
        run_git(work, "add", "-A")
        run_git(work, "commit", "-q", "-m", "snap")
        pushed = await arun_git(
            work,
            *auth(self.client_token),
            "push",
            self.git_url,
            f"main:refs/heads/{branch}",
        )
        assert pushed.returncode == 0, pushed.stderr
        return run_git(work, "rev-parse", "HEAD").stdout.strip()

    async def submit(self, ref: str, **kwargs) -> str:
        data = await self.mcp.call(protocol.TOOL_TEST, project=PROJECT, ref=ref, **kwargs)
        return data["job"]["id"]

    def worker(self, runner) -> TestWorker:
        hub = ExecutorHub(str(self.client.make_url("")).rstrip("/"), self.executor_token)
        self.hubs.append(hub)
        return TestWorker(
            hub,
            runner,
            WorkerSettings(
                hub_url=str(self.client.make_url("")).rstrip("/"),
                token=self.executor_token,
                work_dir=self.tmp_path / "exec",
                poll_interval_s=0.01,
                heartbeat_interval_s=0.01,
            ),
        )

    async def payload(self, job_id: str) -> dict:
        return (await self.store.queue.lookup.last_message(job_id, protocol.MSG_TEST_DONE)).payload

    async def status(self, job_id: str) -> str:
        return (await self.store.queue.lookup.get_job(job_id)).status

    async def inbox_kinds(self) -> list[str]:
        return [message.kind for message in await self.store.queue.inbox.for_client(CLIENT)]


@pytest.fixture
async def env(tmp_path):
    (tmp_path / "hub").mkdir()
    store = HubStore(tmp_path / "hub")
    await store.open()
    client_token = await store.issue_token(CLIENT, protocol.ROLE_CLIENT)
    executor_token = await store.issue_token("pc", protocol.ROLE_EXECUTOR)
    async with TestClient(TestServer(build_hub_app(store, FakeNodes()))) as client:
        env = Env(client, store, tmp_path, client_token, executor_token)
        await env.start()
        yield env
        for hub in env.hubs:
            await hub.close()
    await store.close()


async def claim(env, runner, spec: bytes = SPEC):
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"
    await env.push(ref, {".devlab.toml": spec})
    job_id = await env.submit(ref)
    worker = env.worker(runner)
    assert await worker.claim_once()
    return job_id, worker, runner


async def test_rerun_moves_one_failed_test_to_passed(env):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, ONE_FAILED), run(0, RERUN_PASSED_A)))
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_EXIT_CODE] == 0
    assert payload[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 1,
        protocol.SUMMARY_FAILED: 0,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
        "flaky": 1,
    }
    assert payload[protocol.PAYLOAD_FAILURES] == []
    assert payload["flaky"] == [FIRST_FAILURE]


async def test_rerun_keeps_test_that_failed_both_times(env):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, TWO_FAILED), run(1, RERUN_TWO)))
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_EXIT_CODE] == 1
    assert payload[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 1,
        protocol.SUMMARY_FAILED: 1,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
        "flaky": 1,
    }
    assert payload[protocol.PAYLOAD_FAILURES] == [SECOND_FAILURE]
    assert payload["flaky"] == [FIRST_FAILURE]


async def test_rerun_argv_drops_xdist_and_carries_failed_ids(env):
    runner = ScriptedTestRunner(run(1, ONE_FAILED), run(0, RERUN_PASSED_A))
    job_id, _, _ = await claim(env, runner)
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_EXIT_CODE] == 0
    first, rerun = runner.requests
    assert first.argv == (
        "python",
        "-m",
        "pytest",
        "-q",
        "-n",
        "auto",
        "--junitxml=.devlab-junit.xml",
    )
    assert rerun.argv == ("python", "-m", "pytest", "-q", TEST_A, "--junitxml=.devlab-junit.xml")
    assert rerun.workdir == first.workdir


@pytest.mark.parametrize(
    ("first", "exit_code"),
    [
        (run(0, GREEN), 0),
        (run(1, SIX_FAILED), 1),
        (run(1, COLLECTION_ERROR), 1),
        (RunResult(-9, b"slow", timed_out=True), 124),
    ],
)
async def test_rerun_is_skipped_when_it_is_not_useful(env, first, exit_code):
    runner = ScriptedTestRunner(first)
    job_id, _, _ = await claim(env, runner)
    payload = await env.payload(job_id)

    assert len(runner.requests) == 1
    assert payload[protocol.PAYLOAD_EXIT_CODE] == exit_code
    assert payload[protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_FLAKY] == 0
    assert payload["flaky"] == []


async def test_rerun_is_skipped_when_command_is_not_pytest(env):
    runner = ScriptedTestRunner(run(1, UNIT_FAILED))
    job_id, _, _ = await claim(env, runner, UNIT_SPEC)
    payload = await env.payload(job_id)

    assert len(runner.requests) == 1
    assert payload[protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_FAILED] == 1
    assert payload[protocol.PAYLOAD_SUMMARY][protocol.SUMMARY_FLAKY] == 0
    assert payload["flaky"] == []


async def test_rerun_timeout_keeps_first_result(env):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, ONE_FAILED), RERUN_TIMED_OUT))
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_EXIT_CODE] == 1
    assert payload[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 0,
        protocol.SUMMARY_FAILED: 1,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
        "flaky": 0,
    }
    assert payload[protocol.PAYLOAD_FAILURES] == [FIRST_FAILURE]
    assert payload["flaky"] == []


class RerunStopRunner(ScriptedTestRunner):
    def __init__(self, *results: RunResult) -> None:
        super().__init__(*results)
        self.second_started = asyncio.Event()
        self.finished = asyncio.Event()
        self._release = asyncio.Event()
        self.cancelled: list[str] = []

    async def run(self, request) -> RunResult:
        self.requests.append(request)
        if len(self.requests) == 1:
            await asyncio.sleep(0.2)
        else:
            self.second_started.set()
            await self._release.wait()
        return self.results.pop(0)

    async def cancel(self, job_id: str) -> None:
        self.cancelled.append(job_id)
        self._release.set()


async def test_stop_during_rerun_stops_job(env):
    runner = RerunStopRunner(run(1, ONE_FAILED), run(0, RERUN_PASSED_A), run(0, RERUN_PASSED_A))
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(runner)

    running = asyncio.create_task(worker.claim_once())
    async with asyncio.timeout(20):
        await runner.second_started.wait()
    await env.mcp.call(protocol.TOOL_STOP, id=job_id)
    await worker.poll_once()
    runner._release.set()
    await asyncio.wait_for(running, timeout=10)

    assert len(runner.requests) == 2
    assert runner.cancelled == [job_id]
    assert await env.status(job_id) == protocol.STATUS_STOPPED
    kinds = await env.inbox_kinds()
    assert protocol.MSG_STOPPED in kinds
    assert protocol.MSG_TEST_DONE not in kinds


async def test_rerun_reads_junit_from_workdir(env):
    runner = JunitWritingRunner(
        (run(1, OUTPUT_RUN_FIRST), JUNIT_RUN_FIRST),
        (run(0, OUTPUT_RUN_RERUN), JUNIT_RUN_RERUN),
    )
    job_id, _, _ = await claim(env, runner)
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 4,
        protocol.SUMMARY_FAILED: 1,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
        "flaky": 1,
    }
    assert payload[protocol.PAYLOAD_FAILURES] == [
        {"name": "tests.unit.test_a::test_c", "excerpt": "boom c"}
    ]
    assert payload["flaky"] == [
        {"name": "tests/unit/test_a.py::TestX::test_b[1-a/b]", "excerpt": "assert 1 == 2"}
    ]
    junit_log = await env.mcp.call(protocol.TOOL_TEST_LOG, id=job_id, file=protocol.LOG_FILE_JUNIT)

    assert junit_log["text"] == JUNIT_RUN_FIRST.decode()


async def test_output_log_contains_both_runs(env):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, ONE_FAILED), run(0, RERUN_PASSED_A)))
    log = await env.mcp.call(protocol.TOOL_TEST_LOG, id=job_id)

    assert ONE_FAILED.decode() in log["text"]
    assert RERUN_PASSED_A.decode() in log["text"]


RERUN_NO_SUMMARY = b"Error: network\n"
RERUN_SKIPPED = b"1 skipped in 0.01s\n"
FIRST_TWO_FAILED_ONE_LINE = b"FAILED tests/unit/test_a.py::test_b - assert 1 == 2\n2 failed in 0.10s\n"
SPACED_FIRST = b"FAILED tests/unit/test_a.py::test_b[one two] - boom b\n1 failed in 0.10s\n"
SPACED_RERUN_OUTPUT = b"1 passed in 0.05s\n"
SPACED_JUNIT_FIRST = (
    b'<testsuites><testsuite name="pytest" tests="1" failures="1" errors="0">'
    b'<testcase classname="tests.unit.test_a" name="test_b[one two]">'
    b'<failure message="junit boom">junit boom</failure></testcase>'
    b"</testsuite></testsuites>"
)
SPACED_JUNIT_RERUN = (
    b'<testsuites><testsuite name="pytest" tests="1" failures="0" errors="0">'
    b'<testcase classname="tests.unit.test_a" name="test_b[one two]"/>'
    b"</testsuite></testsuites>"
)


@pytest.mark.parametrize(
    ("rerun",),
    [(RunResult(1, RERUN_NO_SUMMARY),), (run(0, RERUN_SKIPPED),)],
)
async def test_rerun_without_real_results_keeps_first_result(env, rerun):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, ONE_FAILED), rerun))
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_EXIT_CODE] == 1
    assert payload[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 0,
        protocol.SUMMARY_FAILED: 1,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
        "flaky": 0,
    }
    assert payload[protocol.PAYLOAD_FAILURES] == [FIRST_FAILURE]
    assert payload[protocol.PAYLOAD_FLAKY] == []


async def test_rerun_skipped_when_failed_lines_disagree_with_summary(env):
    runner = ScriptedTestRunner(run(1, FIRST_TWO_FAILED_ONE_LINE), run(0, RERUN_PASSED_A))
    job_id, _, _ = await claim(env, runner)
    payload = await env.payload(job_id)

    assert len(runner.requests) == 1
    assert payload[protocol.PAYLOAD_EXIT_CODE] == 1
    assert payload[protocol.PAYLOAD_SUMMARY] == {
        protocol.SUMMARY_PASSED: 0,
        protocol.SUMMARY_FAILED: 2,
        protocol.SUMMARY_ERRORS: 0,
        protocol.SUMMARY_SKIPPED: 0,
        "flaky": 0,
    }
    assert payload[protocol.PAYLOAD_FLAKY] == []


async def test_stop_during_first_run_skips_rerun(env):
    runner = RerunStopRunner(run(1, ONE_FAILED))
    ref = f"{protocol.TEST_BRANCH_PREFIX}{CLIENT}/1"
    await env.push(ref, {".devlab.toml": SPEC})
    job_id = await env.submit(ref)
    worker = env.worker(runner)

    running = asyncio.create_task(worker.claim_once())
    async with asyncio.timeout(20):
        await asyncio.sleep(0.1)
        await env.mcp.call(protocol.TOOL_STOP, id=job_id)
        await worker.poll_once()
    await asyncio.wait_for(running, timeout=10)

    assert len(runner.requests) == 1
    assert runner.cancelled == [job_id]
    assert await env.status(job_id) == protocol.STATUS_STOPPED
    kinds = await env.inbox_kinds()
    assert protocol.MSG_STOPPED in kinds
    assert protocol.MSG_TEST_DONE not in kinds


async def test_rerun_timeout_output_log_contains_both_runs(env):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, ONE_FAILED), RERUN_TIMED_OUT))
    log = await env.mcp.call(protocol.TOOL_TEST_LOG, id=job_id)

    assert ONE_FAILED.decode() in log["text"]
    assert RERUN_TIMED_OUT.output.decode() in log["text"]


async def test_flaky_name_with_space_in_param_matches_failed_line(env):
    runner = JunitWritingRunner(
        (run(1, SPACED_FIRST), SPACED_JUNIT_FIRST),
        (run(0, SPACED_RERUN_OUTPUT), SPACED_JUNIT_RERUN),
    )
    job_id, _, _ = await claim(env, runner)
    payload = await env.payload(job_id)

    assert payload[protocol.PAYLOAD_FLAKY] == [
        {"name": "tests/unit/test_a.py::test_b[one two]", "excerpt": "boom b"}
    ]
    assert payload[protocol.PAYLOAD_FAILURES] == []
    assert payload[protocol.PAYLOAD_EXIT_CODE] == 0


async def test_rerun_header_counts_rerun_not_flaky(env):
    job_id, _, _ = await claim(env, ScriptedTestRunner(run(1, TWO_FAILED), run(1, RERUN_TWO)))
    log = await env.mcp.call(protocol.TOOL_TEST_LOG, id=job_id)

    assert "перезапуск упавших тестов: 2 шт" in log["text"]
