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


async def test_replace_source_accepts_definitions_as_separate_texts(project):
    method = "def method(self):\n    return 1"
    second = "def second(self):\n    return 2"
    run = await run_script(project, f"replace_source('method', {method!r}, {second!r})")
    assert not run.failed
    assert (project / "src" / "a.py").read_text().endswith(
        "class Widget:\n"
        "    def method(self):\n"
        "        return 1\n"
        "\n"
        "    def second(self):\n"
        "        return 2\n"
    )


async def test_replace_source_refuses_to_repeat_a_neighbour(project):
    new = "def alpha():\n    return 4\n\n\ndef helper():\n    return 5\n"
    run = await run_script(project, f"replace_source('alpha', {new!r})")
    assert "уже есть helper" in run.output
    assert (project / "src" / "a.py").read_text() == A_SOURCE


@pytest.mark.parametrize(
    ("stop", "head"),
    [("missing_name", "Traceback"), ("edit('src/a.py', 'нет', 'x')", "фрагмент old")],
    ids=["crash", "denied-edit"],
)
async def test_a_stopped_script_says_what_was_written_and_what_did_not_run(project, stop, head):
    code = f"edit('src/a.py', 'return 1', 'return 2')\n{stop}\nprint('дальше')"
    run = await run_script(project, code)
    assert run.output.startswith(head)
    assert run.output.endswith(
        "[скрипт остановлен на строке 2: правки до неё записаны: src/a.py; код после неё не выполнен]"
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
    assert run.output == "4-6: slow(value)"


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
        "1-4: outer()",
        "2-3:   inner()",
        "7-9: class Box",
        "8-9:   slow(self)",
    ]


async def test_printed_outline_takes_a_line_per_definition_also_after_a_slice(project):
    run = await run_script(project, "print(outline('src/a.py'))\nprint(outline('src/a.py')[2:])")
    assert run.output.splitlines() == [
        "1-2: alpha()",
        "5-6: helper()",
        "9-11: class Widget",
        "10-11:   method(self)",
        "9-11: class Widget",
        "10-11:   method(self)",
    ]


async def test_outline_shows_parameter_names_and_shortens_a_long_list(project):
    many = ", ".join(f"parameter_{index}" for index in range(20))
    (project / "src" / "g.py").write_text(
        "def every(first, /, second: int = 1, *rest, third=None, **others):\n    pass\n"
        "def named(*, only):\n    pass\n"
        f"def wide({many}):\n    pass\n"
    )
    run = await run_script(project, "print(outline('src/g.py'))")
    lines = run.output.splitlines()
    assert lines[:2] == ["1-2: every(first, /, second, *rest, third, **others)", "3-4: named(*, only)"]
    assert lines[2].startswith("5-6: wide(parameter_0, ") and lines[2].endswith(", ...)")
    assert len(lines[2]) < 90


async def test_outline_of_a_file_without_definitions_stays_an_empty_list(project):
    (project / "src" / "g.py").write_text("VALUE = 1\n")
    run = await run_script(project, "print(outline('src/g.py'), len(outline('src/g.py')))")
    assert run.output == "[] 0"


def big_class(methods=60, fields=2):
    lines = ["@register", "class Big(Base):", '    """About."""']
    lines += [f"    field_{index}: int = {index}" for index in range(fields)]
    lines += ["    table = {", "        1: 2,", "    }"]
    for index in range(methods):
        lines += ["", f"    def step_{index}(self, value):", f"        total = value + {index}"]
        lines += ["        total += len(str(total)) * 2", "        return total"]
    return "\n".join(lines) + "\n"


async def test_source_of_a_big_class_gives_its_head_fields_and_methods(project):
    text = big_class()
    (project / "src" / "big.py").write_text(text)
    run = await run_script(project, "print(source('Big'))")
    lines = run.output.splitlines()
    assert lines[:9] == [
        f"src/big.py:1-{len(text.splitlines())}",
        "@register",
        "class Big(Base):",
        '    """About."""',
        "    field_0: int = 0",
        "    field_1: int = 1",
        "    table = { ...",
        "10-13: step_0(self, value)",
        "15-18: step_1(self, value)",
    ]
    assert "source('Big.step_0')" in lines[-1] and "source('Big', full=True)" in lines[-1]
    assert "total" not in run.output


@pytest.mark.parametrize(("methods", "fields"), [(400, 2), (0, 400), (400, 400)])
async def test_short_answer_about_a_huge_class_stays_within_the_limit(project, methods, fields):
    (project / "src" / "big.py").write_text(big_class(methods, fields))
    run = await run_script(project, "print(source('Big'))")
    assert "... ещё " in run.output
    assert len(run.output) < 4000
    assert ("source('Big.step_0')" in run.output) is (methods > 0)


async def test_calls_named_in_the_short_answer_give_the_exact_code(project):
    text = big_class()
    (project / "src" / "big.py").write_text(text)
    code = "print(source('Big', full=True))\nprint(source('Big.step_0'))"
    run = await run_script(project, code)
    method = "\n".join(text.splitlines()[9:13])
    assert run.output == (
        f"src/big.py:1-{len(text.splitlines())}\n{text.rstrip()}\nsrc/big.py:10-13\n{method}"
    )


async def test_source_of_a_long_function_gives_all_of_it(project):
    body = "".join(f"    value_{index} = {index}\n" for index in range(400))
    (project / "src" / "long.py").write_text(f"def long_one():\n{body}")
    run = await run_script(project, "print(source('long_one'))")
    assert run.output == f"src/long.py:1-401\ndef long_one():\n{body}".rstrip()


async def test_replace_source_of_a_big_class_replaces_all_of_it(project):
    (project / "src" / "big.py").write_text(f"VALUE = 1\n\n\n{big_class()}")
    run = await run_script(project, "replace_source('Big', 'class Big:\\n    pass\\n')")
    assert not run.failed
    assert (project / "src" / "big.py").read_text() == "VALUE = 1\n\n\nclass Big:\n    pass\n"
