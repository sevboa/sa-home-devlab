from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from sa_home_node.process import ProcResult

from sa_home_devlab import protocol
from sa_home_devlab.agent.dialog import ANSWER_PREFIX
from sa_home_devlab.agent.external_contract import ExternalEvent, ExternalTurnRequest
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.config import (
    DevlabConfig,
    DevlabExternalConfig,
    DevlabExternalDefaultsConfig,
    DevlabProfileConfig,
    proxy_dir_of,
    proxy_socket_of,
)
from sa_home_devlab.executor import app as executor_app
from sa_home_devlab.executor.agent_sandbox import PodmanSandbox
from sa_home_devlab.executor.agent_worker import AgentSettings, AgentWorker
from sa_home_devlab.executor.external_ledger import ExternalLedger, JobUsageRecord
from sa_home_devlab.executor.external_runtime import ExternalRuntime
from sa_home_devlab.executor.hub import ExecutorHub
from sa_home_devlab.executor.image import ImageRecipe
from sa_home_devlab.executor.routing import MODELS_EXTERNAL, CatalogEntry
from sa_home_devlab.executor.worker import heartbeat_body
from sa_home_devlab.executor.wrapper import WrapperClient
from sa_home_devlab.fixups.devlab import devlab_proxy_dir
from tests.unit.support import hub_env
from tests.unit.support.agent_fakes import StaticCatalog
from tests.unit.support.hub_env import PROJECT, hub_branch
from tests.unit.support.waiting import wait_until
from tests.unit.test_devlab_agent_sandbox import FakeContainer
from tests.unit.test_devlab_executor_app import Rig

env = hub_env.env
EXT_MODEL = "agy-1"
BASE = "base/ext"
SPEC = (
    b'[test]\ncmd = "sh test.sh"\ntimeout_s = 60\n'
    b'[agent]\nallow_remote_models = true\nscoped_tests = false\n'
    b'rules = ["RULES.md"]\nforbidden_paths = ["test.sh"]\n'
)
BASE_FILES = {
    ".devlab.toml": SPEC,
    "RULES.md": "правило-внешнее\n".encode(),
    "test.sh": b"grep -q done out.txt\n",
    "out.txt": b"todo\n",
    "extra.txt": b"old\n",
}


def _usage_json(weekly: float, five_h: float = 0.90) -> bytes:
    return json.dumps(
        {
            "status": "SUCCESS",
            "command": {
                "name": "usage",
                "data": {
                    "groups": [
                        {
                            "name": "Group A",
                            "buckets": [
                                {"window": "weekly", "remaining_fraction": weekly},
                                {"window": "5h", "remaining_fraction": five_h},
                            ],
                        }
                    ]
                },
            },
        }
    ).encode()


class FakeWrapper(WrapperClient):
    def __init__(self, cfg: DevlabConfig, usage_samples: Sequence[float]) -> None:
        super().__init__(cfg)
        self._samples = list(usage_samples)
        self.stops: list[tuple[str, str]] = []
        self.queries = 0

    async def cli_query(
        self, login: str, tag: str, args: Sequence[str], timeout: float = 60.0
    ) -> ProcResult:
        self.queries += 1
        val = self._samples.pop(0) if len(self._samples) > 1 else self._samples[0]
        return ProcResult(0, _usage_json(val), b"")

    async def cli_stop(self, name: str, sig: str = "TERM") -> None:
        self.stops.append((name, sig))


class ScriptedExternalAgent:
    def __init__(
        self,
        turns: list[tuple[list[ExternalEvent], Any]],
    ) -> None:
        self._turns = list(turns)
        self.requests: list[ExternalTurnRequest] = []

    def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
        self.requests.append(request)
        events, effect = self._turns.pop(0)

        async def _stream() -> AsyncIterator[ExternalEvent]:
            if effect is not None:
                res = effect()
                if asyncio.iscoroutine(res):
                    await res
            for event in events:
                yield event

        return _stream()


def _ext_cfg(tmp_path: Path, **defaults: Any) -> DevlabConfig:
    return DevlabConfig(
        root=str(tmp_path),
        work_dir=str(tmp_path / "exec"),
        hub_url="http://hub.invalid",
        hub_token="tok",
        external_defaults=DevlabExternalDefaultsConfig(**defaults),
        external={
            EXT_MODEL: DevlabExternalConfig(
                driver="agy",
                enabled=True,
                image="ext-agy",
                default_model="model-alpha",
                quota_group="Group A",
            )
        },
    )


