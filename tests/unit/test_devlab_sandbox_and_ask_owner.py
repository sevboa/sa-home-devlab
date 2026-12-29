from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from sa_home_devlab import protocol as S
from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.loop_state import AgentStatus
from sa_home_devlab.agent.model import ModelReply, ToolCall, _prompt_lang
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import (
    ASK_OWNER_DENIED,
    ASK_OWNER_PROFILE_DENIED,
    ORDER_TEST_DENIED,
    api_functions,
    worker_argv,
)
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import (
    TOOL_ASK_OWNER,
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_ORDER_TEST,
    TOOL_SEARCH,
    ToolError,
)
from sa_home_devlab.config import DevlabProfileConfig
from sa_home_devlab.executor import agent_job_setup
from sa_home_devlab.executor.agent_state import JobRun
from sa_home_devlab.executor.agent_worker import AgentSettings, AgentWorker
from sa_home_devlab.wire import Job
from tests.unit.support.agent_fakes import (
    ScriptedChatModel,
    StaticCatalog,
    local_entry,
    tool_reply,
)
from tests.unit.test_devlab_agent import GREEN_TEST, make_loop

MODE_PARAMS = [
    pytest.param(dict(code_mode=True, prompt_style="cb_v5", prompt_lang="en"), id="cb_v5"),
    pytest.param(dict(code_mode=True, prompt_lang="en"), id="code_en"),
    pytest.param(dict(code_mode=True, prompt_lang="ru"), id="code_ru"),
    pytest.param(dict(code_mode=True, remote_style="r2", prompt_lang="en"), id="r2_en"),
    pytest.param(dict(code_mode=True, remote_style="r2", prompt_lang="ru"), id="r2_ru"),
    pytest.param(dict(code_mode=False), id="plain"),
]


@pytest.fixture
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


def _write_tree(root: Path, files: dict[str, str]) -> Path:
    for rel, content in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    return root


def _plugin_tree(root: Path) -> Path:
    return _write_tree(
        root,
        {
            "src/core_pkg/__init__.py": 'ORIGIN = "core"\n',
            "plugins/alpha/src/alpha_pkg/__init__.py": 'VALUE = "first"\n',
            "plugins/beta/src/beta_pkg/__init__.py": "",
            "plugins/beta/src/beta_pkg/mod.py": 'VALUE = "beta_mod"\n',
            "plugins/conftest.py": "MARKER = True\n",
            "plugins/no_src/file.py": "VALUE = 0\n",
        },
    )


def _make_job(model: str = "m-test", profile: str = "coder") -> Job:
    return Job(
        id="j1",
        kind=S.JOB_KIND_AGENT,
        project="demo",
        client="c1",
        model=model,
        task="task",
        base_branch="main",
        priority=0,
        status=S.STATUS_RUNNING,
        executor="ex1",
        created="2026-12-21T00:00:00+00:00",
        started="2026-12-21T00:00:00+00:00",
        finished=None,
        tokens=0,
        cost_usd=0.0,
        params={S.PARAM_PROFILE: profile},
    )


async def test_sandbox_prologue_adds_sorted_plugin_src_paths(tmp_path, current_python):
    root = _plugin_tree(tmp_path)
    box = ToolBox(LocalSandbox(root), AgentSpec(code_mode=True))
    code = (
        "import json, os, sys\n"
        "import alpha_pkg\n"
        "import beta_pkg.mod\n"
        "print(json.dumps({\n"
        '    "root": os.getcwd(),\n'
        '    "sys_path": list(sys.path),\n'
        '    "alpha": alpha_pkg.VALUE,\n'
        '    "beta": beta_pkg.mod.VALUE,\n'
        "}))"
    )
    try:
        outcome = await box.call(TOOL_EXECUTE, {"code": code})
    finally:
        await box._sandbox.session_close()
    assert not outcome.text.startswith("[скрипт упал]")
    data = json.loads(outcome.text)
    cwd = Path(data["root"])
    paths = data["sys_path"]
    assert data["alpha"] == "first"
    assert data["beta"] == "beta_mod"
    expected_order = [
        str(cwd),
        str(cwd / "src"),
        str(cwd / "plugins" / "alpha" / "src"),
        str(cwd / "plugins" / "beta" / "src"),
    ]
    indices = [paths.index(item) for item in expected_order]
    assert indices == sorted(indices)
    assert str(cwd / "plugins" / "conftest.py") not in paths
    assert str(cwd / "plugins" / "no_src") not in paths
    assert str(cwd / "plugins" / "no_src" / "src") not in paths


