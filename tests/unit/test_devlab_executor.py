from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_park(active: bool = False):
    from sa_home_devlab.executor.park import ParkMode
    return ParkMode(active=active)


def _make_busy(**kwargs):
    from sa_home_devlab.executor.busy import BusyTracker
    return BusyTracker(**kwargs)


def _make_hub(url: str = "http://hub:8080", token: str = "tok"):
    from sa_home_devlab.executor.hub import ExecutorHub
    return ExecutorHub(url, token)


def _make_worker_settings(tmp_path: Path, **overrides):
    from sa_home_devlab.executor.worker import WorkerSettings
    defaults = {
        "hub_url": "http://hub:8080",
        "token": "tok",
        "work_dir": tmp_path / "work",
        "poll_interval_s": 0.01,
        "heartbeat_interval_s": 0.01,
    }
    defaults.update(overrides)
    return WorkerSettings(**defaults)


def _make_agent_settings(tmp_path: Path, **overrides):
    from sa_home_devlab.executor.agent_worker import AgentSettings
    defaults = {
        "hub_url": "http://hub:8080",
        "token": "tok",
        "work_dir": tmp_path / "work",
        "poll_interval_s": 0.01,
        "heartbeat_interval_s": 0.01,
    }
    defaults.update(overrides)
    return AgentSettings(**defaults)


class TestParkMode:
    def test_default_inactive(self):
        park = _make_park()
        assert park.active is False

    def test_can_be_activated(self):
        park = _make_park(active=True)
        assert park.active is True

    def test_can_toggle(self):
        park = _make_park()
        park.active = True
        assert park.active is True
        park.active = False
        assert park.active is False


class TestBusyTracker:
    def test_initial_state_not_busy(self):
        tracker = _make_busy()
        assert tracker.busy() is False
        assert tracker.working() is False
        assert tracker.running_jobs() == []
        assert tracker.holding_for_owner() == []

    def test_started_adds_running_job(self):
        tracker = _make_busy()
        tracker.started("j1")
        assert tracker.running_jobs() == ["j1"]
        assert tracker.busy() is True
        assert tracker.working() is True

    def test_finished_removes_job(self):
        tracker = _make_busy()
        tracker.started("j1")
        tracker.finished("j1")
        assert tracker.running_jobs() == []
        assert tracker.busy() is False
        assert tracker.working() is False

    def test_waiting_owner_shows_in_holding(self):
        tracker = _make_busy(owner_wait_s=100.0)
        tracker.started("j1")
        tracker.waiting_owner("j1")
        assert tracker.running_jobs() == []
        assert tracker.holding_for_owner() == ["j1"]
        assert tracker.working() is False
        assert tracker.busy() is True

    def test_outbox_size_makes_working(self):
        tracker = _make_busy(outbox_size=lambda: 3)
        assert tracker.working() is True
        assert tracker.busy() is True

    def test_parked_with_running_still_busy(self):
        park = _make_park(active=True)
        tracker = _make_busy(park=park)
        tracker.started("j1")
        assert tracker.busy() is True

    def test_parked_without_running_not_busy(self):
        park = _make_park(active=True)
        tracker = _make_busy(park=park)
        tracker.set_queued(5)
        assert tracker.busy() is False
        assert tracker.working() is False

    def test_queued_makes_working_when_not_parked(self):
        tracker = _make_busy()
        tracker.set_queued(2)
        assert tracker.working() is True
        assert tracker.busy() is True

    def test_released_removes_from_waiting(self):
        tracker = _make_busy(owner_wait_s=100.0)
        tracker.started("j1")
        tracker.waiting_owner("j1")
        tracker.released("j1")
        assert tracker.holding_for_owner() == []

    def test_restore_and_waiting_since(self):
        tracker = _make_busy()
        tracker.restore({"j1": 1000.0, "j2": 2000.0})
        assert tracker.waiting_since() == {"j1": 1000.0, "j2": 2000.0}

    def test_outbox_size_callable(self):
        tracker = _make_busy(outbox_size=lambda: 7)
        assert tracker.outbox_size() == 7


