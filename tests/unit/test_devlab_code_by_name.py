import sys

import pytest

from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import (
    parse_reply,
    request_payload,
    worker_argv,
)

CONFIG = {
    "closed": [],
    "write_prefixes": [],
    "allowed": [[sys.executable, "-c"]],
    "test_argv": [sys.executable, "-m", "pytest", "-q"],
    "command_timeout": 30,
    "test_timeout": 60,
    "budget": 100,
    "output_chars": 6000,
}

A_SOURCE = (
    "def alpha():\n"
    "    return 1\n"
    "\n"
    "\n"
    "def helper():\n"
    "    alpha()\n"
    "\n"
    "\n"
    "class Widget:\n"
    "    def method(self):\n"
    "        return alpha()\n"
)

B_SOURCE = 'from a import alpha\n\n\ndef use(it):\n    alpha()\n    getattr(it, "hook")()\n'

DECORATED_SOURCE = "import functools\n\n\n@functools.cache\ndef slow(value):\n    return value * 2\n"

CYRILLIC_SOURCE = "# WHY: кириллица\n\ndef target():\n    return 1\n"


class Session:
    def __init__(self, root, **config):
        self.sandbox = LocalSandbox(root)
        self.argv = worker_argv({**CONFIG, **config}, python=sys.executable)

    async def run(self, code, timeout_s=120, on_call=None):
        reply = await self.sandbox.session_request(
            self.argv, request_payload(code), timeout_s, on_call
        )
        return reply if reply.data is None else parse_reply(reply.data)

    async def close(self):
        await self.sandbox.session_close()


async def run_script(root, code, on_call=None, **config):
    session = Session(root, **config)
    try:
        return await session.run(code, on_call=on_call)
    finally:
        await session.close()


def recording(reply):
    async def on_call(request):
        return reply(request) if callable(reply) else reply

    return on_call


def comment_checker(request):
    if request["call"] != "check_comments":
        return {"ok": True, "value": []}
    return {"ok": True, "value": ["комментарии запрещены: src/a.py:1 # added"]}


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text(A_SOURCE)
    (tmp_path / "src" / "b.py").write_text(B_SOURCE)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("alpha\n")
    return tmp_path


@pytest.fixture
def with_decorated(project):
    (project / "src" / "d.py").write_text(DECORATED_SOURCE)
    return project


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("alpha", "src/a.py:1-2\ndef alpha():\n    return 1"),
        ("helper", "src/a.py:5-6\ndef helper():\n    alpha()"),
        ("Widget", "src/a.py:9-11\nclass Widget:\n    def method(self):\n        return alpha()"),
        ("method", "src/a.py:10-11\n    def method(self):\n        return alpha()"),
    ],
)
async def test_source_gives_the_line_range_and_the_exact_text_of_the_definition(project, name, expected):
    run = await run_script(project, f"print(source({name!r}))")
    assert not run.failed
    assert run.output == expected


async def test_source_of_a_decorated_function_includes_the_decorator(with_decorated):
    run = await run_script(with_decorated, "print(source('slow'))")
    assert run.output == "src/d.py:4-6\n@functools.cache\ndef slow(value):\n    return value * 2"


async def test_source_by_a_tail_of_the_qualified_name_finds_the_same_definition(project):
    run = await run_script(project, "print(source('a.Widget.method'))")
    assert run.output == "src/a.py:10-11\n    def method(self):\n        return alpha()"


async def test_source_of_a_name_with_several_definitions_lists_each_candidate(project):
    (project / "src" / "c.py").write_text("def alpha():\n    return 3\n")
    run = await run_script(project, "print(source('alpha'))")
    listed = await run_script(project, "print(chr(10).join(definition('alpha')))")
    assert run.output == listed.output
    assert run.output.splitlines()[:2] == ["src/a.py:1: a.alpha", "src/c.py:1: c.alpha"]


async def test_source_of_an_unknown_name_reports_only_missing(project):
    run = await run_script(project, "print(source('нет_такого'))")
    assert run.output == "не найдено: нет_такого"


async def test_replace_source_of_a_method_written_without_indentation_keeps_the_old_indent(project):
    new = "def method(self):\n    return 9\n"
    code = f"replace_source('method', {new!r})"
    run = await run_script(project, code)
    assert not run.failed
    assert (project / "src" / "a.py").read_text() == (
        "def alpha():\n"
        "    return 1\n"
        "\n"
        "\n"
        "def helper():\n"
        "    alpha()\n"
        "\n"
        "\n"
        "class Widget:\n"
        "    def method(self):\n"
        "        return 9\n"
    )


