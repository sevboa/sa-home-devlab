from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.agent.prompt_texts import prompt_text
from sa_home_devlab.config import DevlabConfig
from sa_home_devlab.executor import app as executor_app
from sa_home_devlab.executor.routing import MODELS_ANY
from tests.unit.support.fakes import FakeTestRunner
from tests.unit.support.waiting import wait_until

PROMPT_NAME = "plain/intro"
PROMPT_TEXT = "Введение из контента ноды"
PROMPT_KEY = "devlab/prompts/plain/intro.md"
TEST_JOB = "job-test"
ASK_JOB = "job-ask"
AGENT_JOBS = ("job-agent-1", "job-agent-2")
TEST_PROGRESS = {TEST_JOB: 2}
AGENT_PROGRESS = {AGENT_JOBS[0]: 1, AGENT_JOBS[1]: 4}
TEST_LIVE = {TEST_JOB: {"steps": 3}}
AGENT_LIVE = {AGENT_JOBS[0]: {"steps": 5}, AGENT_JOBS[1]: {"steps": 7}}
HEARTBEAT_REPLY = {protocol.FIELD_SILENCE: True, protocol.FIELD_QUEUED: 1}
SWITCH_URL = "http://strata-switch.invalid:8080"


class FakeModels:
    def __call__(self, *args: Any, **kwargs: Any) -> FakeModels:
        return self

    async def close(self) -> None:
        return None


class WorkerStub:
    def __init__(self, settings: Any, jobs: list[str], progress: dict, live: dict) -> None:
        self.settings = settings
        self.held_jobs: list[str] = []
        self._jobs = jobs
        self._progress = progress
        self._live = live
        self.cancelled = False

    def scrub(self, text: str) -> str:
        return text

    @property
    def jobs(self) -> list[str]:
        return list(self._jobs)

    @property
    def progress(self) -> dict[str, int]:
        return dict(self._progress)

    @property
    def live(self) -> dict[str, dict[str, Any]]:
        return dict(self._live)

    async def run(self, heartbeat: bool = True) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    async def run_loops(self, extra: Any = (), heartbeat: bool = True) -> None:
        await self.run(heartbeat=heartbeat)


class Rig:
    def __init__(self, tmp_path, agents: int = 1, **devlab: Any) -> None:
        self.tmp_path = tmp_path
        self.agents_expected = agents
        self.devlab = devlab
        self.testers: list[WorkerStub] = []
        self.askers: list[WorkerStub] = []
        self.kinds_by_dir: dict[Any, tuple[str, ...]] = {}
        self.agents: list[WorkerStub] = []
        self.beats: list[tuple[list[str], dict, dict]] = []
        self.pushes: list[dict] = []
        self.relay_urls: list[str] = []
        self.relay_closes = 0
        self.server_stops = 0
        self.content_keys: list[str] = []
        self.service: asyncio.Task[None] | None = None

    @property
    def exec_dir(self):
        return self.tmp_path / "exec"

    def install(self, monkeypatch) -> None:
        rig = self

        class TestWorkerStub(WorkerStub):
            def __init__(self, hub, runner, settings, busy=None, kinds=()):
                rig.kinds_by_dir[settings.work_dir] = kinds
                if kinds == (protocol.JOB_KIND_ASK,):
                    super().__init__(settings, [ASK_JOB], {}, {})
                    rig.askers.append(self)
                else:
                    super().__init__(settings, [TEST_JOB], TEST_PROGRESS, TEST_LIVE)
                    rig.testers.append(self)

        class AgentWorkerStub(WorkerStub):
            def __init__(self, hub, models, sandboxes, settings, catalog, busy=None):
                index = len(rig.agents)
                super().__init__(
                    settings,
                    [AGENT_JOBS[index]],
                    {AGENT_JOBS[index]: AGENT_PROGRESS[AGENT_JOBS[index]]},
                    {AGENT_JOBS[index]: AGENT_LIVE[AGENT_JOBS[index]]},
                )
                rig.agents.append(self)

        class SilenceRelayStub:
            def __init__(self, url, **kwargs):
                rig.relay_urls.append(url)

            async def push(self, reply):
                rig.pushes.append(dict(reply))

            async def close(self):
                rig.relay_closes += 1

        class ProtoServerStub:
            def __init__(self, socket, service, token=None):
                self.socket = socket
                self.service = service
                self.token = token

            async def start(self):
                return None

            async def stop(self):
                rig.server_stops += 1

        async def send_heartbeat_stub(hub, busy, jobs, progress=None, live=None, held=None):
            rig.beats.append((list(jobs), dict(progress or {}), dict(live or {})))
            return dict(HEARTBEAT_REPLY)

        async def forever_stub(step, interval_s, what, scrub=str):
            await step()
            await asyncio.Event().wait()

        replacements = {
            "TestWorker": TestWorkerStub,
            "AgentWorker": AgentWorkerStub,
            "SilenceRelay": SilenceRelayStub,
            "ProtoServer": ProtoServerStub,
            "send_heartbeat": send_heartbeat_stub,
            "forever": forever_stub,
        }
        for name, value in replacements.items():
            monkeypatch.setattr(executor_app, name, value, raising=False)

    def context(self):
        rig = self

        class FakeContent:
            def file_text(self, key: str) -> str:
                rig.content_keys.append(key)
                return PROMPT_TEXT

        config = DevlabConfig(
            root=str(self.tmp_path),
            work_dir=str(self.tmp_path / "exec"),
            hub_url="http://hub.invalid",
            hub_token="token",
            socket=str(self.tmp_path / "devlab.sock"),
            poll_interval_s=0.02,
            heartbeat_interval_s=0.05,
            **self.devlab,
        )
        return SimpleNamespace(
            config=config,
            node_id="node-1",
            node_socket="",
            swarm_token="swarm-token",
            content=FakeContent(),
        )

    async def start(self, monkeypatch, **devlab: Any) -> None:
        self.devlab = {**self.devlab, **devlab}
        self.install(monkeypatch)
        self.service = asyncio.create_task(
            executor_app.run_executor(
                self.context(),
                runner=FakeTestRunner(),
                sandboxes=lambda request: None,
                models=FakeModels(),
            )
        )
        await wait_until(
            lambda: len(self.testers) == 1 and len(self.agents) == self.agents_expected,
            timeout=5,
        )

    async def stop(self) -> None:
        assert self.service is not None
        self.service.cancel()
        _, pending = await asyncio.wait({self.service}, timeout=5)
        assert not pending
        if not self.service.cancelled():
            error = self.service.exception()
            if error is not None:
                raise error

    def workers(self) -> list[WorkerStub]:
        return [*self.testers, *self.askers, *self.agents]


