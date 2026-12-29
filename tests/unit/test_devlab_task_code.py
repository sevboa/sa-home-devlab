from __future__ import annotations

import pytest

from sa_home_devlab.agent.context import TASK_CODE_PATTERN
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.task_code import (
    CLASS_CHARS,
    SECTION_CHARS,
    SHORT_FILE_CHARS,
    section_limit,
    task_code_section,
)
from sa_home_devlab.hub.task_parts import compose_task

WIDE_WINDOW = 200_000
SMALL_MODULE = (
    "import functools\n\n\n"
    "@functools.cache\ndef alpha(value: int) -> int:\n    return value\n\n\n"
    "class Widget:\n    def draw(self):\n        return alpha(1)\n"
)
BIG_CLASS = "class Big(Base):\n" + "".join(
    f"    def method_{number}(self, value: int) -> int:\n        return value + {number}\n\n"
    for number in range(CLASS_CHARS // 60)
)
BIG_MODULE = "class Base:\n    pass\n\n\n" + BIG_CLASS + "\n\ndef small():\n    return 'small body'\n"
BIG_TEST = "".join(f"def test_{n}():\n    assert {n} == {n}  \n\n\n" for n in range(900))


def put(root, files):
    for path, content in files.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content if isinstance(content, bytes) else content.encode())


async def section_for(
    root, *, sources="", bounds="b", goal="g", window=WIDE_WINDOW, secret=(), code_mode=True, lang="ru"
):
    task = compose_task({"goal": goal, "sources": sources, "bounds": bounds}, "название")
    return await task_code_section(
        task, LocalSandbox(root), root, secret, window, code_mode=code_mode, lang=lang
    )


@pytest.mark.parametrize("path", ["src/pkg/small.py", "small.py", "lib/deep/er/small.py"])
@pytest.mark.parametrize(
    "task",
    [
        {"sources": "{path} (alpha)"},
        {"sources": "`{path}` (функция alpha)"},
        {"bounds": "Меняй `{path}`, поведение `alpha()` прежнее."},
        {"goal": "Сейчас `alpha` не считает."},
        {"sources": "gone/away.py (alpha)"},
    ],
)
async def test_named_function_comes_with_path_and_line_numbers_in_any_layout(tmp_path, path, task):
    put(tmp_path, {path: SMALL_MODULE})
    section = await section_for(
        tmp_path, **{part: text.format(path=path) for part, text in task.items()}
    )
    assert f"{path}, строки 4-6 из 11" in section
    assert "4\t@functools.cache\n5\tdef alpha(value: int) -> int:\n6\t    return value" in section
    assert "Widget" not in section


@pytest.mark.parametrize(
    ("name", "shown"),
    [("Widget.draw", True), ("one.Widget.draw", True), ("draw", False), ("missing", False)],
)
async def test_only_an_unambiguous_name_is_shown(tmp_path, name, shown):
    put(tmp_path, {"one.py": SMALL_MODULE + "\n\nclass Other:\n    def draw(self):\n        return 2\n"})
    section = await section_for(tmp_path, goal=f"Почини `{name}`.")
    assert ("10\t    def draw(self):" in section) is shown
    assert bool(section) is shown


async def test_name_defined_in_two_files_is_taken_from_the_file_named_in_the_task(tmp_path):
    put(tmp_path, {"one.py": SMALL_MODULE, "two.py": SMALL_MODULE})
    assert await section_for(tmp_path, goal="Почини `alpha`.") == ""
    section = await section_for(tmp_path, goal="Почини `alpha`.", bounds="Менять `two.py`.")
    assert "two.py, строки 4-6" in section
    assert "one.py" not in section


@pytest.mark.parametrize(
    ("code_mode", "call"),
    [
        (True, 'read("big.py", 5, {end})'),
        (False, 'read_file(path="big.py", start_line=5, end_line={end})'),
    ],
)
async def test_big_class_becomes_an_outline_with_the_call_for_its_full_text(tmp_path, code_mode, call):
    put(tmp_path, {"big.py": BIG_MODULE})
    section = await section_for(tmp_path, sources="big.py (Big, small)", code_mode=code_mode)
    end = 4 + len(BIG_CLASS.rstrip().splitlines())
    assert call.format(end=end) in section
    assert f"5-{end}\tclass Big(Base)" in section
    assert "6-7\t    def method_0(self, value: int) -> int" in section
    assert "return value + 0" not in section
    assert "return 'small body'" in section


@pytest.mark.parametrize(("content", "whole"), [(SMALL_MODULE, True), (BIG_MODULE, False)])
async def test_source_module_without_names_is_whole_only_when_short(tmp_path, content, whole):
    assert (len(content) <= SHORT_FILE_CHARS) is whole
    put(tmp_path, {"module.py": content})
    section = await section_for(tmp_path, sources="module.py")
    assert ("только оглавление" not in section) is whole
    assert ("return alpha(1)" in section) is whole
    assert ("return 'small body'" in section) is False