def test_proxy_dir_single_source_with_fixups(tmp_path: Path) -> None:
    from types import SimpleNamespace

    cfg = _ext_cfg(tmp_path)
    assert str(proxy_dir_of(cfg)) == devlab_proxy_dir(SimpleNamespace(devlab=cfg))  # type: ignore[arg-type]
    assert proxy_socket_of(cfg) == proxy_dir_of(cfg) / "external.sock"


def test_heartbeat_body_unchanged_without_external() -> None:
    assert heartbeat_body(["j1"]) == {protocol.FIELD_BUSY: True, protocol.FIELD_JOBS: ["j1"]}


async def test_runtime_heartbeat_freshness_and_unlock(tmp_path: Path) -> None:
    now = [100.0]
    cfg = _ext_cfg(tmp_path, quota_poll_s=60, max_daily_weekly_pct=5.0)
    wrapper = FakeWrapper(cfg, [0.80, 0.72])
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        clock=lambda: now[0],
        today_fn=lambda: "2026-12-31",
    )
    await runtime.start()
    try:
        models, limits = runtime.heartbeat_models()
        assert models == [
            {
                protocol.MODEL_NAME: EXT_MODEL,
                protocol.MODEL_KIND: protocol.MODEL_KIND_EXTERNAL,
                protocol.MODEL_REMOTE: True,
            }
        ]
        assert limits[EXT_MODEL][protocol.LIMIT_QUOTA_OK] is False

        await runtime.poll_all()
        _, limits = runtime.heartbeat_models()
        assert limits[EXT_MODEL][protocol.LIMIT_QUOTA_OK] is True

        now[0] += 121.0
        _, limits = runtime.heartbeat_models()
        assert limits[EXT_MODEL][protocol.LIMIT_QUOTA_OK] is False

        runtime.update_unlocked({EXT_MODEL: "2026-12-31"})
        await runtime.poll_all()
        _, limits = runtime.heartbeat_models()
        assert limits[EXT_MODEL][protocol.LIMIT_QUOTA_OK] is True
        assert limits[EXT_MODEL][protocol.LIMIT_DAILY_UNLOCKED] is True
    finally:
        await runtime.aclose()


def _make_ext_worker(
    env,
    runtime: ExternalRuntime,
    work_dir: str = "exec",
    profiles: dict[str, DevlabProfileConfig] | None = None,
) -> AgentWorker:
    hub = ExecutorHub(env.hub_url, env.executor_token)
    env.hubs.append(hub)
    entry = CatalogEntry(
        name=EXT_MODEL,
        gateway="pc",
        url="",
        kind=protocol.MODEL_KIND_EXTERNAL,
        remote=True,
    )
    return AgentWorker(
        hub,
        lambda *a, **kw: None,  # type: ignore[arg-type]
        lambda req: LocalSandbox(req.workdir, req.baseline, req.base_dir),
        AgentSettings(
            hub_url=env.hub_url,
            token=env.executor_token,
            work_dir=env.tmp_path / work_dir,
            poll_interval_s=0.01,
            heartbeat_interval_s=0.01,
            push_interval_s=0.0,
            retry_interval_s=0.01,
            models_kind=MODELS_EXTERNAL,
            external_runtime=runtime,
            profiles=profiles or {},
        ),
        StaticCatalog(entry),
    )


async def _submit_ext(env) -> str:
    await env.push(BASE, BASE_FILES)
    data = await env.mcp.call(
        protocol.TOOL_SUBMIT,
        project=PROJECT,
        model=EXT_MODEL,
        goal="# сделай out.txt",
        bounds="b",
        base_branch=BASE,
    )
    return data["job"]["id"]


async def _read_ledger_job(work_dir: Path, job_id: str) -> JobUsageRecord | None:
    ledger = ExternalLedger(work_dir)
    await ledger.open()
    try:
        return await ledger.get_job(job_id)
    finally:
        await ledger.close()