async def test_sandbox_prologue_without_plugins_dir(tmp_path, current_python):
    root = _write_tree(tmp_path, {"src/core_pkg/__init__.py": 'ORIGIN = "core"\n'})
    box = ToolBox(LocalSandbox(root), AgentSpec(code_mode=True))
    code = (
        "import json, os, sys\n"
        "import core_pkg\n"
        'print(json.dumps({"root": os.getcwd(), "sys_path": list(sys.path), "origin": core_pkg.ORIGIN}))'
    )
    try:
        outcome = await box.call(TOOL_EXECUTE, {"code": code})
    finally:
        await box._sandbox.session_close()
    assert not outcome.text.startswith("[скрипт упал]")
    data = json.loads(outcome.text)
    cwd = Path(data["root"])
    paths = data["sys_path"]
    assert data["origin"] == "core"
    assert paths.index(str(cwd)) < paths.index(str(cwd / "src"))
    plugins_prefix = str(cwd / "plugins")
    assert all(not entry.startswith(plugins_prefix) for entry in paths)


async def test_sandbox_drops_modified_plugin_module_between_calls(tmp_path, current_python):
    root = _plugin_tree(tmp_path)
    alpha_init = root / "plugins" / "alpha" / "src" / "alpha_pkg" / "__init__.py"
    box = ToolBox(LocalSandbox(root), AgentSpec(code_mode=True))
    try:
        first = await box.call(TOOL_EXECUTE, {"code": "import alpha_pkg\nprint(alpha_pkg.VALUE)"})
        alpha_init.write_text('VALUE = "second_value"\n')
        second = await box.call(TOOL_EXECUTE, {"code": "import alpha_pkg\nprint(alpha_pkg.VALUE)"})
    finally:
        await box._sandbox.session_close()
    assert first.text == "first"
    assert second.text == "second_value"


@pytest.mark.parametrize("spec_kwargs", MODE_PARAMS)
async def test_allow_ask_owner_false_hides_ask_owner_in_all_modes(tmp_path, spec_kwargs):
    spec = AgentSpec(**spec_kwargs, allow_ask_owner=False, expect_red=False)
    box = ToolBox(LocalSandbox(tmp_path), spec)
    assert TOOL_ASK_OWNER not in json.dumps(box.definitions)
    assert box.ask_owner_enabled is False
    assert box.ask_owner_denied_text == ASK_OWNER_PROFILE_DENIED
    if spec.code_mode:
        found = await box.call(TOOL_SEARCH, {"query": ""})
        assert TOOL_ASK_OWNER not in found.text


@pytest.mark.parametrize("spec_kwargs", MODE_PARAMS)
@pytest.mark.parametrize("allow_ask_owner", [True, False])
async def test_expect_red_disables_ask_owner_with_tester_denial(tmp_path, spec_kwargs, allow_ask_owner):
    spec = AgentSpec(**spec_kwargs, allow_ask_owner=allow_ask_owner, expect_red=True)
    box = ToolBox(LocalSandbox(tmp_path), spec)
    assert box.ask_owner_enabled is False
    assert box.ask_owner_denied_text == ASK_OWNER_DENIED
    assert TOOL_ASK_OWNER not in json.dumps(box.definitions)
    if spec.code_mode:
        found = await box.call(TOOL_SEARCH, {"query": ""})
        assert TOOL_ASK_OWNER not in found.text


@pytest.mark.parametrize("spec_kwargs", MODE_PARAMS)
@pytest.mark.parametrize(
    ("role_kwargs", "offered"),
    [
        ({}, False),
        ({"expect_red": True}, False),
        ({"allow_ask_owner": False}, False),
        ({"require_verdict": True}, True),
        ({"answers_question": True, "allow_ask_owner": False}, True),
    ],
    ids=["default", "expect-red", "no-ask", "verdict", "answer"],
)
async def test_order_test_is_offered_only_to_checking_and_answering_jobs(
    tmp_path, spec_kwargs, role_kwargs, offered
):
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec(**spec_kwargs, **role_kwargs))
    assert (TOOL_ORDER_TEST in json.dumps(box.definitions)) is offered
    if spec_kwargs["code_mode"]:
        found = await box.call(TOOL_SEARCH, {"query": ""})
        assert (TOOL_ORDER_TEST in found.text) is offered


async def test_order_test_from_a_script_without_the_right_is_denied_and_the_job_goes_on(
    tmp_path, current_python
):
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec(code_mode=True))
    args = {"path": "tests/unit/test_a.py", "reason": "неверный"}
    try:
        in_script = await box.call(TOOL_EXECUTE, {"code": "order_test('tests/unit/test_a.py', 'x')"})
        as_tool = await box.call(TOOL_ORDER_TEST, args)
    finally:
        await box._sandbox.session_close()
    for outcome in (in_script, as_tool):
        assert outcome.control is None
        assert outcome.denial == ORDER_TEST_DENIED
        assert ORDER_TEST_DENIED in outcome.text


async def test_order_test_tool_without_the_right_is_denied(tmp_path):
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec())
    with pytest.raises(ToolError, match="заказ не принят"):
        await box.call(TOOL_ORDER_TEST, {"path": "tests/unit/test_a.py", "reason": "неверный"})


