from __future__ import annotations

import asyncio
import subprocess

import pytest

HUB_URL = "http://hub.local:8720"
TOKEN = "dlh_test_token_abc"
CLIENT_ID = "test-node"
PROJECT = "demo-project"


@pytest.fixture
def token_file(tmp_path):
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n")
    return str(path)


@pytest.fixture
def missing_token_file(tmp_path):
    return str(tmp_path / "no-such-token")


class FakeSettings:
    def __init__(self, hub_url=HUB_URL, node_id=CLIENT_ID):
        self.devlab_hub = type("HubCfg", (), {"hub_node": "hub.local", "port": 8720})()
        self.node = type("NodeCfg", (), {"id": node_id})()
        self.swarm = type("SwarmCfg", (), {"token": "swarm-token"})()


def test_connect_success(capsys, token_file):
    from sa_home_devlab.connect import connect

    async def fake_fetch(url, swarm_token):
        return TOKEN

    fake_runner_calls = []

    def fake_runner(argv):
        fake_runner_calls.append(argv)
        return 0

    def fake_which(name):
        return "/usr/bin/claude"

    settings = FakeSettings()
    code = asyncio.run(
        connect(
            settings,
            token_path=token_file,
            skills_dir="/tmp/skills",
            fetch=fake_fetch,
            runner=fake_runner,
            which=fake_which,
        )
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "Токен записан" in captured.out
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err


def test_connect_network_error(capsys, token_file):
    from sa_home_devlab.connect import ConnectError, connect

    async def fake_fetch(url, swarm_token):
        raise ConnectError("хаб недоступен: ConnectionRefused")

    settings = FakeSettings()
    code = asyncio.run(
        connect(
            settings,
            token_path=token_file,
            skills_dir="/tmp/skills",
            fetch=fake_fetch,
            runner=lambda argv: 0,
            which=lambda name: None,
        )
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_connect_invalid_params(capsys, token_file):
    from sa_home_devlab.connect import connect

    async def fake_fetch(url, swarm_token):
        return TOKEN

    def fake_runner(argv):
        return 1

    def fake_which(name):
        return None

    settings = FakeSettings()
    code = asyncio.run(
        connect(
            settings,
            token_path=token_file,
            skills_dir="/tmp/skills",
            fetch=fake_fetch,
            runner=fake_runner,
            which=fake_which,
        )
    )
    assert code == 0


def test_snapshot_success(capsys, tmp_path, token_file, monkeypatch):
    from sa_home_devlab.snapshot import snapshot

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "file.txt").write_text("content")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    push_calls = []
    original_run = subprocess.run

    def fake_run(argv, **kwargs):
        if "push" in argv:
            push_calls.append(argv)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return original_run(argv, **kwargs)

    monkeypatch.setattr("subprocess.run", fake_run)

    settings = FakeSettings()
    code = snapshot(
        settings,
        project=PROJECT,
        client=CLIENT_ID,
        cwd=repo,
        token_path=token_file,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert captured.out.strip()
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err


def test_snapshot_network_error(capsys, tmp_path, token_file, monkeypatch):
    from sa_home_devlab.snapshot import snapshot

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "file.txt").write_text("content")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    original_run = subprocess.run

    def fake_run(argv, **kwargs):
        if "push" in argv:
            return type("R", (), {"returncode": 1, "stdout": "", "stderr": "push failed"})()
        return original_run(argv, **kwargs)

    monkeypatch.setattr("subprocess.run", fake_run)

    settings = FakeSettings()
    code = snapshot(
        settings,
        project=PROJECT,
        client=CLIENT_ID,
        cwd=repo,
        token_path=token_file,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err
    assert TOKEN not in captured.err


def test_snapshot_invalid_params(capsys, tmp_path, missing_token_file):
    from sa_home_devlab.snapshot import snapshot

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

    settings = FakeSettings()
    code = snapshot(
        settings,
        project=PROJECT,
        client=CLIENT_ID,
        cwd=repo,
        token_path=missing_token_file,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_wait_command_success(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    poll_calls = []

    def fake_poll(url, token, job_id):
        poll_calls.append((url, token, job_id))
        return {"status": "done", "result": "ok"}

    settings = FakeSettings()
    code = wait_command(
        settings,
        ["job-123"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "job-123" in captured.out
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err


def test_wait_command_timeout(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    time_counter = [0.0]

    def fake_poll(url, token, job_id):
        return {"status": "running"}

    def fake_sleep(seconds):
        time_counter[0] += seconds

    def fake_clock():
        return time_counter[0]

    settings = FakeSettings()
    code = wait_command(
        settings,
        ["job-456"],
        interval=10.0,
        timeout=30.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=fake_sleep,
        clock=fake_clock,
    )
    captured = capsys.readouterr()
    assert code == 124
    assert "Тайм-аут" in captured.err


def test_wait_command_hub_error(capsys, token_file):
    from sa_home_devlab.snapshot import HubUnavailable, wait_command

    call_count = [0]

    def fake_poll(url, token, job_id):
        call_count[0] += 1
        raise HubUnavailable("connection refused")

    settings = FakeSettings()
    code = wait_command(
        settings,
        ["job-789"],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=fake_poll,
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_wait_command_invalid_params(capsys, token_file):
    from sa_home_devlab.snapshot import wait_command

    settings = FakeSettings()
    code = wait_command(
        settings,
        [],
        interval=1.0,
        timeout=60.0,
        token_path=token_file,
        poll=lambda u, t, j: {},
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_watch_command_success(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    call_count = [0]

    def fake_call(url, token, tool_name, arguments):
        call_count[0] += 1
        if call_count[0] == 1:
            return {
                "messages": [
                    {
                        "seq": 1,
                        "job_id": "job-1",
                        "kind": "done",
                        "payload": {"result": "ok"},
                        "read": False,
                    }
                ],
                "cursor": 1,
            }
        return {"messages": [], "cursor": 1}

    settings = FakeSettings()
    code = watch_command(
        settings,
        interval=1.0,
        timeout=60.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=lambda s: None,
        clock=lambda: call_count[0] * 10.0,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "job-1" in captured.out


def test_watch_command_hub_error(capsys, token_file):
    from sa_home_devlab.snapshot import HubUnavailable, watch_command

    def fake_call(url, token, tool_name, arguments):
        raise HubUnavailable("connection refused")

    settings = FakeSettings()
    code = watch_command(
        settings,
        interval=1.0,
        timeout=60.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=fake_call,
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_watch_command_invalid_params(capsys, token_file):
    from sa_home_devlab.snapshot import watch_command

    settings = FakeSettings()
    code = watch_command(
        settings,
        interval=-1.0,
        timeout=60.0,
        kinds=None,
        jobs=None,
        token_path=token_file,
        call=lambda u, t, n, a: {},
        sleep=lambda s: None,
        clock=lambda: 0.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_reviews_command_success(capsys, token_file):
    from sa_home_devlab.snapshot import reviews_command

    def fake_call(url, token, tool_name, arguments):
        return {
            "reviews": [
                {
                    "model": "model-a",
                    "verdict": "accepted",
                    "issues": [],
                    "tokens": 100,
                }
            ]
        }

    settings = FakeSettings()
    code = reviews_command(
        settings,
        model="model-a",
        since="2025-01-01",
        token_path=token_file,
        call=fake_call,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert "model-a" in captured.out


def test_reviews_command_hub_error(capsys, token_file):
    from sa_home_devlab.snapshot import HubUnavailable, reviews_command

    def fake_call(url, token, tool_name, arguments):
        raise HubUnavailable("connection refused")

    settings = FakeSettings()
    code = reviews_command(
        settings,
        model="",
        since="",
        token_path=token_file,
        call=fake_call,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_reviews_command_invalid_params(capsys, missing_token_file):
    from sa_home_devlab.snapshot import reviews_command

    settings = FakeSettings()
    code = reviews_command(
        settings,
        model="",
        since="",
        token_path=missing_token_file,
        call=lambda u, t, n, a: {},
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_drain_command_success(capsys):
    from sa_home_devlab.drain import drain_command

    park_called = []
    restart_called = []

    def fake_park():
        park_called.append(True)

    def fake_state():
        return {"busy": False}

    def fake_restart():
        restart_called.append(True)

    code = drain_command(
        park=fake_park,
        state=fake_state,
        restart=fake_restart,
        sleep=lambda s: None,
        clock=lambda: 0.0,
        interval=1.0,
        timeout=60.0,
    )
    assert code == 0
    assert len(park_called) == 1
    assert len(restart_called) == 1


def test_drain_command_timeout(capsys):
    from sa_home_devlab.drain import drain_command

    time_counter = [0.0]

    def fake_park():
        pass

    def fake_state():
        return {"busy": True}

    def fake_sleep(seconds):
        time_counter[0] += seconds

    def fake_clock():
        return time_counter[0]

    code = drain_command(
        park=fake_park,
        state=fake_state,
        restart=lambda: None,
        sleep=fake_sleep,
        clock=fake_clock,
        interval=10.0,
        timeout=30.0,
    )
    captured = capsys.readouterr()
    assert code == 124
    assert "не освободился" in captured.err


def test_drain_command_error(capsys):
    from sa_home_devlab.drain import drain_command

    def fake_park():
        raise OSError("socket unavailable")

    code = drain_command(
        park=fake_park,
        state=lambda: {"busy": False},
        restart=lambda: None,
        sleep=lambda s: None,
        clock=lambda: 0.0,
        interval=1.0,
        timeout=60.0,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "недоступен" in captured.err


def test_branch_command_success(capsys, tmp_path, token_file, monkeypatch):
    import subprocess

    from sa_home_devlab.snapshot import branch_command

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "file.txt").write_text("content")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    push_calls = []
    original_run = subprocess.run

    def fake_run(argv, **kwargs):
        if "push" in argv:
            push_calls.append(argv)
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return original_run(argv, **kwargs)

    monkeypatch.setattr("subprocess.run", fake_run)

    settings = FakeSettings()
    code = branch_command(
        settings,
        action="base",
        names=["main"],
        project=PROJECT,
        ref="HEAD",
        cwd=repo,
        token_path=token_file,
    )
    captured = capsys.readouterr()
    assert code == 0
    assert TOKEN not in captured.out
    assert TOKEN not in captured.err


def test_branch_command_network_error(capsys, tmp_path, token_file, monkeypatch):
    import subprocess

    from sa_home_devlab.snapshot import branch_command

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    (repo / "file.txt").write_text("content")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=repo, check=True)

    original_run = subprocess.run

    def fake_run(argv, **kwargs):
        if "push" in argv:
            return type("R", (), {"returncode": 1, "stdout": "", "stderr": "push failed"})()
        return original_run(argv, **kwargs)

    monkeypatch.setattr("subprocess.run", fake_run)

    settings = FakeSettings()
    code = branch_command(
        settings,
        action="base",
        names=["main"],
        project=PROJECT,
        ref="HEAD",
        cwd=repo,
        token_path=token_file,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err


def test_branch_command_invalid_params(capsys, tmp_path, token_file):
    import subprocess

    from sa_home_devlab.snapshot import branch_command

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)

    settings = FakeSettings()
    code = branch_command(
        settings,
        action="base",
        names=[],
        project=PROJECT,
        ref="HEAD",
        cwd=repo,
        token_path=token_file,
    )
    captured = capsys.readouterr()
    assert code == 1
    assert "Ошибка" in captured.err
