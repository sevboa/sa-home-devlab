import sys

import pytest

from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.prompt import build_system, reminder_for
from sa_home_devlab.agent.remote import REMOTE_R2, REMOTE_R3, SCRIPT_OUTPUT_MAX_CHARS_R2
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import SCRIPT_OUTPUT_CHARS, worker_argv
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE
from sa_home_devlab.agent.tools_schemas import (
    EXECUTE_DEFINITION,
    EXECUTE_DEFINITION_R2,
    EXECUTE_DEFINITION_R2_EN,
)
from sa_home_devlab.agent.tools_script import SCRIPT_OUTPUT_MAX_CHARS, script_output_chars
from sa_home_devlab.config import DevlabProfileConfig

MODEL = "remote-model"


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


@pytest.fixture
def project(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_ok.py").write_text("def test_a():\n    assert 1\n")
    (tmp_path / "tests" / "test_bad.py").write_text(
        "def test_b():\n    assert 1 == 2\n\n\ndef test_c():\n    assert True\n"
    )
    return tmp_path


def box_for(root, remote_style=REMOTE_R2, **fields):
    spec = AgentSpec(
        code_mode=True,
        remote_style=remote_style,
        test_argv=(sys.executable, "-m", "pytest", "-q"),
        allow_no_changes=True,
        **fields,
    )
    return ToolBox(LocalSandbox(root), spec, window_tokens=262_144)


async def run(box, code):
    return (await box.call(TOOL_EXECUTE, {"code": code})).text


def test_profile_remote_style_default_is_r1():
    assert DevlabProfileConfig().remote_style == "r3"
    assert DevlabProfileConfig(remote_style="r1").remote_style == "r1"
    assert AgentSpec().remote_style == "r3"
    assert AgentSpec().chat_style == "r3"
    assert AgentSpec(remote_style="r1", prompt_style="cb_v3").chat_style == "cb_v3"
    assert DevlabProfileConfig(remote_style="r2").remote_style == "r2"
    assert AgentSpec(remote_style="r2", prompt_style="cb_v3").chat_style == "r2"
    assert AgentSpec(remote_style="r1", prompt_style="cb_v4").chat_style == "cb_v4"


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_prompt_by_remote_style(lang):
    for style in ("cb_v1", "cb_v3"):
        system = build_system([], code_mode=True, lang=lang, style=style)
        assert system.startswith(f"<code/{lang}/r1-intro>")
    remote = build_system([], code_mode=True, lang=lang, style=REMOTE_R2)
    assert remote.startswith(f"<code/{lang}/r2-intro>")


def test_reminder_by_remote_style():
    assert reminder_for(True, "ru") == "<code/ru/r1-reminder>"
    assert reminder_for(True, "ru", REMOTE_R2) == "<code/ru/r2-reminder>"


def test_definitions_and_limit(project):
    assert box_for(project).definitions[1] is EXECUTE_DEFINITION_R2
    assert box_for(project, prompt_lang="en").definitions[1] is EXECUTE_DEFINITION_R2_EN
    description = EXECUTE_DEFINITION_R2["function"]["description"]
    assert "def check(" in description
    assert f"до {SCRIPT_OUTPUT_MAX_CHARS_R2} симв." in description
    assert f"до {SCRIPT_OUTPUT_CHARS} симв." in EXECUTE_DEFINITION["function"]["description"]
    assert box_for(project, remote_style="r1").definitions[1] is EXECUTE_DEFINITION
    assert script_output_chars(262_144, 6000, SCRIPT_OUTPUT_MAX_CHARS_R2) == (
        SCRIPT_OUTPUT_MAX_CHARS_R2
    )
    assert script_output_chars(262_144, 6000) == SCRIPT_OUTPUT_MAX_CHARS
    assert SCRIPT_OUTPUT_MAX_CHARS_R2 > SCRIPT_OUTPUT_MAX_CHARS


async def test_output_limit_r2_exceeds_r1(project):
    code = "print('x' * 60000)"
    assert len(await run(box_for(project), code)) > 50_000
    assert len(await run(box_for(project, remote_style="r1"), code)) < 41_000


async def test_green_run_is_one_line_and_red_has_no_progress(project):
    box = box_for(project)
    green = await run(box, "print(run_tests(['tests/test_ok.py']))")
    assert green.splitlines()[0] == "[код 0]" and len(green.splitlines()) == 2
    assert "passed" in green
    red = await run(box, "print(run_tests(['tests/test_bad.py']))")
    assert "FAILED tests/test_bad.py::test_b" in red
    assert "assert 1 == 2" in red
    assert not any(line.strip() and set(line.strip()) <= set(".F") for line in red.splitlines())


async def test_r1_run_tests_keeps_raw_output(project):
    out = await run(box_for(project, remote_style="r1"), "print(run_tests(['tests/test_ok.py']))")
    assert "check" not in out
    gone = await run(box_for(project, remote_style="r1"), "check()")
    assert "NameError" in gone


async def test_check_summarizes_tests_and_guards(project):
    box = box_for(project, checks=((sys.executable, "-c", "print('guard ok')"),))
    out = await run(box, "print(check(['tests/test_ok.py']))")
    assert "OK тесты tests/test_ok.py" in out and "guard ok" in out
    assert "[код 0]" in out
    failing = box_for(
        project, checks=((sys.executable, "-c", "print('boom'); raise SystemExit(1)"),)
    )
    out = await run(failing, "r = check(['tests/test_bad.py']); print(r.ok); print(r)")
    assert out.startswith("False") and "FAIL тесты tests/test_bad.py" in out
    assert "FAIL" in out and "boom" in out


async def test_check_without_paths_asks_host_for_changed_tests(project):
    box = box_for(project)
    out = await run(box, "print(check())")
    assert "нечего проверять" in out


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_r3_prompt_is_independent_of_language(lang):
    system = build_system([], code_mode=True, lang=lang, style=REMOTE_R3)
    assert system.startswith("<code/en/r3-intro>")
    assert reminder_for(True, lang, REMOTE_R3) == "<code/en/r3-reminder>"


def test_r3_keeps_setting_rules_and_role_text():
    system = build_system(
        [("rules.md", "Правило")], ["pytest"], code_mode=True, style=REMOTE_R3
    )
    assert system.startswith("<code/en/r3-intro>")
    assert "pytest" in system and "=== rules.md ===" in system


def test_r3_uses_r1_definitions_and_limits(project):
    box = box_for(project, remote_style="r3")
    assert box.definitions[1] is EXECUTE_DEFINITION


def test_default_remote_style_keeps_glm_prompt_style_features(project):
    assert box_for(project, remote_style="r3", prompt_style="cb_v4")._markup is not None
    assert box_for(project, remote_style="r2", prompt_style="cb_v4")._markup is None
