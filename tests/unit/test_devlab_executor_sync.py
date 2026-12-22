from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import pytest


class TestAgentSandboxLocalSandbox:
    def test_local_sandbox_exists(self):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        assert LocalSandbox is not None

    def test_local_sandbox_init(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        assert sandbox is not None

    def test_local_sandbox_init_with_baseline(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        baseline = {"file.txt": "abc123"}
        sandbox = LocalSandbox(tmp_path, baseline)
        assert sandbox is not None

    def test_local_sandbox_init_with_base_root(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        base = tmp_path / "base"
        base.mkdir()
        sandbox = LocalSandbox(tmp_path, base_root=base)
        assert sandbox is not None

    def test_local_sandbox_read_bytes(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        (tmp_path / "test.txt").write_text("hello")
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.read_bytes("test.txt"))
        assert result == b"hello"

    def test_local_sandbox_read_bytes_missing(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.read_bytes("missing.txt"))
        assert result is None

    def test_local_sandbox_write_bytes(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        asyncio.run(sandbox.write_bytes("new.txt", b"data"))
        assert (tmp_path / "new.txt").read_bytes() == b"data"

    def test_local_sandbox_list_files(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        (tmp_path / "a.txt").write_text("a")
        (tmp_path / "b.txt").write_text("b")
        sandbox = LocalSandbox(tmp_path)
        files = asyncio.run(sandbox.list_files())
        assert files == ["a.txt", "b.txt"]

    def test_local_sandbox_changed_paths(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        (tmp_path / "a.txt").write_text("original")
        sandbox = LocalSandbox(tmp_path)
        (tmp_path / "a.txt").write_text("changed")
        changed = asyncio.run(sandbox.changed_paths())
        assert changed == ["a.txt"]

    def test_local_sandbox_changed_digests(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        (tmp_path / "a.txt").write_text("original")
        sandbox = LocalSandbox(tmp_path)
        (tmp_path / "a.txt").write_text("changed")
        digests = asyncio.run(sandbox.changed_digests())
        assert "a.txt" in digests

    def test_local_sandbox_base_bytes(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        base = tmp_path / "base"
        base.mkdir()
        (base / "file.txt").write_text("base content")
        sandbox = LocalSandbox(tmp_path, base_root=base)
        result = asyncio.run(sandbox.base_bytes("file.txt"))
        assert result == b"base content"

    def test_local_sandbox_base_bytes_no_base(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.base_bytes("file.txt"))
        assert result is None

    def test_local_sandbox_exec_on_base_no_base(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.exec_on_base(["echo", "test"], 10.0))
        assert result is None

    def test_local_sandbox_diff(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        base = tmp_path / "base"
        base.mkdir()
        (base / "file.txt").write_text("original")
        work = tmp_path / "work"
        work.mkdir()
        sandbox = LocalSandbox(work, base_root=base)
        (work / "file.txt").write_text("modified")
        result = asyncio.run(sandbox.diff())
        assert "modified" in result

    def test_local_sandbox_start(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.start())
        assert result is None

    def test_local_sandbox_stop(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.stop())
        assert result is None

    def test_local_sandbox_resume(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.resume())
        assert result is None

    def test_local_sandbox_aclose(self, tmp_path):
        from sa_home_devlab.agent.sandbox import LocalSandbox
        sandbox = LocalSandbox(tmp_path)
        result = asyncio.run(sandbox.aclose())
        assert result is None


class TestAgentSandboxManagedSandbox:
    def test_managed_sandbox_exists(self):
        from sa_home_devlab.agent.sandbox import ManagedSandbox
        assert ManagedSandbox is not None

    def test_managed_sandbox_is_protocol(self):
        from sa_home_devlab.agent.sandbox import ManagedSandbox
        assert hasattr(ManagedSandbox, 'start')
        assert hasattr(ManagedSandbox, 'stop')
        assert hasattr(ManagedSandbox, 'resume')
        assert hasattr(ManagedSandbox, 'aclose')


class TestAgentSandboxPipeSession:
    def test_pipe_session_exists(self):
        from sa_home_devlab.agent.sandbox import PipeSession
        assert PipeSession is not None

    def test_pipe_session_init(self):
        from sa_home_devlab.agent.sandbox import PipeSession
        session = PipeSession(["echo", "test"])
        assert session is not None

    def test_pipe_session_init_with_cwd(self):
        from sa_home_devlab.agent.sandbox import PipeSession
        session = PipeSession(["echo", "test"], cwd="/tmp")
        assert session is not None

    def test_pipe_session_close(self):
        from sa_home_devlab.agent.sandbox import PipeSession
        session = PipeSession(["echo", "test"])
        result = asyncio.run(session.close())
        assert result is None

    def test_pipe_session_kill(self):
        from sa_home_devlab.agent.sandbox import PipeSession
        session = PipeSession(["echo", "test"])
        result = asyncio.run(session.kill())
        assert result is None


class TestAgentSandboxSessionReply:
    def test_session_reply_exists(self):
        from sa_home_devlab.agent.sandbox import SessionReply
        assert SessionReply is not None

    def test_session_reply_init(self):
        from sa_home_devlab.agent.sandbox import SessionReply
        reply = SessionReply(b"data")
        assert reply.data == b"data"
        assert reply.timed_out is False
        assert reply.detail == ""

    def test_session_reply_with_timeout(self):
        from sa_home_devlab.agent.sandbox import SessionReply
        reply = SessionReply(None, timed_out=True)
        assert reply.data is None
        assert reply.timed_out is True

    def test_session_reply_with_detail(self):
        from sa_home_devlab.agent.sandbox import SessionReply
        reply = SessionReply(None, detail="error")
        assert reply.detail == "error"


class TestAgentSandboxCallHandler:
    def test_call_handler_exists(self):
        from sa_home_devlab.agent.sandbox import CallHandler
        assert CallHandler is not None


class TestAgentSandboxConstants:
    def test_not_found_exit_code(self):
        from sa_home_devlab.agent.sandbox import NOT_FOUND_EXIT_CODE
        assert NOT_FOUND_EXIT_CODE == 127

    def test_timeout_exit_code(self):
        from sa_home_devlab.agent.sandbox import TIMEOUT_EXIT_CODE
        assert TIMEOUT_EXIT_CODE == -1

    def test_binary_mark(self):
        from sa_home_devlab.agent.sandbox import BINARY_MARK
        assert BINARY_MARK == "[файл не текстовый]"

    def test_session_tick_s(self):
        from sa_home_devlab.agent.sandbox import SESSION_TICK_S
        assert SESSION_TICK_S == 0.5

    def test_session_close_grace_s(self):
        from sa_home_devlab.agent.sandbox import SESSION_CLOSE_GRACE_S
        assert SESSION_CLOSE_GRACE_S == 2.0

    def test_session_kill_wait_s(self):
        from sa_home_devlab.agent.sandbox import SESSION_KILL_WAIT_S
        assert SESSION_KILL_WAIT_S == 5.0


class TestAgentSandboxFunctions:
    def test_frame_function(self):
        from sa_home_devlab.agent.sandbox import frame
        result = frame(b"test")
        assert result == b"4\ntest"

    def test_call_request_function(self):
        from sa_home_devlab.agent.sandbox import call_request
        result = call_request(b'{"call": "test"}')
        assert result == {"call": "test"}

    def test_call_request_not_dict(self):
        from sa_home_devlab.agent.sandbox import call_request
        result = call_request(b"not json")
        assert result is None

    def test_failed_tests_function(self):
        from sa_home_devlab.agent.sandbox import failed_tests
        output = "FAILED test_a.py::test_one\nFAILED test_b.py::test_two"
        result = failed_tests(output)
        assert len(result) == 2

    def test_failed_test_ids_function(self):
        from sa_home_devlab.agent.sandbox import failed_test_ids
        output = "FAILED test_a.py::test_one - error\nFAILED test_b.py::test_two - error"
        result = failed_test_ids(output)
        assert len(result) == 2

    def test_reported_failures_function(self):
        from sa_home_devlab.agent.sandbox import reported_failures
        output = "2 failed, 3 passed"
        result = reported_failures(output)
        assert result == 2


class TestExecutorMirror:
    def test_mirror_module_exists(self):
        from sa_home_devlab.executor import mirror
        assert mirror is not None

    def test_git_runner_exists(self):
        from sa_home_devlab.executor.mirror import GitRunner
        assert GitRunner is not None

    def test_git_runner_init(self):
        from sa_home_devlab.executor.mirror import GitRunner
        runner = GitRunner("test-token")
        assert runner is not None

    def test_git_runner_env(self):
        from sa_home_devlab.executor.mirror import GitRunner
        runner = GitRunner("test-token")
        env = runner.env()
        assert env["GIT_TERMINAL_PROMPT"] == "0"
        assert "test-token" in env.get("GIT_CONFIG_VALUE_0", "")

    def test_project_mirror_exists(self):
        from sa_home_devlab.executor.mirror import ProjectMirror
        assert ProjectMirror is not None

    def test_project_mirror_init(self, tmp_path):
        from sa_home_devlab.executor.mirror import ProjectMirror
        mirror = ProjectMirror(tmp_path / "git", "https://example.com", "token")
        assert mirror.git_dir == tmp_path / "git"
        assert mirror.url == "https://example.com"

    def test_git_error_exists(self):
        from sa_home_devlab.git_mirror import GitError
        assert GitError is not None

    def test_check_project_name_valid(self):
        from sa_home_devlab.executor.mirror import check_project_name
        result = check_project_name("valid-project")
        assert result == "valid-project"

    def test_check_project_name_invalid(self):
        from sa_home_devlab.executor.mirror import check_project_name
        from sa_home_devlab.git_mirror import GitError
        with pytest.raises(GitError):
            check_project_name("invalid project")

    def test_remote_url_function(self):
        from sa_home_devlab.executor.mirror import remote_url
        result = remote_url("https://hub.example.com", "project")
        assert "project" in result

    def test_project_name_regex(self):
        from sa_home_devlab.executor.mirror import PROJECT_NAME
        assert PROJECT_NAME.match("valid") is not None
        assert PROJECT_NAME.match("invalid name") is None


class TestExecutorSpec:
    def test_spec_module_exists(self):
        from sa_home_devlab.executor import spec
        assert spec is not None

    def test_project_spec_exists(self):
        from sa_home_devlab.executor.spec import ProjectSpec
        assert ProjectSpec is not None

    def test_project_spec_default(self):
        from sa_home_devlab.executor.spec import ProjectSpec
        spec = ProjectSpec()
        assert spec.project == ""

    def test_test_section_exists(self):
        from sa_home_devlab.executor.spec import TestSection
        assert TestSection is not None

    def test_test_section_default(self):
        from sa_home_devlab.executor.spec import TestSection
        section = TestSection()
        assert section.cmd == ""
        assert section.timeout_s == 1800.0

    def test_agent_section_exists(self):
        from sa_home_devlab.executor.spec import AgentSection
        assert AgentSection is not None

    def test_agent_section_default(self):
        from sa_home_devlab.executor.spec import AgentSection
        section = AgentSection()
        assert section.rules == []
        assert section.command_timeout_s == 300.0

    def test_parse_spec_none(self):
        from sa_home_devlab.executor.spec import ProjectSpec, parse_spec
        result = parse_spec(None)
        assert isinstance(result, ProjectSpec)

    def test_parse_spec_valid(self):
        from sa_home_devlab.executor.spec import parse_spec
        data = b'project = "test"\n'
        result = parse_spec(data)
        assert result.project == "test"

    def test_spec_error_exists(self):
        from sa_home_devlab.executor.spec import SpecError
        assert SpecError is not None

    def test_spec_file_constant(self):
        from sa_home_devlab.executor.spec import SPEC_FILE
        assert SPEC_FILE == ".devlab.toml"

    def test_default_timeout_s(self):
        from sa_home_devlab.executor.spec import DEFAULT_TIMEOUT_S
        assert DEFAULT_TIMEOUT_S == 1800.0

    def test_default_command_timeout_s(self):
        from sa_home_devlab.executor.spec import DEFAULT_COMMAND_TIMEOUT_S
        assert DEFAULT_COMMAND_TIMEOUT_S == 300.0

    def test_external_spec_function(self, tmp_path):
        from sa_home_devlab.executor.spec import external_spec
        result = external_spec(tmp_path, "nonexistent")
        assert result is None

    def test_external_spec_found(self, tmp_path):
        from sa_home_devlab.executor.spec import external_spec
        (tmp_path / "project.toml").write_text("[project]")
        result = external_spec(tmp_path, "project")
        assert result == tmp_path / "project.toml"

    def test_read_external_rule_function(self, tmp_path):
        from sa_home_devlab.executor.spec import read_external_rule
        result = read_external_rule(tmp_path, "nonexistent")
        assert result is None

    def test_load_project_spec_function(self, tmp_path):
        from sa_home_devlab.executor.spec import load_project_spec
        result = asyncio.run(load_project_spec(None, "test", AsyncMock(return_value=None)))
        assert isinstance(result, tuple)
        assert len(result) == 2


class TestExecutorSilenceRelay:
    def test_silence_relay_module_exists(self):
        from sa_home_devlab.executor import silence_relay
        assert silence_relay is not None

    def test_silence_relay_exists(self):
        from sa_home_devlab.executor.silence_relay import SilenceRelay
        assert SilenceRelay is not None

    def test_silence_relay_init(self):
        from sa_home_devlab.executor.silence_relay import SilenceRelay
        relay = SilenceRelay("http://example.com")
        assert relay is not None

    def test_silence_relay_init_with_timeout(self):
        from sa_home_devlab.executor.silence_relay import SilenceRelay
        relay = SilenceRelay("http://example.com", timeout_s=5.0)
        assert relay is not None

    def test_silence_relay_timeout_constant(self):
        from sa_home_devlab.executor.silence_relay import SILENCE_RELAY_TIMEOUT_S
        assert SILENCE_RELAY_TIMEOUT_S == 10.0

    def test_silence_relay_close(self):
        from sa_home_devlab.executor.silence_relay import SilenceRelay
        relay = SilenceRelay("http://example.com")
        result = asyncio.run(relay.close())
        assert result is None


class TestExecutorAgentSandbox:
    def test_agent_sandbox_module_exists(self):
        from sa_home_devlab.executor import agent_sandbox
        assert agent_sandbox is not None

    def test_podman_sandbox_exists(self):
        from sa_home_devlab.executor.agent_sandbox import PodmanSandbox
        assert PodmanSandbox is not None

    def test_sandbox_request_exists(self):
        from sa_home_devlab.executor.agent_sandbox import SandboxRequest
        assert SandboxRequest is not None

    def test_sandbox_request_fields(self, tmp_path):
        from sa_home_devlab.agent.spec import AgentSpec
        from sa_home_devlab.executor.agent_sandbox import SandboxRequest
        from sa_home_devlab.executor.spec import ProjectSpec
        request = SandboxRequest(
            job_id="test-job",
            workdir=tmp_path,
            project=ProjectSpec(),
            spec=AgentSpec(),
            baseline={},
        )
        assert request.job_id == "test-job"
        assert request.workdir == tmp_path

    def test_podman_sandbox_factory_exists(self):
        from sa_home_devlab.executor.agent_sandbox import podman_sandbox_factory
        assert podman_sandbox_factory is not None

    def test_podman_sandbox_factory_returns_callable(self):
        from sa_home_devlab.config import DevlabConfig
        from sa_home_devlab.executor.agent_sandbox import podman_sandbox_factory
        cfg = DevlabConfig()
        factory = podman_sandbox_factory(cfg)
        assert callable(factory)