class TestExecutorService:
    def test_describe_returns_description(self):
        from sa_home_devlab.executor.service import ExecutorService
        busy = _make_busy()
        service = ExecutorService(node="mynode", busy=busy)
        desc = service.describe()
        assert desc.info.node == "mynode"
        assert desc.info.service == "devlab"
        assert desc.info.busy is False
        assert desc.info.working is False
        assert len(desc.actions) == 1
        assert desc.actions[0].id == "park"

    def test_describe_shows_busy_state(self):
        from sa_home_devlab.executor.service import ExecutorService
        busy = _make_busy()
        busy.started("j1")
        service = ExecutorService(node="mynode", busy=busy)
        desc = service.describe()
        assert desc.info.busy is True
        assert desc.info.working is True

    def test_get_state_returns_fields(self):
        from sa_home_devlab.executor.service import ExecutorService
        busy = _make_busy(outbox_size=lambda: 2)
        busy.started("j1")
        service = ExecutorService(node="mynode", busy=busy)
        state = asyncio.run(service.get_state())
        assert state["busy"] is True
        assert state["jobs"] == ["j1"]
        assert state["waiting"] == []
        assert state["outbox"] == 2

    def test_run_command_park_activates(self):
        from sa_home_devlab.executor.service import ExecutorService
        busy = _make_busy()
        park = _make_park()
        service = ExecutorService(node="mynode", busy=busy, park=park)
        result = asyncio.run(service.run_command("park", {}))
        assert result["parked"] is True
        assert park.active is True

    def test_run_command_park_without_park_obj(self):
        from sa_home_devlab.executor.service import ExecutorService
        busy = _make_busy()
        service = ExecutorService(node="mynode", busy=busy)
        result = asyncio.run(service.run_command("park", {}))
        assert result["parked"] is True

    def test_run_command_unknown_raises(self):
        from sa_home_node.proto.wire import ProtoError

        from sa_home_devlab.executor.service import ExecutorService
        busy = _make_busy()
        service = ExecutorService(node="mynode", busy=busy)
        with pytest.raises(ProtoError):
            asyncio.run(service.run_command("nope", {}))


class TestExecutorHub:
    def test_init_sets_url_and_headers(self):
        hub = _make_hub("http://hub:9090", "secret")
        assert hub._url == "http://hub:9090"
        assert hub._headers["Authorization"] == "Bearer secret"

    def test_poll_returns_messages_and_cursor(self):
        hub = _make_hub()
        mock_data = {
            "messages": [
                {
                    "seq": 1,
                    "job_id": "j1",
                    "direction": "executor",
                    "kind": "stop",
                    "payload": {},
                    "created": "2026-01-01T00:00:00+00:00",
                    "read": False,
                },
                {
                    "seq": 2,
                    "job_id": "j2",
                    "direction": "executor",
                    "kind": "answer",
                    "payload": {"text": "go"},
                    "created": "2026-01-01T00:00:01+00:00",
                    "read": False,
                },
            ],
            "cursor": 99,
        }
        with patch.object(hub, "_post", new_callable=AsyncMock, return_value=mock_data):
            messages, cursor = asyncio.run(hub.poll(0))
            assert cursor == 99
            assert len(messages) == 2
            assert messages[0].kind == "stop"

    def test_claim_returns_none_when_no_job(self):
        hub = _make_hub()
        with patch.object(hub, "_post", new_callable=AsyncMock, return_value={"job": None}):
            result = asyncio.run(hub.claim(["test"]))
            assert result is None

    def test_claim_returns_job_when_available(self):
        hub = _make_hub()
        job_data = {
            "id": "j1",
            "kind": "test",
            "project": "proj",
            "client": "c1",
            "model": "m1",
            "task": "",
            "base_branch": "main",
            "priority": 0,
            "status": "running",
            "executor": "x1",
            "created": "2026-01-01T00:00:00+00:00",
            "started": None,
            "finished": None,
            "tokens": 0,
            "cost_usd": 0.0,
            "params": {},
        }
        with patch.object(hub, "_post", new_callable=AsyncMock, return_value={"job": job_data}):
            result = asyncio.run(hub.claim(["test"]))
            assert result is not None
            assert result.id == "j1"

    def test_post_returns_kind(self):
        hub = _make_hub()
        with patch.object(hub, "_post", new_callable=AsyncMock, return_value={"kind": "done"}):
            result = asyncio.run(hub.post("j1", "done", {"text": "ok"}))
            assert result == "done"

    def test_heartbeat_returns_reply(self):
        hub = _make_hub()
        with patch.object(hub, "_post", new_callable=AsyncMock, return_value={"queued": 3}):
            result = asyncio.run(hub.heartbeat({"busy": True, "jobs": []}))
            assert result["queued"] == 3

    def test_catalog_returns_models(self):
        hub = _make_hub()
        models = [{"name": "m1", "gateway": "gw1", "url": "http://gw1"}]
        with patch.object(hub, "_post", new_callable=AsyncMock, return_value={"models": models}):
            result = asyncio.run(hub.catalog())
            assert result == models


