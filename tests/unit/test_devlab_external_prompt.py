from __future__ import annotations

import pytest

from sa_home_devlab.agent.external_contract import DELETE_MARKER, QUESTION_MARKER
from sa_home_devlab.agent.external_prompt import build_external_prompt


@pytest.mark.parametrize("allow_ask_owner", [True, False])
def test_build_external_prompt_sections_and_markers(allow_ask_owner: bool) -> None:
    prompt = build_external_prompt(
        rules=[("RULES.md", "Правило 1")],
        role="Роль исполнителя",
        task="Сделай фичу",
        allow_ask_owner=allow_ask_owner,
        resources="Ресурсы: ref/lib",
    )
    assert DELETE_MARKER in prompt
    assert (QUESTION_MARKER in prompt) is allow_ask_owner
    assert "=== RULES.md ===\nПравило 1" in prompt
    assert "Роль исполнителя" in prompt
    assert "Ресурсы: ref/lib" in prompt
    assert prompt.endswith("Сделай фичу")
    assert "web search" in prompt.lower()
    assert "subagent" in prompt.lower()
    assert "Russian" in prompt
    assert "do not exist here" in prompt
