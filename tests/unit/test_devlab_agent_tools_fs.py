from __future__ import annotations

import pytest

from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox, read_max_lines
from sa_home_devlab.agent.tools_base import (
    TOOL_EDIT_FILE,
    TOOL_GREP,
    TOOL_READ_FILE,
    TOOL_WRITE_FILE,
    ToolError,
)
from tests.unit.test_devlab_agent import toolbox


async def test_locked_path_rejects_write_but_allows_read(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_a.py").write_text("ok\n")
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec(locked_paths=("tests/test_a.py",)))
    with pytest.raises(ToolError, match="тест-файл тестера, запись закрыта") as raised:
        await box.call(TOOL_WRITE_FILE, {"path": "tests/test_a.py", "content": "x"})
    assert "в unlock" in str(raised.value)
    assert "ask_owner" not in str(raised.value)
    outcome = await box.call(TOOL_READ_FILE, {"path": "tests/test_a.py"})
    assert "ok" in outcome.text
    await box.call(TOOL_WRITE_FILE, {"path": "tests/test_b.py", "content": "x"})


@pytest.mark.parametrize(
    ("tool", "args"),
    [
        (TOOL_WRITE_FILE, {"content": "x"}),
        (TOOL_EDIT_FILE, {"old": "old", "new": "new"}),
    ],
)
@pytest.mark.parametrize(
    ("write_prefixes", "path", "should_pass"),
    [
        (("tests/",), "tests/x.py", True),
        (("tests/",), "src/x.py", False),
        (("docs/",), "docs/readme.md", True),
        ((), "src/x.py", True),
    ],
)
async def test_write_prefixes(tmp_path, tool, args, write_prefixes, path, should_pass):
    (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / path).write_text("old")
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec(write_prefixes=write_prefixes))
    if should_pass:
        await box.call(tool, {"path": path, **args})
    else:
        with pytest.raises(ToolError, match="вне путей роли"):
            await box.call(tool, {"path": path, **args})


async def test_read_and_grep(tmp_path):
    (tmp_path / "m.py").write_text("\n".join(f"line{i}" for i in range(1, 501)))
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec())
    out = (await box.call(TOOL_READ_FILE, {"path": "m.py", "start_line": 10})).text
    assert out.splitlines()[0] == "m.py, строки 10-209 из 500"
    assert "10\tline10" in out
    found = (await box.call(TOOL_GREP, {"pattern": r"line49\d"})).text
    assert found.splitlines()[0] == "m.py:490:line490"


@pytest.mark.parametrize(
    ("window", "expected"),
    [(0, 200), (30000, 500), (10**6, 2000)],
)
def test_read_max_lines(window, expected):
    assert read_max_lines(window) == expected


async def test_read_file_by_window(tmp_path):
    (tmp_path / "m.py").write_text("\n".join(f"line{i}" for i in range(1, 451)))
    box = ToolBox(LocalSandbox(tmp_path), AgentSpec(), read_lines=500)
    out = (await box.call(TOOL_READ_FILE, {"path": "m.py"})).text
    assert out.splitlines()[0] == "m.py, строки 1-450 из 450"


async def test_write_file_appends_final_newline(tmp_path):
    box = toolbox(tmp_path)
    outcome = await box.call(TOOL_WRITE_FILE, {"path": "a.txt", "content": "x"})
    assert (tmp_path / "a.txt").read_bytes() == b"x\n"
    assert "перевод строки" in outcome.text
    outcome = await box.call(TOOL_WRITE_FILE, {"path": "b.txt", "content": "x\n"})
    assert (tmp_path / "b.txt").read_bytes() == b"x\n"
    assert "перевод строки" not in outcome.text


async def test_write_file_leaves_empty_and_binary_alone(tmp_path):
    box = toolbox(tmp_path)
    await box.call(TOOL_WRITE_FILE, {"path": "e.txt", "content": ""})
    await box.call(TOOL_WRITE_FILE, {"path": "n.bin", "content": "a\0b"})
    assert (tmp_path / "e.txt").read_bytes() == b""
    assert (tmp_path / "n.bin").read_bytes() == b"a\0b"


async def test_edit_file_appends_final_newline(tmp_path):
    (tmp_path / "a.txt").write_bytes(b"one")
    outcome = await toolbox(tmp_path).call(
        TOOL_EDIT_FILE, {"path": "a.txt", "old": "one", "new": "two"}
    )
    assert (tmp_path / "a.txt").read_bytes() == b"two\n"
    assert "перевод строки" in outcome.text


async def test_write_file_keeps_crlf_style(tmp_path):
    box = toolbox(tmp_path)
    await box.call(TOOL_WRITE_FILE, {"path": "w.txt", "content": "a\r\nb"})
    await box.call(TOOL_WRITE_FILE, {"path": "m.txt", "content": "a\r\nb\nc"})
    assert (tmp_path / "w.txt").read_bytes() == b"a\r\nb\r\n"
    assert (tmp_path / "m.txt").read_bytes() == b"a\r\nb\nc\n"
