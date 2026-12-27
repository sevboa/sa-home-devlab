from __future__ import annotations

import json
import sys

import pytest

from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.context import FOLDED_OUTPUT
from sa_home_devlab.agent.dialog import Dialog
from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.loop import AgentLoop
from sa_home_devlab.agent.loop_cranes import (
    CODE_REPEAT_TURN,
    DENIAL_REPEAT_TURN,
    REPEAT_SKIPPED,
    REPEAT_TURN,
    output_shown,
)
from sa_home_devlab.agent.loop_state import AgentStatus, Crane, Segment
from sa_home_devlab.agent.model import ModelError, ModelReply, ToolCall
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import worker_argv
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.agent.tools_base import (
    TOOL_EXECUTE,
    TOOL_FINISH,
    TOOL_READ_FILE,
    TOOL_RUN_COMMAND,
)
from tests.unit.support.agent_fakes import ScriptedChatModel, tool_reply
from tests.unit.test_devlab_agent import DEFAULT_FILES, GREEN_TEST, edit, make_loop


def lint_call(call_id, command="echo x.py"):
    return tool_reply(TOOL_RUN_COMMAND, call_id, command=command)


def repeat_spec():
    return AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), allowed_commands=("echo",))


def user_texts(messages):
    return [m["content"] for m in messages if m["role"] == "user"]


def assert_pairs_intact(messages):
    asked = [
        c["id"] for m in messages if m["role"] == "assistant" for c in m.get("tool_calls") or ()
    ]
    answered = [m["tool_call_id"] for m in messages if m["role"] == "tool"]
    assert answered == asked


async def test_repeat_is_collapsed_into_turn_message(tmp_path):
    model = ScriptedChatModel(
        lint_call("a"), lint_call("b"), edit(), tool_reply(TOOL_FINISH, summary="ok")
    )
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec())
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.FINISHED
    messages = model.seen[-1]
    assert REPEAT_TURN.format(number=1) in user_texts(messages)
    assert_pairs_intact(messages)
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"][0] == "a"


async def test_repeat_crane_after_turn_is_ignored(tmp_path):
    entries = []
    model = ScriptedChatModel(*(lint_call(c) for c in "abcde"), lint_call("f"))
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec(), trace=entries.append)
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.ASKED
    assert result.crane is Crane.REPEAT
    assert result.steps == 5
    assert result.reason == "модель повторяет run_command echo x.py"
    assert result.dialog.call_id is None
    messages = result.dialog.messages
    tool_results = [m["content"] for m in messages if m["role"] == "tool"]
    assert tool_results[-1] == REPEAT_SKIPPED
    assert len(tool_results) == 2
    assert user_texts(messages).count(REPEAT_TURN.format(number=1)) == 1
    assert_pairs_intact(messages)
    assert entries[-1]["event"] == "end"
    assert entries[-1]["crane"] == "repeat"
    assert len([e for e in entries if "step" in e]) == 5


async def test_repeated_read_is_collapsed_then_crane(tmp_path):
    model = ScriptedChatModel(*(tool_reply(TOOL_READ_FILE, c, path="src/app.py") for c in "abcde"))
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec())
    result = await loop.run("правила", "задача")
    assert result.crane is Crane.REPEAT
    assert result.steps == 5
    assert CODE_REPEAT_TURN.format(number=1) not in user_texts(result.dialog.messages)
    assert REPEAT_TURN.format(number=1) in user_texts(result.dialog.messages)


def execute_spec():
    return AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True)


@pytest.mark.parametrize(
    ("codes", "steps"),
    [
        (["print(tr[5:9])"] * 5, 5),
        ([f"print(json.dumps(tr[{i}:{i + 4}]))" for i in range(5, 11)], 6),
    ],
)
async def test_repeat_chains_hit_crane_at_their_threshold(tmp_path, codes, steps):
    model = ScriptedChatModel(
        *(tool_reply(TOOL_EXECUTE, str(i), code=code) for i, code in enumerate(codes))
    )
    loop, _ = make_loop(tmp_path, model, spec=execute_spec())
    result = await loop.run("правила", "задача")
    assert result.crane is Crane.REPEAT
    assert result.steps == steps
    assert CODE_REPEAT_TURN.format(number=1) in user_texts(result.dialog.messages)


async def test_repeated_denial_is_caught_like_a_repeat(tmp_path, monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )
    names = ("alpha", "beta", "gamma", "delta", "omega", "kappa")
    codes = [f"{name} = 1\nread('src/нет.py')" for name in names]
    model = ScriptedChatModel(
        *(tool_reply(TOOL_EXECUTE, str(i), code=code) for i, code in enumerate(codes))
    )
    loop, _ = make_loop(tmp_path, model, spec=execute_spec())
    result = await loop.run("правила", "задача")
    assert result.crane is Crane.REPEAT
    assert result.steps == 5
    tool_results = [m["content"] for m in result.dialog.messages if m["role"] == "tool"]
    assert tool_results[0].startswith("файл src/нет.py не найден")
    assert "Traceback" not in tool_results[0]
    repeat = DENIAL_REPEAT_TURN.format(number=1, denial="файл src/нет.py не найден")
    assert tool_results[1:4] == [repeat] * 3
    assert tool_results[4] == REPEAT_SKIPPED