async def test_external_worker_full_job_and_ledger(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path)
    wrapper = FakeWrapper(cfg, [0.80, 0.77])
    work_file = env.tmp_path / "exec" / "agent" / job_id / "work" / "out.txt"
    agent = ScriptedExternalAgent(
        [
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-1",
                        text="Первая попытка",
                        input_tokens=40,
                        output_tokens=10,
                        thinking_tokens=2,
                        cumulative_usage=True,
                    )
                ],
                lambda: work_file.write_text("still-todo\n"),
            ),
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-1",
                        text="Готово",
                        input_tokens=100,
                        output_tokens=20,
                        thinking_tokens=5,
                        cumulative_usage=True,
                    )
                ],
                lambda: work_file.write_text("done\n"),
            ),
        ]
    )
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: agent,
    )
    await runtime.start()
    try:
        worker = _make_ext_worker(env, runtime)
        assert await worker.claim_once()
        assert await env.status(job_id) == protocol.STATUS_DONE
        assert await hub_branch(env, f"{protocol.AGENT_BRANCH_PREFIX}{job_id}")
        assert len(agent.requests) == 2
        assert "тесты не зелёные" in agent.requests[1].prompt
        rec = await _read_ledger_job(env.tmp_path / "exec", job_id)
        assert rec is not None
        assert rec.status == "finished"
        assert rec.weekly_pct == pytest.approx(3.0)
        assert rec.input_tokens == 100
        assert rec.thinking_tokens == 5
        assert rec.turns == 2
        assert wrapper.stops
    finally:
        await runtime.aclose()


async def test_external_worker_question_answer_resume_accumulates_ledger(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path)
    wrapper = FakeWrapper(cfg, [0.80, 0.79, 0.79, 0.77])
    work_file = env.tmp_path / "exec" / "agent" / job_id / "work" / "out.txt"
    agent1 = ScriptedExternalAgent(
        [
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-resume",
                        text="DEVLAB_QUESTION: Какое слово писать?",
                        input_tokens=40,
                        output_tokens=10,
                        cumulative_usage=True,
                    )
                ],
                None,
            )
        ]
    )
    agent2 = ScriptedExternalAgent(
        [
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-resume",
                        text="Записал done",
                        input_tokens=70,
                        output_tokens=20,
                        cumulative_usage=True,
                    )
                ],
                lambda: work_file.write_text("done\n"),
            )
        ]
    )
    agents = [agent1, agent2]
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: agents.pop(0),
    )
    await runtime.start()
    try:
        worker1 = _make_ext_worker(env, runtime)
        assert await worker1.claim_once()
        assert await env.status(job_id) == protocol.STATUS_WAITING_OWNER

        await env.mcp.call(protocol.TOOL_ANSWER, id=job_id, text="пиши done")
        worker2 = _make_ext_worker(env, runtime)
        await worker2.poll_once()
        assert await worker2.claim_once()
        assert await env.status(job_id) == protocol.STATUS_DONE
        assert agent2.requests[0].session_id == "conv-resume"
        assert agent2.requests[0].prompt == f"{ANSWER_PREFIX}пиши done"

        rec = await _read_ledger_job(env.tmp_path / "exec", job_id)
        assert rec is not None
        assert rec.turns == 2
        assert rec.input_tokens == 70
        assert rec.weekly_pct == pytest.approx(3.0)
    finally:
        await runtime.aclose()


async def test_external_worker_records_usage_on_error_and_quota_limit(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path, max_job_weekly_pct=5.0)
    wrapper = FakeWrapper(cfg, [0.80, 0.78])
    agent = ScriptedExternalAgent(
        [
            (
                [
                    ExternalEvent(
                        kind="error",
                        state="ERROR",
                        text="cli crashed",
                        input_tokens=30,
                        output_tokens=5,
                        cumulative_usage=True,
                    )
                ],
                None,
            )
        ]
    )
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: agent,
    )
    await runtime.start()
    try:
        worker = _make_ext_worker(env, runtime)
        assert await worker.claim_once()
        assert await env.status(job_id) == protocol.STATUS_QUEUED
        rec = await _read_ledger_job(env.tmp_path / "exec", job_id)
        assert rec is not None
        assert rec.status == "model_failed"
        assert rec.weekly_pct == pytest.approx(2.0)
    finally:
        await runtime.aclose()


