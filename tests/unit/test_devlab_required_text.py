from __future__ import annotations

import pytest

from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec

FULL_CARD = "task_id: one\nroute: 3\n## Open questions\nнет\n"
REQUIRED = ("task_id:", "route:", "## Open questions")


async def refusals(tmp_path, cards, required=REQUIRED):
    sandbox = LocalSandbox(tmp_path)
    (tmp_path / "plans" / "triage").mkdir(parents=True)
    for name, text in cards.items():
        (tmp_path / "plans" / "triage" / name).write_text(text)
    spec = AgentSpec(write_prefixes=("plans/triage/",), required_text=required)
    return await FinishGuard(sandbox, spec, task="карточки").verify()


async def test_complete_files_are_accepted(tmp_path):
    assert await refusals(tmp_path, {"one.md": FULL_CARD, "two.md": FULL_CARD}) == []


@pytest.mark.parametrize(
    ("text", "missing"),
    [
        ("", "task_id:, route:, ## Open questions"),
        ("t", "task_id:, route:, ## Open questions"),
        ("task_id: one\nroute: 3\n", "## Open questions"),
    ],
)
async def test_every_incomplete_file_is_named_with_its_missing_parts(tmp_path, text, missing):
    (refusal,) = await refusals(tmp_path, {"one.md": text, "two.md": FULL_CARD})
    assert refusal.startswith("plans/triage/one.md: ")
    assert missing in refusal


async def test_nothing_is_required_by_default(tmp_path):
    assert await refusals(tmp_path, {"one.md": "t"}, required=()) == []