@pytest.mark.parametrize(
    ("content", "shown"),
    [("вывод", True), (FOLDED_OUTPUT.format(size=5), False), (None, False)],
)
def test_repeat_runs_again_when_first_output_is_folded_or_gone(content, shown):
    entry = ("execute {}", "дерево")
    messages = [{"role": "tool", "tool_call_id": "a", "content": content}] if content else []
    seg = Segment(messages, 0.0, first_calls={entry: "a"})
    assert output_shown(seg, entry) is shown
    assert output_shown(seg, ("другой", "дерево")) is True


@pytest.mark.parametrize(
    "codes",
    [
        [
            f"print(open('{name}').read())"
            for name in ("src/a.py", "src/b.py", "docs/c.md", "tests/d.py", "x.toml")
        ],
        [f"v{i} = {i}\nprint(v{i})" if i % 2 else f"print('{'z' * i}')" for i in range(1, 6)],
        [f"print(read('src/a.py', {i * 150 + 1}, {i * 150 + 150}))" for i in range(5)],
    ],
)
async def test_different_code_is_not_a_repeat(tmp_path, codes):
    model = ScriptedChatModel(
        *(tool_reply(TOOL_EXECUTE, str(i), code=code) for i, code in enumerate(codes)),
        ModelError("конец"),
    )
    files = {**DEFAULT_FILES, "src/a.py": "x = 1\n" * 800}
    loop, _ = make_loop(tmp_path, model, spec=execute_spec(), files=files)
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.MODEL_FAILED
    assert result.crane is None


async def test_repeat_after_file_change_is_not_a_crane(tmp_path):
    model = ScriptedChatModel(
        lint_call("a"),
        lint_call("b"),
        edit(),
        lint_call("c"),
        tool_reply(TOOL_FINISH, summary="ok"),
    )
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec())
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.FINISHED


async def test_different_arguments_are_not_a_repeat(tmp_path):
    model = ScriptedChatModel(
        lint_call("a", "echo 1"),
        lint_call("b", "echo 2"),
        lint_call("c", "echo 3"),
        edit(),
        tool_reply(TOOL_FINISH, summary="ok"),
    )
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec())
    result = await loop.run("правила", "задача")
    assert result.status is AgentStatus.FINISHED


async def test_repeat_counter_resets_after_owner_answer(tmp_path):
    model = ScriptedChatModel(*(lint_call(str(i)) for i in range(10)))
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec())
    first = await loop.run("правила", "задача")
    assert first.crane is Crane.REPEAT
    answered = Dialog(messages=first.dialog.messages, question="q", answer="продолжай")
    second = await loop.run("правила", "задача", resume=answered)
    assert second.crane is Crane.REPEAT
    assert second.steps == 5


async def test_last_repeat_skips_siblings_without_dangling_call_ids(tmp_path):
    batch = ModelReply(
        "",
        (
            ToolCall("s1", TOOL_READ_FILE, json.dumps({"path": "src/app.py"})),
            ToolCall("s2", TOOL_RUN_COMMAND, json.dumps({"command": "echo x.py"})),
            ToolCall("s3", TOOL_READ_FILE, json.dumps({"path": "src/app.py"})),
        ),
    )
    model = ScriptedChatModel(*(lint_call(c) for c in "abcd"), batch)
    loop, _ = make_loop(tmp_path, model, spec=repeat_spec())
    result = await loop.run("правила", "задача")
    assert result.crane is Crane.REPEAT
    messages = result.dialog.messages
    assert_pairs_intact(messages)
    results = {m["tool_call_id"]: m["content"] for m in messages if m["role"] == "tool"}
    assert results["s2"] == REPEAT_SKIPPED
    assert results["s3"] == REPEAT_SKIPPED


class CountingSandbox(LocalSandbox):
    digests_calls = 0

    async def changed_digests(self):
        self.digests_calls += 1
        return await super().changed_digests()


async def test_tree_is_snapshotted_once_across_read_only_calls(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("VALUE = 1\n")
    sandbox = CountingSandbox(tmp_path)
    spec = repeat_spec()
    reads = [
        tool_reply(TOOL_READ_FILE, f"r{i}", path="src/app.py", start_line=i + 1) for i in range(4)
    ]
    model = ScriptedChatModel(*reads, edit(), lint_call("l"), ModelError("конец"))
    loop = AgentLoop(model, ToolBox(sandbox, spec), FinishGuard(sandbox, spec))
    await loop.run("правила", "задача")
    assert sandbox.digests_calls == 2
