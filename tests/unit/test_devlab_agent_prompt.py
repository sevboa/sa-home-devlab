from __future__ import annotations

import pytest


def test_prompt_module_exists():
    from sa_home_devlab.agent.prompt import build_system
    assert callable(build_system)


def test_prompt_build_system_joins_intro_and_rules():
    from sa_home_devlab.agent.prompt import build_system

    result = build_system([("правила.md", "правила проекта")])
    assert "<plain/intro>" in result
    assert "=== правила.md ===" in result
    assert "правила проекта" in result


def test_prompt_build_system_code_mode_uses_code_folder():
    from sa_home_devlab.agent.prompt import build_system

    result = build_system((), model="claude-x", commands=("ruff check",), code_mode=True)
    assert "<code/ru/r1-intro>" in result
    assert "<code/ru/setting>" in result


def test_prompt_build_system_without_connected_texts_raises():
    from sa_home_devlab.agent.prompt import build_system
    from sa_home_devlab.agent.prompt_texts import PromptTextsMissing, use_prompt_texts

    use_prompt_texts(None)
    with pytest.raises(PromptTextsMissing):
        build_system(())


def test_prompt_style_constants():
    from sa_home_devlab.agent.prompt import STYLE_CB_V1, STYLE_CB_V3

    assert STYLE_CB_V1 == "cb_v1"
    assert STYLE_CB_V3 == "cb_v3"


def test_prompt_default_style():
    from sa_home_devlab.agent.prompt import DEFAULT_STYLE

    assert DEFAULT_STYLE == "cb_v3"




def test_context_module_exists():
    from sa_home_devlab.agent.context import fold_old_results
    assert callable(fold_old_results)


def test_context_fold_old_results_empty_messages():
    from sa_home_devlab.agent.context import fold_old_results

    messages = []
    tokens = fold_old_results(messages, budget_tokens=1000, keep_recent=0)
    assert isinstance(tokens, int)
    assert messages == []


def test_context_fold_old_results_short_conversation_unchanged():
    from sa_home_devlab.agent.context import estimate_tokens, fold_old_results

    messages = [
        {"role": "user", "content": "привет"},
        {"role": "assistant", "content": "привет!"},
    ]
    tokens = fold_old_results(messages, budget_tokens=10000, keep_recent=0)
    assert tokens == estimate_tokens(messages)
    assert messages[0]["content"] == "привет"
    assert messages[1]["content"] == "привет!"


def test_context_fold_old_results_folds_old_tool_outputs():
    from sa_home_devlab.agent.context import FOLDED_OUTPUT_PREFIX, fold_old_results

    messages = [
        {"role": "system", "content": "система"},
        {"role": "user", "content": "задание"},
        {"role": "assistant", "content": "вызов", "tool_calls": [
            {"id": "1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "1", "content": "x" * 5000},
        {"role": "assistant", "content": "промежуток"},
        {"role": "user", "content": "дальше"},
        {"role": "assistant", "content": "ок"},
    ]
    fold_old_results(messages, budget_tokens=1500, keep_recent=0)
    assert messages[3]["content"].startswith(FOLDED_OUTPUT_PREFIX)


def test_context_fold_old_results_preserves_recent():
    from sa_home_devlab.agent.context import FOLDED_OUTPUT_PREFIX, fold_old_results

    call = {"id": "1", "type": "function", "function": {"name": "read", "arguments": "{}"}}
    messages = [
        {"role": "system", "content": "система"},
        {"role": "user", "content": "задание"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "1", "content": "x" * 5000},
        {"role": "assistant", "content": "между"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "1", "content": "y" * 5000},
        {"role": "assistant", "content": "ответ 2"},
    ]
    fold_old_results(messages, budget_tokens=2500, keep_recent=1)
    assert messages[3]["content"].startswith(FOLDED_OUTPUT_PREFIX)
    assert messages[6]["content"] == "y" * 5000
    assert messages[7]["content"] == "ответ 2"


def test_context_estimate_tokens():
    from sa_home_devlab.agent.context import estimate_tokens

    tokens = estimate_tokens({"key": "value"})
    assert isinstance(tokens, int)
    assert tokens > 0


def test_context_folded_output_prefix():
    from sa_home_devlab.agent.context import FOLDED_OUTPUT_PREFIX

    assert isinstance(FOLDED_OUTPUT_PREFIX, str)
    assert len(FOLDED_OUTPUT_PREFIX) > 0




def test_notes_module_exists():
    from sa_home_devlab.agent.notes import AgentNotes
    assert AgentNotes is not None


def test_notes_agent_notes_add_and_read(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    result = notes.add("первая заметка")
    assert result is None
    assert "первая заметка" in notes.text()


def test_notes_agent_notes_add_multiple(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    notes.add("заметка 1")
    notes.add("заметка 2")
    text = notes.text()
    assert "заметка 1" in text
    assert "заметка 2" in text


def test_notes_agent_notes_empty_note(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    result = notes.add("")
    assert result is not None


def test_notes_agent_notes_limit(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path, limit=50)
    result = notes.add("x" * 100)
    assert result is not None


def test_notes_agent_notes_replace(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    notes.add("старая заметка")
    notes.replace("новая заметка")
    text = notes.text()
    assert "новая заметка" in text
    assert "старая заметка" not in text


def test_notes_agent_notes_discard(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    notes.add("заметка")
    notes.discard()
    assert not notes_path.exists()


def test_notes_agent_notes_block(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    notes.add("важная информация")
    block = notes.block_text()
    assert "важная информация" in block


def test_notes_agent_notes_todo(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    result = notes.set_todo([("шаг 1", "done"), ("шаг 2", "pending")])
    assert result is None
    todo = notes.todo_text()
    assert "шаг 1" in todo
    assert "шаг 2" in todo


def test_notes_agent_notes_persistence(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes1 = AgentNotes(notes_path)
    notes1.add("сохранённая заметка")

    notes2 = AgentNotes(notes_path)
    text = notes2.text()
    assert "сохранённая заметка" in text


def test_notes_block_text_function():
    from sa_home_devlab.agent.notes import notes_block

    result = notes_block("тест")
    assert "тест" in result
    assert "===" in result


def test_notes_empty_note_message():
    from sa_home_devlab.agent.notes import NOTE_EMPTY

    assert isinstance(NOTE_EMPTY, str)
    assert len(NOTE_EMPTY) > 0


def test_notes_limit_message():
    from sa_home_devlab.agent.notes import NOTES_FULL

    assert isinstance(NOTES_FULL, str)
    assert "{size}" in NOTES_FULL
    assert "{limit}" in NOTES_FULL
