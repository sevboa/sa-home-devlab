from __future__ import annotations

import pytest
from pydantic import BaseModel
from sa_home_node.process import ProcResult

from sa_home_devlab.address import ADDRESS_TIMEOUT_S, resolve_bind_address
from sa_home_devlab.executor import state_io
from sa_home_devlab.models import app as models_app


class SampleState(BaseModel):
    count: int = 0
    note: str = ""


def test_load_model_returns_default_when_missing(tmp_path):
    loaded = state_io.load_model(SampleState, tmp_path / "missing.json")
    assert loaded == SampleState()


def test_save_model_uses_atomic_write_text_and_roundtrips(tmp_path, monkeypatch):
    calls: list[tuple[object, str]] = []
    real_write = state_io.atomic_write_text

    def spy_write(path, text, mode=None):
        calls.append((path, text))
        real_write(path, text, mode=mode)

    monkeypatch.setattr(state_io, "atomic_write_text", spy_write)
    target = tmp_path / "nested" / "state.json"
    saved = SampleState(count=7, note="ok")
    state_io.save_model(saved, target)
    assert len(calls) == 1
    assert calls[0][0] == target
    assert state_io.load_model(SampleState, target) == saved
    assert [p.name for p in target.parent.iterdir()] == ["state.json"]


def test_save_model_leaves_no_temp_on_replace_error(tmp_path, monkeypatch):
    def boom(src, dst):
        raise OSError("replace failed")

    monkeypatch.setattr("sa_home_node.files.os.replace", boom)
    with pytest.raises(OSError):
        state_io.save_model(SampleState(count=1), tmp_path / "state.json")
    assert list(tmp_path.iterdir()) == []


async def test_resolve_bind_address_passes_explicit_timeout(monkeypatch):
    seen: list[float | None] = []

    async def fake_run(argv, *, timeout=None, **kwargs):
        seen.append(timeout)
        return ProcResult(0, b"10.0.0.2\n", b"")

    monkeypatch.setattr("sa_home_devlab.address.run", fake_run)
    assert await resolve_bind_address("", ["addr"]) == "10.0.0.2"
    assert seen == [ADDRESS_TIMEOUT_S]


async def test_slice_command_passes_explicit_timeout(monkeypatch):
    seen: list[float | None] = []

    async def fake_run(argv, *, timeout=None, **kwargs):
        seen.append(timeout)
        return ProcResult(0, b"", b"")

    monkeypatch.setattr(models_app, "_run_process", fake_run)
    await models_app._run_slice_command(["systemctl", "--user", "freeze", "x.slice"])
    assert seen == [models_app.SLICE_COMMAND_TIMEOUT_S]