@pytest.mark.parametrize("claude_read", [False, True])
@pytest.mark.parametrize("compact", [False, True])
def test_api_functions_respects_allow_ask_owner(claude_read, compact):
    assert TOOL_ASK_OWNER not in api_functions(
        claude_read=claude_read, compact=compact, allow_ask_owner=False
    )
    assert TOOL_ASK_OWNER in api_functions(
        claude_read=claude_read, compact=compact, allow_ask_owner=True
    )


@pytest.mark.parametrize(
    "spec_kwargs",
    [
        pytest.param(dict(code_mode=True, prompt_lang="en"), id="code_en"),
        pytest.param(dict(code_mode=True, remote_style="r2", prompt_lang="en"), id="r2_en"),
        pytest.param(dict(code_mode=True, prompt_style="cb_v5", prompt_lang="en"), id="cb_v5"),
    ],
)
def test_prompt_lang_remains_en_without_ask_owner(tmp_path, spec_kwargs):
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec(**spec_kwargs, allow_ask_owner=False))
    assert _prompt_lang(box.definitions) == "en"


@pytest.mark.parametrize(
    ("allow_ask_owner", "expect_red", "expected"),
    [
        (False, False, ASK_OWNER_PROFILE_DENIED),
        (True, True, ASK_OWNER_DENIED),
        (False, True, ASK_OWNER_DENIED),
    ],
)
async def test_ask_owner_in_script_raises_edit_error_with_expected_denial(
    tmp_path, current_python, allow_ask_owner, expect_red, expected
):
    spec = AgentSpec(code_mode=True, allow_ask_owner=allow_ask_owner, expect_red=expect_red)
    box = ToolBox(LocalSandbox(tmp_path), spec)
    caught_code = (
        "try:\n"
        '    ask_owner("вопрос?")\n'
        "except EditError as exc:\n"
        '    print("ERR:" + str(exc))\n'
    )
    try:
        caught = await box.call(TOOL_EXECUTE, {"code": caught_code})
        direct = await box.call(TOOL_EXECUTE, {"code": 'ask_owner("вопрос?")'})
    finally:
        await box._sandbox.session_close()
    assert caught.control is None
    assert f"ERR:{expected}" in caught.text
    assert direct.control is None
    assert direct.denial == expected
    assert expected in direct.text


@pytest.mark.parametrize("code_mode", [False, True])
async def test_agent_loop_denies_direct_ask_owner_call_and_continues(tmp_path, code_mode):
    model = ScriptedChatModel(
        ModelReply("", tool_calls=(ToolCall("c1", TOOL_ASK_OWNER, json.dumps({"question": "q"})),)),
        tool_reply(TOOL_FINISH, "c2", summary="done"),
    )
    spec = AgentSpec(
        test_argv=GREEN_TEST,
        diff_prefixes=("src/",),
        code_mode=code_mode,
        allow_ask_owner=False,
        allow_no_changes=True,
    )
    loop, _ = make_loop(tmp_path, model, spec=spec)

    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.FINISHED
    assert result.summary == "done"
    tool_messages = [
        message
        for message in model.seen[1]
        if message.get("role") == "tool" and message.get("tool_call_id") == "c1"
    ]
    assert len(tool_messages) == 1
    assert tool_messages[0]["content"].startswith("ошибка:")
    assert ASK_OWNER_PROFILE_DENIED in tool_messages[0]["content"]


@pytest.mark.parametrize(
    ("params", "answers"), [({}, False), ({S.PARAM_ARCHITECT_ANSWERS: 0}, True)]
)
async def test_agent_worker_forwards_ask_owner_and_answering_to_spec(
    tmp_path, monkeypatch, params, answers
):
    class _ReachedSandbox(RuntimeError):
        pass

    captured = []

    def spy_sandbox(req):
        captured.append(req)
        raise _ReachedSandbox()

    fake_repo = SimpleNamespace(base="main", open=AsyncMock(), workdir=tmp_path)
    fake_mirror = SimpleNamespace(read_file=AsyncMock(return_value=b""))
    settings = AgentSettings(
        hub_url="http://hub",
        token="tok",
        work_dir=tmp_path,
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
        profiles={"coder": DevlabProfileConfig(code_mode=True, allow_ask_owner=False)},
    )
    worker = AgentWorker(
        SimpleNamespace(),
        lambda *args: None,
        spy_sandbox,
        settings,
        StaticCatalog(local_entry("m-test")),
    )
    monkeypatch.setattr(agent_job_setup, "make_repo", lambda _run, _push_interval_s: fake_repo)
    worker._warn_closed_tracked = AsyncMock()
    monkeypatch.setattr(agent_job_setup, "baseline", AsyncMock(return_value="base-sha"))
    job = _make_job()
    job.params.update(params)
    run = JobRun(job, tmp_path, fake_mirror)

    with pytest.raises(_ReachedSandbox):
        await worker._execute(run)

    assert len(captured) == 1
    assert captured[0].spec.code_mode is True
    assert captured[0].spec.allow_ask_owner is False
    assert captured[0].spec.answers_question is answers
    assert captured[0].spec.order_test_enabled is answers