class TestRouting:
    def test_model_catalog_init(self):
        from sa_home_devlab.executor.routing import ModelCatalog
        hub = _make_hub()
        catalog = ModelCatalog(hub)
        assert catalog is not None

    def test_model_catalog_names_empty(self):
        from sa_home_devlab.executor.routing import ModelCatalog
        hub = _make_hub()
        catalog = ModelCatalog(hub)
        with patch.object(hub, "catalog", new_callable=AsyncMock, return_value=[]):
            names = asyncio.run(catalog.names())
            assert names == []

    def test_model_catalog_names_filters(self):
        from sa_home_devlab.executor.routing import ModelCatalog
        hub = _make_hub()
        catalog = ModelCatalog(hub)
        entries = [
            {"name": "m1", "gateway": "gw1", "url": "http://gw1", "remote": True},
            {"name": "m2", "gateway": "gw2", "url": "http://gw2", "remote": False},
        ]
        with patch.object(hub, "catalog", new_callable=AsyncMock, return_value=entries):
            names = asyncio.run(catalog.names("remote"))
            assert names == ["m1"]

    def test_gateway_models_init(self):
        from sa_home_devlab.executor.routing import GatewayModels, ModelCatalog
        hub = _make_hub()
        catalog = ModelCatalog(hub)
        models = GatewayModels(catalog, "hub-token")
        assert models is not None

    def test_gateway_models_callable(self):
        from sa_home_devlab.executor.routing import GatewayModels, ModelCatalog
        hub = _make_hub()
        catalog = ModelCatalog(hub)
        models = GatewayModels(catalog, "hub-token")
        assert callable(models)


class TestSweep:
    def test_sweep_orphans_is_async_callable(self):
        from sa_home_devlab.executor.sweep import sweep_orphans
        assert asyncio.iscoroutinefunction(sweep_orphans)

    def test_sweep_orphans_removes_foreign(self, tmp_path):
        from sa_home_devlab.executor.sweep import sweep_orphans
        work_dir = tmp_path / "work"
        jobs_dir = work_dir / "jobs"
        jobs_dir.mkdir(parents=True)
        (jobs_dir / "old-job").mkdir()
        (jobs_dir / "keep-job").mkdir()
        wrapper = MagicMock()
        wrapper.sweep = AsyncMock()
        asyncio.run(sweep_orphans(wrapper, [work_dir], ["keep-job"]))
        assert not (jobs_dir / "old-job").exists()
        assert (jobs_dir / "keep-job").exists()


class TestReport:
    def test_build_report_from_text(self):
        from sa_home_devlab.executor.report import build_report
        output = "test_a.py PASSED\ntest_b.py PASSED\n\n2 passed in 0.50s\n"
        report = build_report(output, None)
        assert report.summary["passed"] == 2
        assert report.summary["failed"] == 0

    def test_build_report_from_junit(self):
        from sa_home_devlab.executor.report import build_report
        junit = b"""<?xml version="1.0" encoding="UTF-8"?>
<testsuites>
  <testsuite>
    <testcase classname="test_mod" name="test_ok" />
    <testcase classname="test_mod" name="test_fail">
      <failure message="assert error">traceback</failure>
    </testcase>
  </testsuite>
</testsuites>"""
        report = build_report("", junit)
        assert report.summary["passed"] == 1
        assert report.summary["failed"] == 1
        assert len(report.failures) == 1

    def test_build_report_fallback_to_text(self):
        from sa_home_devlab.executor.report import build_report
        junit = b"not xml"
        output = "1 passed in 1.0s\n"
        report = build_report(output, junit)
        assert report.summary["passed"] == 1

    def test_tail_of_returns_string(self):
        from sa_home_devlab.executor.report import tail_of
        output = b"line1\nline2\nline3\n"
        tail = tail_of(output)
        assert isinstance(tail, str)
        assert "line3" in tail

    def test_tail_of_truncates_long_output(self):
        from sa_home_devlab.executor.report import tail_of
        output = b"x" * 10000 + b"END"
        tail = tail_of(output)
        assert len(tail.encode()) <= 4096
        assert "END" in tail


