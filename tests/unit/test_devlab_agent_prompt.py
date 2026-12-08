from __future__ import annotations

import pytest


def test_prompt_module_exists():
    from sa_home_devlab.agent.prompt import build_system
    assert callable(build_system)


def test_prompt_build_system_reads_content_by_key(tmp_path):
    from sa_home_devlab.agent.prompt import build_system

    content_dir = tmp_path / "content"
    prompts_dir = content_dir / "devlab" / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "system.md").write_text("базовый промпт")
    (prompts_dir / "style_cb_v3.md").write_text("дополнение cb_v3")

    result = build_system("cb_v3", content_dir=content_dir)
    assert "базовый промпт" in result
    assert "дополнение cb_v3" in result


def test_prompt_build_system_style_cb_v1(tmp_path):
    from sa_home_devlab.agent.prompt import build_system

    content_dir = tmp_path / "content"
    prompts_dir = content_dir / "devlab" / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "system.md").write_text("базовый промпт")
    (prompts_dir / "style_cb_v1.md").write_text("дополнение cb_v1")

    result = build_system("cb_v1", content_dir=content_dir)
    assert "базовый промпт" in result
    assert "дополнение cb_v1" in result


def test_prompt_build_system_missing_style_file_still_returns_base(tmp_path):
    from sa_home_devlab.agent.prompt import build_system

    content_dir = tmp_path / "content"
    prompts_dir = content_dir / "devlab" / "prompts"
    prompts_dir.mkdir(parents=True)
    (prompts_dir / "system.md").write_text("базовый промпт")

    result = build_system("nonexistent", content_dir=content_dir)
    assert "базовый промпт" in result


def test_prompt_build_system_missing_system_file_raises(tmp_path):
    from sa_home_devlab.agent.prompt import build_system

    content_dir = tmp_path / "content"
    prompts_dir = content_dir / "devlab" / "prompts"
    prompts_dir.mkdir(parents=True)

    with pytest.raises(FileNotFoundError):
        build_system("cb_v3", content_dir=content_dir)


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

    result = fold_old_results([], budget_tokens=1000)
    assert isinstance(result, list)
    assert len(result) == 0


def test_context_fold_old_results_short_conversation_unchanged():
    from sa_home_devlab.agent.context import fold_old_results

    messages = [
        {"role": "user", "content": "привет"},
        {"role": "assistant", "content": "привет!"},
    ]
    result = fold_old_results(messages, budget_tokens=10000)
    assert len(result) == 2
    assert result[0]["content"] == "привет"
    assert result[1]["content"] == "привет!"


def test_context_fold_old_results_folds_old_tool_outputs():
    from sa_home_devlab.agent.context import fold_old_results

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
    result = fold_old_results(messages, budget_tokens=100)
    assert len(result) <= len(messages)


def test_context_fold_old_results_preserves_recent():
    from sa_home_devlab.agent.context import fold_old_results

    messages = [
        {"role": "system", "content": "система"},
        {"role": "user", "content": "задание"},
        {"role": "assistant", "content": "ответ 1"},
        {"role": "user", "content": "вопрос 2"},
        {"role": "assistant", "content": "ответ 2"},
    ]
    result = fold_old_results(messages, budget_tokens=10000)
    assert result[-1]["content"] == "ответ 2"
    assert result[-2]["content"] == "вопрос 2"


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


def test_notes_agent_notes_add_and_get(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    result = notes.add("первая заметка")
    assert result is None
    text = notes.get()
    assert "первая заметка" in text


def test_notes_agent_notes_add_multiple(tmp_path):
    from sa_home_devlab.agent.notes import AgentNotes

    notes_path = tmp_path / "notes.md"
    notes = AgentNotes(notes_path)
    notes.add("заметка 1")
    notes.add("заметка 2")
    text = notes.get()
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
    text = notes.get()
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
    block = notes.block()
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
    text = notes2.get()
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