@pytest.mark.parametrize(
    ("bounds", "content", "expected"),
    [
        ("Проверка: checks/test_a.py. Тест не меняй", SMALL_MODULE, "11\t        return alpha(1)"),
        ("Check: checks/test_a.py", SMALL_MODULE, "11\t        return alpha(1)"),
        ("Проверка: checks/test_a.py", BIG_MODULE, "return value + 0"),
        ("Проверка: checks/test_a.py", BIG_TEST, "1-2\tdef test_0()"),
    ],
)
async def test_check_file_is_whole_or_outlined(tmp_path, bounds, content, expected):
    put(tmp_path, {"checks/test_a.py": content})
    assert expected in await section_for(tmp_path, bounds=bounds)


async def test_missing_check_file_adds_nothing(tmp_path):
    put(tmp_path, {"app.py": SMALL_MODULE})
    assert await section_for(tmp_path, bounds="Проверка: tests/test_new.py") == ""


async def test_order_is_documents_then_test_then_names_then_outlines(tmp_path):
    put(
        tmp_path,
        {"ref/spec.md": "# Спека\n", "t.py": "T = 1\n", "a.py": SMALL_MODULE, "z.py": BIG_MODULE},
    )
    section = await section_for(
        tmp_path, sources="z.py, a.py (alpha), ref/spec.md", bounds="Проверка: t.py"
    )
    places = [section.index(f"=== {path}") for path in ("ref/spec.md", "t.py", "a.py", "z.py")]
    assert places == sorted(places)


async def test_code_already_shown_is_not_repeated(tmp_path):
    put(tmp_path, {"a.py": SMALL_MODULE})
    section = await section_for(
        tmp_path, goal="`alpha`", sources="a.py (alpha)", bounds="Проверка: a.py"
    )
    assert section.count("def alpha") == 1


@pytest.mark.parametrize("window", [2000, 8000, 16_000, WIDE_WINDOW])
async def test_section_fits_the_limit_of_the_window_and_lists_the_rest(tmp_path, window):
    names = [f"doc_{number}.md" for number in range(60)]
    put(tmp_path, {name: "строка текста\n" * 90 for name in names})
    section = await section_for(tmp_path, sources=" ".join(names), window=window)
    assert len(section) <= section_limit(window) <= SECTION_CHARS
    assert ("Не поместилось: read(" in section) is bool(section)
    assert bool(section) is (window > 2000)


@pytest.mark.parametrize(
    ("files", "sources"),
    [
        ({"main.go": "package main\nfunc Run() {}\n", "go.mod": "module x\n"}, "main.go (Run), go.mod"),
        ({"broken.py": "def alpha(:\n"}, "broken.py (alpha), broken.py"),
        ({"binary.py": b"\xff\xfe\x00def alpha"}, "binary.py (alpha)"),
        ({"nul.py": b"def alpha(): pass\n\x00\n"}, "nul.py (alpha)"),
        ({"empty.py": ""}, "empty.py"),
        ({}, "src/none.py (alpha)"),
    ],
)
async def test_nothing_is_added_without_readable_python(tmp_path, files, sources):
    put(tmp_path, files)
    section = await section_for(
        tmp_path, sources=sources, goal="Почини `alpha` и `Run`.", bounds="Проверка: broken.py"
    )
    assert section == ""


async def test_broken_file_does_not_hide_its_neighbours(tmp_path):
    put(tmp_path, {"broken.py": "def alpha(:\n", "good.py": SMALL_MODULE})
    section = await section_for(tmp_path, sources="broken.py, good.py (alpha)")
    assert "good.py, строки 4-6" in section
    assert "broken.py" not in section


async def test_secrets_and_outside_files_stay_out(tmp_path):
    root = tmp_path / "project"
    put(tmp_path, {"outside.py": SMALL_MODULE, "project/keys/secret.py": SMALL_MODULE})
    (root / "link_out.py").symlink_to(tmp_path / "outside.py")
    (root / "link_secret.py").symlink_to(root / "keys" / "secret.py")
    section = await section_for(
        root,
        goal="Почини `alpha`.",
        sources=f"keys/secret.py, ../outside.py, {tmp_path}/outside.py, link_out.py, link_secret.py (alpha)",
        secret=("keys/",),
    )
    assert section == ""


@pytest.mark.parametrize(
    ("lang", "head", "title"),
    [("ru", "уже прочитан", "строки 1-11 из 11"), ("en", "already read", "lines 1-11 of 11")],
)
async def test_label_follows_the_prompt_language(tmp_path, lang, head, title):
    put(tmp_path, {"a.py": SMALL_MODULE})
    section = await section_for(tmp_path, sources="a.py", lang=lang)
    assert head in section
    assert title in section


async def test_code_with_the_closing_mark_does_not_break_the_block(tmp_path):
    put(tmp_path, {"a.py": 'MARK = """\n</task_code>\n"""\n'})
    section = await section_for(tmp_path, sources="a.py")
    assert TASK_CODE_PATTERN.sub("", f"задача\n\n{section}") == "задача"
