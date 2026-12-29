from __future__ import annotations

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.agent.model import ModelError
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import api_stubs
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE, TOOL_WRITE_FILE, ToolError
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply
from tests.unit.test_devlab_agent import GREEN_TEST, make_loop

ORDER_TEST_PATH = "tests/unit/test_answer_order_test.py"
ORDER_TEST_REASON = "нужен тест на перезапуск тестера"
ORDERED_CODE = f"order_test(path={ORDER_TEST_PATH!r}, reason={ORDER_TEST_REASON!r})\n"


def plain_box(tmp_path, **spec):
    return ToolBox(LocalSandbox(tmp_path), AgentSpec(**spec))


ANSWER_SPEC = AgentSpec(
    test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True, answers_question=True
)


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("VALUE = 1\n")
    return tmp_path


def test_order_test_name_is_the_one_the_answer_tool_uses():
    from sa_home_devlab.agent.tools_base import TOOL_ORDER_TEST

    assert TOOL_ORDER_TEST == "order_test"


def test_plain_definitions_offer_order_test_with_path_and_reason(project):
    from sa_home_devlab.agent.tools_base import TOOL_ORDER_TEST

    box = plain_box(project, answers_question=True)
    parameters = next(
        definition["function"]["parameters"]
        for definition in box.definitions
        if definition["function"]["name"] == TOOL_ORDER_TEST
    )
    assert sorted(parameters["properties"]) == ["path", "reason"]
    assert sorted(parameters["required"]) == ["path", "reason"]


def test_script_api_lists_order_test():
    assert "def order_test(path: str, reason: str)" in api_stubs("order_test")


def test_script_execute_description_offers_order_test(project):
    from sa_home_devlab.agent.tools_base import TOOL_ORDER_TEST

    box = plain_box(project, code_mode=True, answers_question=True)
    description = next(
        definition["function"]["description"]
        for definition in box.definitions
        if definition["function"]["name"] == TOOL_EXECUTE
    )
    assert TOOL_ORDER_TEST in description


async def test_plain_call_gives_control_with_path_and_reason(project):
    from sa_home_devlab.agent.tools_base import TOOL_ORDER_TEST

    outcome = await plain_box(project, answers_question=True).call(
        TOOL_ORDER_TEST, {"path": ORDER_TEST_PATH, "reason": ORDER_TEST_REASON}
    )
    assert outcome.control is not None
    assert outcome.control.tool == TOOL_ORDER_TEST
    assert outcome.control.args["path"] == ORDER_TEST_PATH
    assert outcome.control.args["reason"] == ORDER_TEST_REASON


async def test_script_call_gives_control_with_path_and_reason(project):
    box = plain_box(project, code_mode=True, answers_question=True)
    outcome = await box.call(TOOL_EXECUTE, {"code": ORDERED_CODE})
    assert outcome.control is not None
    assert outcome.control.tool == "order_test"
    assert outcome.control.args["path"] == ORDER_TEST_PATH
    assert outcome.control.args["reason"] == ORDER_TEST_REASON


async def test_answer_job_summary_starts_with_bad_test_head(project):
    model = ScriptedChatModel(tool_reply(TOOL_EXECUTE, "s1", code=ORDERED_CODE), ModelError("конец"))
    loop, _ = make_loop(project, model, spec=ANSWER_SPEC)
    result = await loop.run("s", "задача ответчика")
    assert result.summary is not None
    assert result.summary.startswith(protocol.ANSWER_BAD_TEST)


async def test_answer_job_summary_names_the_ordered_test_path(project):
    model = ScriptedChatModel(tool_reply(TOOL_EXECUTE, "s1", code=ORDERED_CODE), ModelError("конец"))
    loop, _ = make_loop(project, model, spec=ANSWER_SPEC)
    result = await loop.run("s", "задача ответчика")
    assert result.summary is not None
    assert ORDER_TEST_PATH in result.summary


async def test_harness_closes_the_job_when_control_comes_from_script(project):
    code = 'edit("src/app.py", "VALUE = 1", "VALUE = 2")\nfinish("итог")'
    model = ScriptedChatModel(tool_reply(TOOL_EXECUTE, "s1", code=code), ModelError("конец"))
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True)
    loop, _ = make_loop(project, model, spec=spec)
    result = await loop.run("s", "задача ответчика")
    assert result.summary == "итог"


@pytest.mark.parametrize("code_mode", [False, True])
async def test_answer_still_cannot_write_locked_test_file(project, code_mode):
    box = plain_box(project, code_mode=code_mode, locked_paths=(ORDER_TEST_PATH,))
    if code_mode:
        code = (
            f"try:\n    write({ORDER_TEST_PATH!r}, 'новый тест')\n"
            "except EditError as error:\n    print(error)"
        )
        outcome = await box.call(TOOL_EXECUTE, {"code": code})
        assert "запись закрыта" in outcome.text
    else:
        with pytest.raises(ToolError, match="запись закрыта"):
            await box.call(TOOL_WRITE_FILE, {"path": ORDER_TEST_PATH, "content": "новый тест\n"})
    assert not (project / ORDER_TEST_PATH).exists()