async def test_replace_source_of_a_decorated_function_replaces_the_decorator_too(with_decorated):
    new = "def slow(value):\n    return 0\n"
    code = f"replace_source('slow', {new!r})"
    run = await run_script(with_decorated, code)
    assert not run.failed
    assert (with_decorated / "src" / "d.py").read_text() == f"import functools\n\n\n{new}"


async def test_replace_source_accepts_several_definitions_instead_of_one(project):
    new = "def helper():\n    return 1\n\n\ndef second():\n    return 2\n"
    code = f"replace_source('helper', {new!r})"
    run = await run_script(project, code)
    assert not run.failed
    assert (project / "src" / "a.py").read_text() == (
        "def alpha():\n"
        "    return 1\n"
        "\n"
        "\n"
        f"{new}"
        "\n"
        "\n"
        "class Widget:\n"
        "    def method(self):\n"
        "        return alpha()\n"
    )


async def test_replace_source_leaves_the_bytes_outside_the_definition_unchanged(project):
    (project / "src" / "e.py").write_text(CYRILLIC_SOURCE)
    new = "def target():\n    return 2\n"
    code = f"replace_source('target', {new!r})"
    run = await run_script(project, code)
    assert not run.failed
    assert (project / "src" / "e.py").read_bytes() == ("# WHY: кириллица\n\n" + new).encode()


@pytest.mark.parametrize(
    ("name", "new", "config", "reason"),
    [
        ("нет_такого", "def нет_такого():\n    pass\n", {}, "не найдено: нет_такого"),
        ("alpha", "def alpha():\n    return 4\n", {}, "src/a.py:1: a.alpha\nsrc/c.py:1: c.alpha"),
        ("helper", "def helper(:\n    return 4\n", {}, "не разбирается"),
        ("helper", "def helper():\n    pass\n", {"closed": ["src/a.py"]}, "src/a.py"),
        ("helper", "\n", {}, "непустой"),
    ],
    ids=["missing", "several", "broken", "closed", "empty"],
)
async def test_replace_source_denials_leave_the_file_untouched(project, name, new, config, reason):
    (project / "src" / "c.py").write_text("def alpha():\n    return 3\n")
    run = await run_script(project, f"replace_source({name!r}, {new!r})", **config)
    assert run.failed or run.denial is not None
    assert reason in run.output
    assert (project / "src" / "a.py").read_text() == A_SOURCE


async def test_replace_source_with_new_comment_is_rejected(project):
    new = "def helper():\n    return 1  # added\n"
    run = await run_script(project, f"replace_source('helper', {new!r})", recording(comment_checker))
    assert "комментарии запрещены: src/a.py:1" in run.output
    assert (project / "src" / "a.py").read_text() == A_SOURCE


async def test_replace_source_keeps_the_text_of_multiline_strings(project):
    new = 'def method(self):\n    return """a\nb"""\n'
    run = await run_script(project, f"replace_source('method', {new!r})")
    assert not run.failed
    changed = (project / "src" / "a.py").read_text()
    assert changed.endswith('    def method(self):\n        return """a\nb"""\n')


async def test_outline_starts_a_decorated_function_at_its_decorator(with_decorated):
    run = await run_script(with_decorated, "print(outline('src/d.py')[0])")
    assert run.output == "4-6: d.slow"


async def test_source_returns_the_new_text_after_replace_source(project):
    code = (
        "replace_source('alpha', 'def alpha():' + chr(10) + '    return 7' + chr(10))\n"
        "print(source('alpha'))"
    )
    run = await run_script(project, code)
    assert not run.failed
    assert run.output == "src/a.py:1-2\ndef alpha():\n    return 7"


async def test_outline_lists_every_definition_in_file_order(project):
    (project / "src" / "g.py").write_text(
        "def outer():\n"
        "    async def inner():\n"
        "        return 1\n"
        "    return inner\n"
        "\n"
        "\n"
        "class Box:\n"
        "    async def slow(self):\n"
        "        await outer()\n"
    )
    run = await run_script(project, "print(chr(10).join(outline('src/g.py')))")
    assert run.output.splitlines() == [
        "1-4: g.outer",
        "2-3: g.outer.inner",
        "7-9: g.Box",
        "8-9: g.Box.slow",
    ]
