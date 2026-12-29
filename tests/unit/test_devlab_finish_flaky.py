from __future__ import annotations

import pytest

from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop_finish import FINISH_ACCEPTED, FINISH_REJECTED, Finisher
from sa_home_devlab.agent.loop_state import Segment
from sa_home_devlab.agent.sandbox import ExecResult, LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox

PYTEST_ARGV = ("pytest", "-q")
SPEC = AgentSpec(test_argv=PYTEST_ARGV)
FLAKY_ID = "tests/unit/test_flaky_target.py::test_flaky"
MINE_ID = "tests/unit/test_flaky_target.py::test_mine"
STRANGER_ID = "tests/unit/test_stranger_target.py::test_stranger"
GREEN_PASS = "1 passed in 1s"
FLAKY_LINE = f"Прошли со второго раза: {FLAKY_ID}"


def failed_out(ids, passed=0):
    lines = [f"FAILED {test_id} - assert 0" for test_id in ids]
    tail = f"{len(ids)} failed" + (f", {passed} passed" if passed else "") + " in 1s"
    return "\n".join(lines + [tail])


class FlakySandbox(LocalSandbox):
    def __init__(self, root, full_results, base_result, alone_results):
        super().__init__(root)
        self._full_results = list(full_results)
        self._base = base_result
        self._alone = alone_results
        self.alone_calls_ids = []
        self.base_calls_ids = []

    async def exec(self, argv, timeout_s):
        ids = [arg for arg in argv if "::" in arg]
        if len(ids) == 1:
            self.alone_calls_ids.append(ids[0])
            return self._alone.get(ids[0], ExecResult(0, GREEN_PASS))
        if self._full_results:
            return self._full_results.pop(0)
        return ExecResult(0, GREEN_PASS)

    async def exec_on_base(self, argv, timeout_s):
        self.base_calls_ids.append([arg for arg in argv if "::" in arg])
        return self._base


def make_finisher(tmp_path, full_results, base_result, alone_results, spec=SPEC):
    sandbox = FlakySandbox(tmp_path, full_results, base_result, alone_results)
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("VALUE = 1\n")
    guard = FinishGuard(sandbox, spec)
    return Finisher(guard, ToolBox(sandbox, spec), None), sandbox


def finish(finisher):
    return finisher.finish({"summary": "готово"}, Segment(messages=[], started=0.0))


async def test_finish_reports_flaky_tests_passed_on_rerun(tmp_path):
    finisher, _ = make_finisher(
        tmp_path, [ExecResult(1, failed_out((FLAKY_ID,), passed=1))], ExecResult(0, GREEN_PASS),
        {FLAKY_ID: ExecResult(0, GREEN_PASS)},
    )
    reply, final = await finish(finisher)
    assert reply.startswith(FINISH_ACCEPTED)
    assert FLAKY_LINE in reply
    assert "красные на базе" not in reply
    assert final.startswith("готово")
    assert FLAKY_LINE in final
    assert "красные на базе" not in final


async def test_finish_reports_flaky_and_base_red_together(tmp_path):
    finisher, _ = make_finisher(
        tmp_path,
        [ExecResult(1, failed_out((STRANGER_ID, FLAKY_ID), passed=1))],
        ExecResult(1, failed_out((STRANGER_ID,), passed=1)),
        {FLAKY_ID: ExecResult(0, GREEN_PASS)},
    )
    reply, final = await finish(finisher)
    assert FLAKY_LINE in reply
    assert f"красные на базе, не блокируют: {STRANGER_ID}" in reply
    assert FLAKY_LINE in final
    assert f"Красные на базе (не блокировали финиш): {STRANGER_ID}" in final


@pytest.mark.parametrize(
    "full_ids,base_result,alone_results,has_flaky",
    [
        ((STRANGER_ID,), ExecResult(1, failed_out((STRANGER_ID,))), {}, False),
        ((), ExecResult(0, GREEN_PASS), {}, False),
    ],
)
async def test_finish_without_flaky_has_no_rerun_line(
    tmp_path, full_ids, base_result, alone_results, has_flaky
):
    full = ExecResult(1, failed_out(full_ids)) if full_ids else ExecResult(0, GREEN_PASS)
    finisher, _ = make_finisher(tmp_path, [full], base_result, alone_results)
    reply, final = await finish(finisher)
    assert "Прошли со второго раза" not in reply
    assert "Прошли со второго раза" not in final


async def test_finish_flaky_line_does_not_carry_over_to_next_finish(tmp_path):
    finisher, _ = make_finisher(
        tmp_path,
        [
            ExecResult(1, failed_out((MINE_ID, FLAKY_ID), passed=1)),
            ExecResult(0, GREEN_PASS),
        ],
        ExecResult(0, GREEN_PASS),
        {
            MINE_ID: ExecResult(1, failed_out((MINE_ID,))),
            FLAKY_ID: ExecResult(0, GREEN_PASS),
        },
    )
    first_reply, _ = await finish(finisher)
    assert first_reply.startswith(FINISH_REJECTED)
    assert f"Сломано твоей правкой: {MINE_ID}" in first_reply
    assert f"Нестабильные: {FLAKY_ID}" in first_reply

    second_reply, second_final = await finish(finisher)
    assert second_reply == FINISH_ACCEPTED
    assert "Прошли со второго раза" not in second_reply
    assert "Прошли со второго раза" not in second_final


async def test_finish_skips_rerun_for_test_file_changed_by_agent(tmp_path):
    sandbox = FlakySandbox(
        tmp_path,
        [ExecResult(1, failed_out((MINE_ID,), passed=1))],
        ExecResult(0, GREEN_PASS),
        {MINE_ID: ExecResult(1, failed_out((MINE_ID,)))},
    )
    sandbox_target = tmp_path / "tests/unit/test_flaky_target.py"
    sandbox_target.parent.mkdir(parents=True)
    sandbox_target.write_text("def test_mine():\n    assert 0\n")
    (tmp_path / "src").mkdir()
    (tmp_path / "src/app.py").write_text("VALUE = 1\n")
    guard = FinishGuard(sandbox, SPEC)
    finisher = Finisher(guard, ToolBox(sandbox, SPEC), None)
    reply, final = await finish(finisher)
    assert reply.startswith(FINISH_REJECTED)
    assert "тесты не зелёные" in reply
    assert final is None
    assert sandbox.alone_calls_ids == []