async def test_external_worker_stop_saves_edits_and_tokens(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path)
    wrapper = FakeWrapper(cfg, [0.80, 0.78])
    work_file = env.tmp_path / "exec" / "agent" / job_id / "work" / "out.txt"
    started = asyncio.Event()

    class BlockingExtAgent:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                work_file.write_text("partial\n")
                yield ExternalEvent(
                    kind="tool",
                    step_index=0,
                    state="DONE",
                    session_id="conv-stop",
                    tool_name="write_file",
                    text="out.txt",
                    mutating=True,
                    input_tokens=60,
                    output_tokens=15,
                    thinking_tokens=4,
                )
                started.set()
                await asyncio.Future()

            return _stream()

    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: BlockingExtAgent(),
    )
    await runtime.start()
    try:
        worker = _make_ext_worker(env, runtime)
        running = asyncio.create_task(worker.claim_once())
        await asyncio.wait_for(started.wait(), timeout=10)
        await env.mcp.call(protocol.TOOL_STOP, id=job_id)
        await worker.poll_once()
        assert await running
        assert await env.status(job_id) == protocol.STATUS_STOPPED
        assert wrapper.stops
        rec = await _read_ledger_job(env.tmp_path / "exec", job_id)
        assert rec is not None
        assert rec.status == "cancelled"
        assert rec.input_tokens == 60
        assert rec.thinking_tokens == 4
        assert rec.weekly_pct == pytest.approx(2.0)
    finally:
        await runtime.aclose()


@pytest.mark.parametrize(
    ("max_job", "max_daily", "samples"),
    [
        (5.0, 20.0, [0.80, 0.74, 0.74]),
        (20.0, 5.0, [0.80, 0.74, 0.74]),
    ],
    ids=("job-limit", "daily-limit"),
)
async def test_external_worker_mid_turn_quota_crane(
    env, max_job: float, max_daily: float, samples: list[float]
) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path, max_job_weekly_pct=max_job, max_daily_weekly_pct=max_daily)
    wrapper = FakeWrapper(cfg, samples)
    runtime_ref: list[ExternalRuntime] = []

    class PollingAgent:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                await runtime_ref[0].poll_alias(EXT_MODEL)
                yield ExternalEvent(kind="step", step_index=0, state="DONE", session_id="c-q")
                yield ExternalEvent(kind="result", session_id="c-q", text="Не дойдёт")

            return _stream()

    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: PollingAgent(),
    )
    runtime_ref.append(runtime)
    await runtime.start()
    try:
        worker = _make_ext_worker(env, runtime)
        assert await worker.claim_once()
        assert await env.status(job_id) == protocol.STATUS_WAITING_OWNER
    finally:
        await runtime.aclose()


async def test_external_runtime_start_failure_keeps_normal_executor_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed = [False]

    class BrokenRuntime:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        async def start(self) -> None:
            raise OSError("socket busy")

        async def aclose(self) -> None:
            closed[0] = True

    monkeypatch.setattr(executor_app, "ExternalRuntime", BrokenRuntime)
    rig = Rig(tmp_path)
    await rig.start(
        monkeypatch,
        external={
            EXT_MODEL: DevlabExternalConfig(
                driver="agy",
                enabled=True,
                image="ext-agy",
                default_model="model-alpha",
                quota_group="Group A",
            )
        },
    )
    await wait_until(lambda: bool(rig.beats), timeout=5)
    assert closed[0] is True
    assert rig.agents[0].settings.external_runtime is None
    await rig.stop()


async def test_devlab_delete_persists_across_turns_with_podman_sandbox(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path)
    wrapper = FakeWrapper(cfg, [0.80, 0.79])
    fake_container = FakeContainer()
    agent = ScriptedExternalAgent(
        [
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-del",
                        text="DEVLAB_DELETE: extra.txt\nУдалил extra.txt",
                    )
                ],
                None,
            ),
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-del",
                        text="Готово",
                    )
                ],
                lambda: fake_container.files.__setitem__("out.txt", b"done\n"),
            ),
        ]
    )
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: agent,
    )
    await runtime.start()
    try:
        hub = ExecutorHub(env.hub_url, env.executor_token)
        env.hubs.append(hub)
        entry = CatalogEntry(
            name=EXT_MODEL,
            gateway="pc",
            url="",
            kind=protocol.MODEL_KIND_EXTERNAL,
            remote=True,
        )
        worker = AgentWorker(
            hub,
            lambda *a, **kw: None,  # type: ignore[arg-type]
            lambda req: PodmanSandbox(
                cfg,
                req.job_id,
                req.workdir,
                ImageRecipe(image="docker.io/library/python:3.13-slim"),
                req.spec,
                req.baseline,
                spawn=fake_container,
                base_dir=req.base_dir,
            ),
            AgentSettings(
                hub_url=env.hub_url,
                token=env.executor_token,
                work_dir=env.tmp_path / "exec",
                poll_interval_s=0.01,
                heartbeat_interval_s=0.01,
                push_interval_s=0.0,
                retry_interval_s=0.01,
                models_kind=MODELS_EXTERNAL,
                external_runtime=runtime,
            ),
            StaticCatalog(entry),
        )
        fake_container.on_exec = (
            lambda cmd, files: (0, b"ok\n") if files.get("out.txt") == b"done\n" else (1, b"fail\n")
        )
        assert await worker.claim_once()
        assert await env.status(job_id) == protocol.STATUS_DONE
        assert fake_container.commands().count("exec") >= 2
        assert fake_container.commands().count("refresh") >= 1
        assert "extra.txt" not in fake_container.files
    finally:
        await runtime.aclose()


