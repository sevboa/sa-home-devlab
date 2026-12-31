import asyncio
import io
import json
import tarfile
from dataclasses import dataclass

import pytest


@dataclass
class FakeProcResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode()


IMAGE = "docker.io/library/python:3.13-slim"


def _tar_with(name: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class FakeWrapper:
    def __init__(
        self,
        exec_code: int = 0,
        exec_out: bytes = b"ok\n",
        images: list[str] | None = None,
        junit: bytes | None = None,
        block_exec: bool = False,
        fail: set[str] | None = None,
    ) -> None:
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.exec_code = exec_code
        self.exec_out = exec_out
        self.images = images or []
        self.junit = junit
        self.block_exec = block_exec
        self.fail = fail or set()
        self.exec_started = asyncio.Event()
        self.killed = asyncio.Event()

    def commands(self) -> list[str]:
        return [argv[5] for argv, _ in self.calls]

    def args_of(self, command: str) -> list[list[str]]:
        return [argv[5:] for argv, _ in self.calls if argv[5] == command]

    async def __call__(self, argv, *, input=None, timeout=None, **kwargs) -> FakeProcResult:
        self.calls.append((list(argv), input))
        command = argv[5]
        if command in self.fail:
            return FakeProcResult(1, b"boom\n", b"")
        if command == "images":
            listing = [{"Names": [f"localhost/devlab/{tag}:latest"]} for tag in self.images]
            return FakeProcResult(0, json.dumps(listing).encode(), b"")
        if command == "exec":
            self.exec_started.set()
            if self.block_exec:
                await self.killed.wait()
                return FakeProcResult(137, b"", b"")
            return FakeProcResult(self.exec_code, self.exec_out, b"")
        if command == "rm" and self.exec_started.is_set():
            self.killed.set()
        if command == "sync-out":
            if self.junit is None:
                return FakeProcResult(2, b"", b"")
            return FakeProcResult(0, _tar_with(self._junit_file(), self.junit), b"")
        return FakeProcResult(0, b"", b"")

    @staticmethod
    def _junit_file() -> str:
        from sa_home_devlab.executor.runner import JUNIT_FILE

        return JUNIT_FILE


def _make_runner(fake, **cfg):
    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor import podman

    return podman.PodmanTestRunner(DevlabConfig(**cfg), spawn=fake)


def _request(tmp_path, **kwargs):
    from sa_home_devlab.executor.runner import RunRequest

    (tmp_path / "pyproject.toml").write_text("x = 1\n")
    base = {
        "job_id": "abc123",
        "workdir": tmp_path,
        "argv": ("python", "-m", "pytest", "-q"),
        "timeout_s": 60,
        "setup": ("pip install pytest",),
        "setup_files": ("pyproject.toml",),
    }
    base.update(kwargs)
    return RunRequest(**base)


async def test_full_pipeline_argv_and_junit(tmp_path):
    from sa_home_devlab.executor import wrapper
    from sa_home_devlab.executor.runner import JUNIT_FILE
    from sa_home_devlab.fixups.devlab import DEVLAB_WRAPPER_PATH

    fake = FakeWrapper(junit=b"<testsuites/>")
    runner = _make_runner(fake)
    result = await runner.run(_request(tmp_path))
    await runner.aclose()
    assert result.exit_code == 0 and result.output == b"ok\n" and not result.timed_out
    assert fake.commands() == [
        "sync-in",
        "images",
        "build",
        "rm",
        "create",
        "exec",
        "sync-out",
        "rm",
        "clean",
    ]
    wrapper_path = str(DEVLAB_WRAPPER_PATH)
    assert fake.calls[0][0][:5] == ["sudo", "-n", "-u", "devlab", wrapper_path]
    tag = fake.args_of("build")[0][2]
    assert fake.args_of("create")[0][1:] == ["abc123", tag, "12", "24g", "6-11,18-23"]
    backstop = str(wrapper.exec_backstop(60))
    assert fake.args_of("exec")[0][1:] == ["abc123", backstop, "python -m pytest -q"]
    assert fake.args_of("sync-out")[0][1:] == ["abc123", JUNIT_FILE]
    assert (tmp_path / JUNIT_FILE).read_bytes() == b"<testsuites/>"
    dockerfile = fake.calls[fake.commands().index("build")][1].decode()
    assert dockerfile.startswith(f"FROM {IMAGE}\n")
    assert 'RUN ["sh", "-c", "pip install pytest"]' in dockerfile


async def test_cached_image_skips_build(tmp_path):
    from sa_home_devlab.executor import image as images

    req = _request(tmp_path)
    files = images.read_setup_files(tmp_path, req.setup_files)
    tag = images.image_tag(IMAGE, req.setup, files, ())
    fake = FakeWrapper(images=[tag])
    runner = _make_runner(fake)
    await runner.run(req)
    await runner.aclose()
    assert "build" not in fake.commands()


def test_image_tag_depends_on_content():
    from sa_home_devlab.executor import image as images

    base = images.image_tag("img", ["a"], {"f": b"1"}, ())
    assert base == images.image_tag("img", ["a"], {"f": b"1"}, ())
    assert base != images.image_tag("img2", ["a"], {"f": b"1"}, ())
    assert base != images.image_tag("img", ["b"], {"f": b"1"}, ())
    assert base != images.image_tag("img", ["a"], {"f": b"2"}, ())
    assert base != images.image_tag("img", ["a"], {"f": b"1"}, (("K", "v"),))


async def test_timeout_inside_container_sets_flag(tmp_path):
    fake = FakeWrapper(exec_code=124)
    result = await _make_runner(fake).run(_request(tmp_path))
    assert result.timed_out


async def test_outer_timeout_kills_container(tmp_path, monkeypatch):
    from sa_home_devlab.executor import wrapper

    monkeypatch.setattr(wrapper, "EXEC_GRACE_S", 0.05)
    fake = FakeWrapper(block_exec=True)
    runner = _make_runner(fake)
    result = await runner.run(_request(tmp_path, timeout_s=0.01))
    await runner.aclose()
    assert result.timed_out
    assert fake.commands()[-2:] == ["rm", "clean"]
    commands = fake.commands()
    assert "rm" in commands[commands.index("exec") : commands.index("sync-out")]


async def test_cancel_kills_container_and_run_returns(tmp_path):
    from sa_home_devlab.executor import podman

    fake = FakeWrapper(block_exec=True)
    runner = _make_runner(fake)
    task = asyncio.create_task(runner.run(_request(tmp_path)))
    await fake.exec_started.wait()
    await runner.cancel("abc123")
    result = await asyncio.wait_for(task, 5)
    assert result.exit_code == podman.CANCELLED_EXIT_CODE
    assert fake.commands()[-2:] == ["rm", "clean"]
    assert "sync-out" not in fake.commands()
    await runner.cancel("abc123")


async def test_result_returned_before_cleanup_finishes(tmp_path):
    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor import podman

    fake = FakeWrapper()
    release = asyncio.Event()
    inner = fake.__call__

    async def gated(argv, **kwargs):
        if argv[5] == "clean":
            await release.wait()
        return await inner(argv, **kwargs)

    runner = podman.PodmanTestRunner(DevlabConfig(), spawn=gated)
    result = await asyncio.wait_for(runner.run(_request(tmp_path)), 5)
    assert result.exit_code == 0
    assert "clean" not in fake.commands()
    release.set()
    await runner.aclose()
    assert fake.commands()[-1] == "clean"


class GatedCleanup:
    def __init__(self, fake: FakeWrapper) -> None:
        self.fake = fake
        self.release = asyncio.Event()
        self.reached = asyncio.Event()
        self.gate = True

    async def __call__(self, argv, **kwargs):
        if argv[5] == "clean" and self.gate:
            self.reached.set()
            await self.release.wait()
        return await self.fake(argv, **kwargs)


async def test_next_run_waits_for_pending_cleanup(tmp_path):
    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor import podman

    fake = FakeWrapper()
    gated = GatedCleanup(fake)
    runner = podman.PodmanTestRunner(DevlabConfig(), spawn=gated)
    await runner.run(_request(tmp_path))
    await gated.reached.wait()
    second = asyncio.create_task(runner.run(_request(tmp_path)))
    done, _ = await asyncio.wait({second}, timeout=0.05)
    assert not done
    assert fake.commands().count("sync-in") == 1
    gated.gate = False
    gated.release.set()
    await asyncio.wait_for(second, 5)
    await runner.aclose()
    assert fake.commands().count("sync-in") == 2
    assert fake.commands().count("clean") == 2


async def test_cancelled_waiter_does_not_abort_cleanup(tmp_path):
    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor import podman

    fake = FakeWrapper()
    gated = GatedCleanup(fake)
    runner = podman.PodmanTestRunner(DevlabConfig(), spawn=gated)
    await runner.run(_request(tmp_path))
    await gated.reached.wait()
    second = asyncio.create_task(runner.run(_request(tmp_path)))
    await asyncio.wait({second}, timeout=0.05)
    second.cancel()
    with pytest.raises(asyncio.CancelledError):
        await second
    assert "clean" not in fake.commands()
    gated.release.set()
    await runner.aclose()
    assert fake.commands().count("clean") == 1


async def test_cancel_unknown_job_is_noop():
    fake = FakeWrapper()
    await _make_runner(fake).cancel("nope")
    assert fake.calls == []


async def test_outer_cancellation_propagates_and_cleans(tmp_path):
    fake = FakeWrapper(block_exec=True)
    runner = _make_runner(fake)
    task = asyncio.create_task(runner.run(_request(tmp_path)))
    await fake.exec_started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake.commands()[-2:] == ["rm", "clean"]


async def test_build_failure_raises_and_cleans(tmp_path):
    from sa_home_devlab.executor import wrapper

    fake = FakeWrapper(fail={"build"})
    with pytest.raises(wrapper.RunnerError, match="сборка образа"):
        await _make_runner(fake).run(_request(tmp_path))
    assert fake.commands()[-2:] == ["rm", "clean"]
    assert "exec" not in fake.commands()


async def test_missing_junit_is_not_an_error(tmp_path):
    from sa_home_devlab.executor.runner import JUNIT_FILE

    result = await _make_runner(FakeWrapper(exec_code=1)).run(_request(tmp_path))
    assert result.exit_code == 1
    assert not (tmp_path / JUNIT_FILE).exists()


async def test_config_overrides_reach_create(tmp_path):
    fake = FakeWrapper()
    await _make_runner(fake, test_cpuset="0-3", test_cpus=4, test_memory="8g").run(_request(tmp_path))
    assert fake.args_of("create")[0][3:] == ["4", "8g", "0-3"]


@pytest.mark.parametrize("job_id", ["", "-x", "A b", "a/b", "a;b"])
def test_job_name_rejects_bad_ids(job_id):
    from sa_home_devlab.executor import wrapper

    with pytest.raises(wrapper.RunnerError):
        wrapper.job_name(job_id)


@pytest.mark.parametrize("name", ["/etc/passwd", "../x", "missing.toml", ""])
def test_setup_files_rejects_escapes(tmp_path, name):
    from sa_home_devlab.executor import image as images
    from sa_home_devlab.executor import wrapper

    with pytest.raises(wrapper.RunnerError):
        images.read_setup_files(tmp_path, [name])


@pytest.mark.parametrize("image", ["a b", "a\nRUN x", "-x", ""])
def test_image_rejects_injection(image):
    from sa_home_devlab.executor import image as images
    from sa_home_devlab.executor import wrapper

    with pytest.raises(wrapper.RunnerError):
        images.check_image(image)


def test_env_key_validated():
    from sa_home_devlab.executor import image as images
    from sa_home_devlab.executor import wrapper

    with pytest.raises(wrapper.RunnerError):
        images.containerfile("img", [], {}, (("A B", "1"),))


def test_build_runner_returns_podman_runner():
    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor import podman
    from sa_home_devlab.executor.app import build_runner

    assert isinstance(build_runner(DevlabConfig()), podman.PodmanTestRunner)


@pytest.mark.parametrize("field", ["test_cpuset", "test_memory"])
def test_config_validates_limits(field):
    from sa_home_devlab.config import DevlabConfig

    with pytest.raises(ValueError):
        DevlabConfig(**{field: "1; rm -rf /"})


def test_wrapper_client_spawns_real_processes_by_default():
    from sa_home_node.process import run

    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor.wrapper import WrapperClient

    assert WrapperClient(DevlabConfig())._spawn is run


def _shell_wrapper(script):
    from sa_home_node.process import run

    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor.wrapper import WrapperClient

    async def spawn(argv, **kwargs):
        return await run(["sh", "-c", script], **kwargs)

    return WrapperClient(DevlabConfig(), spawn=spawn)


async def test_build_output_failure_text_comes_from_file():
    from sa_home_devlab.executor.wrapper import RunnerError

    client = _shell_wrapper("echo boom; exit 3")
    with pytest.raises(RunnerError, match="сборка образа: код 3\nboom"):
        await client.checked_output_in_file("сборка образа", "build", input=b"FROM x\n")


async def test_cancelled_build_does_not_wait_for_orphaned_grandchild():
    client = _shell_wrapper("sleep 5 & echo building; wait")
    build = asyncio.create_task(client.checked_output_in_file("сборка образа", "build"))
    await asyncio.sleep(0.3)
    build.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(build, 2)


def test_cli_containerfile_contains_relay_entrypoint_and_home():
    from sa_home_devlab.executor import image as images

    text = images.cli_containerfile()
    assert "FROM docker.io/library/python:3.13.5-slim\n" in text
    assert 'ENV HOME="/home/agent"\n' in text
    assert 'COPY ["agy", "/usr/local/bin/agy"]\n' in text
    assert 'COPY ["external_relay.py", "/usr/local/bin/external_relay.py"]\n' in text
    assert 'ENTRYPOINT ["python3", "/usr/local/bin/external_relay.py"]\n' in text


async def test_wrapper_client_cli_run_query_and_stop():
    from sa_home_devlab.config import DevlabConfig
    from sa_home_devlab.executor.wrapper import WrapperClient
    from sa_home_devlab.fixups.devlab import DEVLAB_WRAPPER_PATH

    fake = FakeWrapper()
    spawned: list[tuple[tuple[str, ...], dict]] = []

    async def fake_spawn_process(*argv: str, **kwargs):
        spawned.append((argv, kwargs))
        return object()

    client = WrapperClient(DevlabConfig(), spawn=fake, spawn_process=fake_spawn_process)
    await client.cli_run("job-1", "agy-1", "ext-agy", 2.0, "4g", ["--model", "m"])
    assert spawned == [
        (
            (
                "sudo",
                "-n",
                "-u",
                "devlab",
                str(DEVLAB_WRAPPER_PATH),
                "cli-run",
                "job-1",
                "agy-1",
                "ext-agy",
                "2",
                "4g",
                "--model",
                "m",
            ),
            {
                "stdin": asyncio.subprocess.PIPE,
                "stdout": asyncio.subprocess.PIPE,
                "stderr": asyncio.subprocess.PIPE,
            },
        )
    ]
    await client.cli_query("agy-1", "ext-agy", ["usage", "--json"])
    await client.cli_stop("job-1", "TERM")
    assert fake.args_of("cli-query") == [["cli-query", "agy-1", "ext-agy", "usage", "--json"]]
    assert fake.args_of("cli-stop") == [["cli-stop", "job-1", "TERM"]]


@pytest.mark.parametrize("bad_name", ["", "-bad", "Bad", "a/b", "ext:1"])
def test_external_config_validates_login_and_image_tag(bad_name: str):
    from sa_home_devlab.config import DevlabConfig, DevlabExternalConfig

    with pytest.raises(ValueError):
        DevlabExternalConfig(driver="agy", enabled=True, image=bad_name, default_model="m")
    with pytest.raises(ValueError):
        DevlabConfig(
            external={
                bad_name: DevlabExternalConfig(
                    driver="agy", enabled=True, image="ext-agy", default_model="m"
                )
            }
        )