class TestTestWorker:
    def test_init_creates_worker(self, tmp_path):
        from sa_home_devlab.executor.worker import TestWorker
        hub = _make_hub()
        runner = MagicMock()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        worker = TestWorker(hub, runner, settings, busy)
        assert worker is not None

    def test_poll_once_fetches_messages(self, tmp_path):
        from sa_home_devlab.executor.worker import TestWorker
        hub = _make_hub()
        runner = MagicMock()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        worker = TestWorker(hub, runner, settings, busy)
        with patch.object(hub, "poll", new_callable=AsyncMock, return_value=([], 5)):
            asyncio.run(worker.poll_once())
            assert worker.cursor == 5

    def test_claim_once_returns_false_when_parked(self, tmp_path):
        from sa_home_devlab.executor.worker import TestWorker
        hub = _make_hub()
        runner = MagicMock()
        park = _make_park(active=True)
        settings = _make_worker_settings(tmp_path, park=park)
        busy = _make_busy()
        worker = TestWorker(hub, runner, settings, busy)
        result = asyncio.run(worker.claim_once())
        assert result is False

    def test_claim_once_returns_false_when_no_job(self, tmp_path):
        from sa_home_devlab.executor.worker import TestWorker
        hub = _make_hub()
        runner = MagicMock()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        worker = TestWorker(hub, runner, settings, busy)
        with patch.object(hub, "claim", new_callable=AsyncMock, return_value=None):
            result = asyncio.run(worker.claim_once())
            assert result is False

    def test_recover_no_orphan(self, tmp_path):
        from sa_home_devlab.executor.worker import TestWorker
        hub = _make_hub()
        runner = MagicMock()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        worker = TestWorker(hub, runner, settings, busy)
        result = asyncio.run(worker.recover())
        assert result is True


class TestAgentWorker:
    def test_init_creates_worker(self, tmp_path):
        from sa_home_devlab.executor.agent_worker import AgentWorker
        hub = _make_hub()
        models = MagicMock()
        sandbox_factory = MagicMock()
        settings = _make_agent_settings(tmp_path)
        catalog = MagicMock()
        busy = _make_busy()
        worker = AgentWorker(hub, models, sandbox_factory, settings, catalog, busy)
        assert worker is not None

    def test_claim_once_returns_false_when_parked(self, tmp_path):
        from sa_home_devlab.executor.agent_worker import AgentWorker
        hub = _make_hub()
        models = MagicMock()
        sandbox_factory = MagicMock()
        park = _make_park(active=True)
        settings = _make_agent_settings(tmp_path, park=park)
        catalog = MagicMock()
        busy = _make_busy()
        worker = AgentWorker(hub, models, sandbox_factory, settings, catalog, busy)
        result = asyncio.run(worker.claim_once())
        assert result is False

    def test_recover_is_callable(self, tmp_path):
        from sa_home_devlab.executor.agent_worker import AgentWorker
        hub = _make_hub()
        models = MagicMock()
        sandbox_factory = MagicMock()
        settings = _make_agent_settings(tmp_path)
        catalog = MagicMock()
        busy = _make_busy()
        worker = AgentWorker(hub, models, sandbox_factory, settings, catalog, busy)
        assert callable(worker.recover)

    def test_pending_messages_empty_initially(self, tmp_path):
        from sa_home_devlab.executor.agent_worker import AgentWorker
        hub = _make_hub()
        models = MagicMock()
        sandbox_factory = MagicMock()
        settings = _make_agent_settings(tmp_path)
        catalog = MagicMock()
        busy = _make_busy()
        worker = AgentWorker(hub, models, sandbox_factory, settings, catalog, busy)
        assert worker.pending_messages == []


class TestWorkerLoops:
    def test_init(self, tmp_path):
        from sa_home_devlab.executor.worker import WorkerLoops
        hub = _make_hub()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        loops = WorkerLoops(hub, settings, busy)
        assert loops is not None

    def test_beat_sends_heartbeat(self, tmp_path):
        from sa_home_devlab.executor.worker import WorkerLoops
        hub = _make_hub()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        loops = WorkerLoops(hub, settings, busy)
        with patch.object(hub, "heartbeat", new_callable=AsyncMock, return_value={"queued": 0}):
            asyncio.run(loops.beat())

    def test_run_loops_creates_tasks(self, tmp_path):
        from sa_home_devlab.executor.worker import WorkerLoops
        hub = _make_hub()
        settings = _make_worker_settings(tmp_path)
        busy = _make_busy()
        loops = WorkerLoops(hub, settings, busy)
        assert hasattr(loops, "run_loops")
        assert callable(loops.run_loops)