def test_run_executor_takes_context_with_optional_runner_sandboxes_and_models():
    signature = inspect.signature(executor_app.run_executor)
    assert list(signature.parameters) == ["ctx", "runner", "sandboxes", "models"]


async def test_run_executor_reads_prompt_texts_from_node_content(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    await rig.start(monkeypatch)

    assert prompt_text(PROMPT_NAME) == PROMPT_TEXT
    assert rig.content_keys == [PROMPT_KEY]
    await rig.stop()


async def test_agent_slots_create_one_worker_per_slot_directory(tmp_path, monkeypatch):
    rig = Rig(tmp_path, agents=2)
    await rig.start(monkeypatch, agent_slots=2)

    assert len(rig.agents) == 2
    assert [worker.settings.work_dir for worker in rig.agents] == [
        rig.exec_dir,
        rig.exec_dir / "agent-1",
    ]
    assert (rig.exec_dir / "agent-1").is_dir()
    await rig.stop()


async def test_questions_do_not_wait_for_tests(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    await rig.start(monkeypatch)

    assert rig.kinds_by_dir == {
        rig.exec_dir: (protocol.JOB_KIND_TEST,),
        rig.exec_dir / "ask": (protocol.JOB_KIND_ASK,),
    }
    assert (rig.exec_dir / "ask").is_dir()
    await rig.stop()


async def test_agent_slots_default_kind_is_any(tmp_path, monkeypatch):
    rig = Rig(tmp_path, agents=2)
    await rig.start(monkeypatch, agent_slots=2)

    assert [worker.settings.models_kind for worker in rig.agents] == [MODELS_ANY, MODELS_ANY]
    await rig.stop()


async def test_agent_slot_models_set_kind_of_each_worker(tmp_path, monkeypatch):
    rig = Rig(tmp_path, agents=2)
    await rig.start(monkeypatch, agent_slots=2, agent_slot_models=["local", "remote"])

    assert [worker.settings.models_kind for worker in rig.agents] == ["local", "remote"]
    await rig.stop()


async def test_one_heartbeat_collects_all_workers_and_pushes_reply(tmp_path, monkeypatch):
    rig = Rig(tmp_path, agents=2)
    await rig.start(monkeypatch, agent_slots=2, switch_url=SWITCH_URL)
    await wait_until(lambda: bool(rig.beats) and bool(rig.pushes), timeout=5)

    jobs, progress, live = rig.beats[0]
    assert jobs == [TEST_JOB, ASK_JOB, *AGENT_JOBS]
    assert progress == {**TEST_PROGRESS, **AGENT_PROGRESS}
    assert live == {**TEST_LIVE, **AGENT_LIVE}
    assert rig.pushes == [HEARTBEAT_REPLY]
    assert rig.relay_urls == [SWITCH_URL]
    await rig.stop()


async def test_empty_switch_url_creates_no_relay(tmp_path, monkeypatch):
    rig = Rig(tmp_path)
    await rig.start(monkeypatch, switch_url="")
    await wait_until(lambda: bool(rig.beats), timeout=5)

    assert rig.relay_urls == []
    assert rig.pushes == []
    await rig.stop()


async def test_stop_cancels_workers_and_closes_relay(tmp_path, monkeypatch):
    rig = Rig(tmp_path, agents=2)
    await rig.start(monkeypatch, agent_slots=2, switch_url=SWITCH_URL)
    await wait_until(lambda: bool(rig.beats), timeout=5)
    await rig.stop()

    assert all(worker.cancelled for worker in rig.workers())
    assert rig.relay_closes == 1
    assert rig.server_stops == 1