async def test_cleanup_reraises_cancelled_error_after_finishing(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path)
    stop_started = asyncio.Event()
    release_stop = asyncio.Event()

    class SlowStopWrapper(FakeWrapper):
        async def cli_stop(self, name: str, sig: str = "TERM") -> None:
            stop_started.set()
            await release_stop.wait()
            await super().cli_stop(name, sig)

    wrapper = SlowStopWrapper(cfg, [0.80, 0.78])
    work_file = env.tmp_path / "exec" / "agent" / job_id / "work" / "out.txt"
    agent = ScriptedExternalAgent(
        [
            (
                [
                    ExternalEvent(
                        kind="result",
                        session_id="conv-cancel-clean",
                        text="Готово",
                        input_tokens=50,
                        output_tokens=10,
                        cumulative_usage=True,
                    )
                ],
                lambda: work_file.write_text("done\n"),
            )
        ]
    )
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: agent,
    )
    await runtime.start()
    try:
        worker = _make_ext_worker(env, runtime)
        task = asyncio.create_task(worker.claim_once())
        await asyncio.wait_for(stop_started.wait(), timeout=10)
        task.cancel()
        await asyncio.sleep(0)
        release_stop.set()
        with pytest.raises(asyncio.CancelledError):
            await task
        rec = await _read_ledger_job(env.tmp_path / "exec", job_id)
        assert rec is not None
        assert rec.status == "finished"
        assert rec.weekly_pct == pytest.approx(2.0)
    finally:
        await runtime.aclose()


async def test_job_quota_crane_extends_limit_after_owner_answer(env) -> None:
    job_id = await _submit_ext(env)
    cfg = _ext_cfg(env.tmp_path, max_job_weekly_pct=5.0, max_daily_weekly_pct=50.0)
    wrapper = FakeWrapper(cfg, [0.80, 0.74, 0.74, 0.74, 0.72])
    work_file = env.tmp_path / "exec" / "agent" / job_id / "work" / "out.txt"
    runtime_ref: list[ExternalRuntime] = []

    class FirstTurnHitsLimit:
        def run_turn(self, request: ExternalTurnRequest) -> AsyncIterator[ExternalEvent]:
            async def _stream() -> AsyncIterator[ExternalEvent]:
                await runtime_ref[0].poll_alias(EXT_MODEL)
                yield ExternalEvent(kind="step", step_index=0, state="DONE", session_id="c-ext")
                yield ExternalEvent(kind="result", session_id="c-ext", text="Не дойдёт")

            return _stream()

    agent2 = ScriptedExternalAgent(
        [
            (
                [ExternalEvent(kind="result", session_id="c-ext", text="Завершил")],
                lambda: work_file.write_text("done\n"),
            )
        ]
    )
    agents: list[Any] = [FirstTurnHitsLimit(), agent2]
    runtime = ExternalRuntime(
        cfg,
        wrapper,
        env.tmp_path / "exec",
        cpus=2.0,
        memory="4g",
        agent_builder=lambda *_: agents.pop(0),
    )
    runtime_ref.append(runtime)
    await runtime.start()
    try:
        worker = _make_ext_worker(env, runtime)
        assert await worker.claim_once()
        assert await env.status(job_id) == protocol.STATUS_WAITING_OWNER

        await env.mcp.call(protocol.TOOL_ANSWER, id=job_id, text="продолжай")
        await worker.poll_once()
        assert await worker.claim_once()
        assert await env.status(job_id) == protocol.STATUS_DONE

        rec = await _read_ledger_job(env.tmp_path / "exec", job_id)
        assert rec is not None
        assert rec.weekly_pct == pytest.approx(8.0)
    finally:
        await runtime.aclose()
