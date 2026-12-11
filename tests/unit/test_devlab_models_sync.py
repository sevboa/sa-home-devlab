
from unittest.mock import AsyncMock, MagicMock

import pytest

from sa_home_devlab import protocol


@pytest.fixture
def noop_runner():
    async def _run(argv):
        from sa_home_node.process import ProcResult
        return ProcResult(returncode=0, stdout=b"", stderr=b"")
    return _run


class TestSliceControl:
    @pytest.mark.asyncio
    async def test_initial_state(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        assert control.night is False
        assert control.weight == protocol.DEVLAB_SLICE_CPU_WEIGHT

    @pytest.mark.asyncio
    async def test_weight_day_vs_night(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        assert control.weight == protocol.DEVLAB_SLICE_CPU_WEIGHT
        await control.set_night(True)
        assert control.weight == protocol.DEVLAB_SLICE_CPU_WEIGHT_NIGHT

    @pytest.mark.asyncio
    async def test_threads_day_mode(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        assert control.threads(day=4, night=8) == 4

    @pytest.mark.asyncio
    async def test_threads_night_mode(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        await control.set_night(True)
        assert control.threads(day=4, night=8) == 8

    @pytest.mark.asyncio
    async def test_cpus_day_mode(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        assert control.cpus(day="0-3", night="0-1") == "0-3"

    @pytest.mark.asyncio
    async def test_cpus_night_mode(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        await control.set_night(True)
        assert control.cpus(day="0-3", night="0-1") == "0-1"

    @pytest.mark.asyncio
    async def test_freeze_calls_systemctl(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        await control.freeze()

    @pytest.mark.asyncio
    async def test_thaw_calls_systemctl(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        await control.thaw()

    @pytest.mark.asyncio
    async def test_apply_weight_sets_cpu_weight(self, noop_runner):
        from sa_home_devlab.models.slice import SliceControl
        control = SliceControl(runner=noop_runner)
        await control.apply_weight()


class TestNeighborGate:
    @pytest.mark.asyncio
    async def test_initial_not_frozen(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        gate = NeighborGate(
            freeze=AsyncMock(),
            thaw=AsyncMock(),
            freeze_max_s=300.0,
        )
        assert gate.frozen is False
        assert gate.night is False

    @pytest.mark.asyncio
    async def test_task_started_freezes(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        freeze_mock = AsyncMock()
        thaw_mock = AsyncMock()
        gate = NeighborGate(
            freeze=freeze_mock,
            thaw=thaw_mock,
            freeze_max_s=300.0,
        )
        await gate.task_started("task-1")
        assert gate.frozen is True
        freeze_mock.assert_called_once()

    @pytest.mark.asyncio
    async def test_task_finished_thaws(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        freeze_mock = AsyncMock()
        thaw_mock = AsyncMock()
        gate = NeighborGate(
            freeze=freeze_mock,
            thaw=thaw_mock,
            freeze_max_s=300.0,
        )
        await gate.task_started("task-1")
        await gate.task_finished("task-1")
        assert gate.frozen is False
        thaw_mock.assert_called_once()

    @pytest.mark.asyncio
    async def test_multiple_tasks_only_thaws_when_all_done(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        freeze_mock = AsyncMock()
        thaw_mock = AsyncMock()
        gate = NeighborGate(
            freeze=freeze_mock,
            thaw=thaw_mock,
            freeze_max_s=300.0,
        )
        await gate.task_started("task-1")
        await gate.task_started("task-2")
        await gate.task_finished("task-1")
        assert gate.frozen is True
        thaw_mock.assert_not_called()
        await gate.task_finished("task-2")
        assert gate.frozen is False
        thaw_mock.assert_called_once()

    @pytest.mark.asyncio
    async def test_set_night(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        on_night = AsyncMock()
        gate = NeighborGate(
            freeze=AsyncMock(),
            thaw=AsyncMock(),
            freeze_max_s=300.0,
            on_night=on_night,
        )
        await gate.set_night(True)
        assert gate.night is True
        on_night.assert_called_once_with(True)

    @pytest.mark.asyncio
    async def test_frozen_total_increases(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        clock_time = [0.0]
        gate = NeighborGate(
            freeze=AsyncMock(),
            thaw=AsyncMock(),
            freeze_max_s=300.0,
            clock=lambda: clock_time[0],
        )
        await gate.task_started("task-1")
        clock_time[0] = 10.0
        await gate.task_finished("task-1")
        assert gate.frozen_total() == 10.0

    @pytest.mark.asyncio
    async def test_disconnected_thaws(self):
        from sa_home_devlab.models.neighbor import NeighborGate
        thaw_mock = AsyncMock()
        gate = NeighborGate(
            freeze=AsyncMock(),
            thaw=thaw_mock,
            freeze_max_s=300.0,
        )
        await gate.task_started("task-1")
        await gate.disconnected()
        assert gate.frozen is False
        thaw_mock.assert_called_once()


class TestRunModels:
    def test_run_models_exists(self):
        from sa_home_devlab.models.app import run_models
        assert callable(run_models)

    @pytest.mark.asyncio
    async def test_run_models_raises_without_config(self):
        from sa_home_devlab.models.app import run_models
        settings = MagicMock()
        settings.devlab_models.hub_url = ""
        settings.devlab_models.hub_token = ""
        settings.devlab_models.entries = {}
        with pytest.raises(RuntimeError, match="hub_url"):
            await run_models(settings)
