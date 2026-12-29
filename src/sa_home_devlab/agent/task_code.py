from __future__ import annotations

import ast
import re
import warnings
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from sa_home_devlab.agent.context import CHARS_PER_TOKEN, task_code_block
from sa_home_devlab.agent.paths import matches
from sa_home_devlab.agent.sandbox import Sandbox, SandboxPathError
from sa_home_devlab.agent.tools_base import TOOL_READ_FILE
from sa_home_devlab.agent.tools_fs import GREP_MAX_FILE_BYTES
from sa_home_devlab.hub.task_parts import check_files_of, sources_of

SECTION_CHARS = 24_000
SECTION_WINDOW_SHARE = 0.2
CLASS_CHARS = 4000
SHORT_FILE_CHARS = 3000
OMITTED_CHARS = 600
PYTHON_SUFFIX = ".py"
DOCUMENT_SUFFIX = ".md"
PATH_TOKEN = re.compile(r"[\w@+~.-]+(?:/[\w@+~.-]+)*")
NAMES_AFTER_PATH = re.compile(r"`?[ \t]*\(([^()\n]*(?:\([^()\n]*\)[^()\n]*)*)\)")
DOTTED_NAME = re.compile(r"[^\W\d]\w*(?:\.[^\W\d]\w*)*")
QUOTED = re.compile(r"`([^`\n]+)`")
QUOTED_NAME = re.compile(rf"({DOTTED_NAME.pattern})(?:\(.*\))?")
TRANSPARENT_BLOCKS = (ast.If, ast.Try, ast.ExceptHandler, ast.With)


@dataclass(frozen=True)
class SectionTexts:
    head: str
    title: str
    brief_title: str
    omitted: str


TEXTS = {
    "ru": SectionTexts(
        head=(
            "Код, названный в задаче, уже прочитан: так файлы выглядели на старте. После правок этот "
            "текст устаревает, текущий даёт {read}. Номер и табуляция в начале строки в файл не входят."
        ),
        title="=== {path}, строки {start}-{end} из {total} ===",
        brief_title="=== {path}, строки {start}-{end} из {total}, только оглавление; целиком: {call} ===",
        omitted="Не поместилось: {calls}",
    ),
    "en": SectionTexts(
        head=(
            "The code named in the task, already read: this is how the files looked at the start. It goes "
            "stale after edits; {read} gives the current text. The number and tab that start a line are "
            "not in the file."
        ),
        title="=== {path}, lines {start}-{end} of {total} ===",
        brief_title="=== {path}, lines {start}-{end} of {total}, outline only; in full: {call} ===",
        omitted="Did not fit: {calls}",
    ),
}


@dataclass(frozen=True)
class Definition:
    name: str
    start: int
    end: int
    depth: int
    signature: str
    is_class: bool


@dataclass(frozen=True)
class SourceFile:
    path: str
    lines: tuple[str, ...]
    definitions: tuple[Definition, ...] = ()

    def numbered(self, start: int, end: int) -> str:
        return "\n".join(f"{number}\t{self.lines[number - 1]}" for number in range(start, end + 1))

    def outline(self, start: int, end: int) -> str:
        return "\n".join(
            f"{found.start}-{found.end}\t{'    ' * found.depth}{found.signature}"
            for found in self.definitions
            if start <= found.start and found.end <= end
        )

    def named(self, name: str) -> list[Definition]:
        module = self.path.removesuffix(PYTHON_SUFFIX).removesuffix("/__init__").replace("/", ".")
        return [
            found for found in self.definitions if f".{module}.{found.name}".endswith(f".{name}")
        ]


@dataclass(frozen=True)
class Excerpt:
    source: SourceFile
    start: int
    end: int
    full_chars_limit: int

    def covers(self, other: Excerpt) -> bool:
        return (
            self.source.path == other.source.path
            and self.start <= other.start
            and other.end <= self.end
        )


def _signature(node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(base) for base in (*node.bases, *node.keywords))
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    head = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""
    return f"{head} {node.name}({ast.unparse(node.args)}){returns}"


def _definitions(parent: ast.AST, prefix: str = "", depth: int = 0) -> Iterator[Definition]:
    for node in ast.iter_child_nodes(parent):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            name = prefix + node.name
            start = min([node.lineno, *(decorator.lineno for decorator in node.decorator_list)])
            is_class = isinstance(node, ast.ClassDef)
            yield Definition(
                name, start, node.end_lineno or node.lineno, depth, _signature(node), is_class
            )
            if is_class:
                yield from _definitions(node, f"{name}.", depth + 1)
        elif isinstance(node, TRANSPARENT_BLOCKS):
            yield from _definitions(node, prefix, depth)


def _parsed(path: str, text: str) -> SourceFile | None:
    lines = tuple(text.removesuffix("\n").split("\n"))
    if not path.endswith(PYTHON_SUFFIX):
        return SourceFile(path, lines)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
        return SourceFile(path, lines, tuple(_definitions(tree)))
    except (SyntaxError, ValueError, RecursionError):
        return None


@dataclass
class ProjectFiles:
    sandbox: Sandbox
    root: Path
    secret_paths: Sequence[str]
    paths: tuple[str, ...] = ()
    _texts: dict[str, str] = field(default_factory=dict)
    _sources: dict[str, SourceFile | None] = field(default_factory=dict)

    async def load_paths(self) -> None:
        self.paths = tuple(
            path for path in await self.sandbox.list_files() if not matches(path, self.secret_paths)
        )

    def _stays_open_inside(self, path: str) -> bool:
        root = self.root.resolve()
        target = (root / path).resolve()
        return target.is_relative_to(root) and not matches(
            target.relative_to(root).as_posix(), self.secret_paths
        )

    async def _read(self, path: str) -> str:
        if path not in self.paths or not self._stays_open_inside(path):
            return ""
        try:
            data = await self.sandbox.read_bytes(path)
            if data is None or len(data) > GREP_MAX_FILE_BYTES:
                return ""
            return data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        except (OSError, SandboxPathError, UnicodeDecodeError):
            return ""

    async def text(self, path: str) -> str:
        if path not in self._texts:
            self._texts[path] = await self._read(path)
        return self._texts[path]

    async def source(self, path: str) -> SourceFile | None:
        if path not in self._sources:
            text = await self.text(path)
            self._sources[path] = _parsed(path, text) if text.strip() else None
        return self._sources[path]

    async def find(self, name: str, paths: Sequence[str]) -> list[Excerpt]:
        defined = re.compile(rf"\b(?:def|class)\s+{re.escape(name.rsplit('.', 1)[-1])}\b")
        found = []
        for path in paths:
            if not path.endswith(PYTHON_SUFFIX) or not defined.search(await self.text(path)):
                continue
            source = await self.source(path)
            if source is not None:
                found += [
                    Excerpt(
                        source, item.start, item.end, CLASS_CHARS if item.is_class else SECTION_CHARS
                    )
                    for item in source.named(name)
                ]
        return found


@dataclass(frozen=True)
class NamedPath:
    path: str
    names: tuple[str, ...]


def _named_paths(text: str) -> list[NamedPath]:
    found = []
    for token in PATH_TOKEN.finditer(text):
        path = token.group().removeprefix("./").rstrip(".")
        listed = NAMES_AFTER_PATH.match(text, token.end())
        found.append(NamedPath(path, tuple(DOTTED_NAME.findall(listed.group(1))) if listed else ()))
    return found


def _quoted_names(text: str) -> list[str]:
    names = (QUOTED_NAME.fullmatch(quoted.strip()) for quoted in QUOTED.findall(text))
    return [name.group(1) for name in names if name]


async def _named_definitions(
    task: str, files: ProjectFiles
) -> tuple[list[Excerpt], set[str]]:
    excerpts: list[Excerpt] = []
    explained: set[str] = set()
    named = [item for item in _named_paths(task) if item.path.endswith(PYTHON_SUFFIX)]
    for item in named:
        scope = (item.path,) if item.path in files.paths else files.paths
        for name in item.names:
            found = await files.find(name, scope)
            if len(found) == 1:
                excerpts += found
                explained.add(item.path)
    listed = tuple(dict.fromkeys(item.path for item in named if item.path in files.paths))
    for name in _quoted_names(task):
        if name in files.paths:
            continue
        found = await files.find(name, listed) or await files.find(name, files.paths)
        if len(found) == 1:
            excerpts += found
    return excerpts, explained


async def _whole_files(
    paths: Sequence[str], files: ProjectFiles, full_chars_limit: int
) -> list[Excerpt]:
    sources = [await files.source(path) for path in paths]
    return [
        Excerpt(source, 1, len(source.lines), full_chars_limit)
        for source in sources
        if source is not None
    ]


async def _excerpts(task: str, files: ProjectFiles) -> list[Excerpt]:
    sources = [item.path for item in _named_paths(sources_of(task))]
    documents = [path for path in sources if path.endswith(DOCUMENT_SUFFIX)]
    definitions, explained = await _named_definitions(task, files)
    modules = [
        path for path in sources if path.endswith(PYTHON_SUFFIX) and path not in explained
    ]
    return [
        *await _whole_files(documents, files, SECTION_CHARS),
        *await _whole_files(check_files_of(task), files, SECTION_CHARS),
        *definitions,
        *await _whole_files(modules, files, SHORT_FILE_CHARS),
    ]


class Section:
    def __init__(self, texts: SectionTexts, code_mode: bool, limit: int) -> None:
        self._texts = texts
        self._code_mode = code_mode
        head = texts.head.format(read="read(path)" if code_mode else TOOL_READ_FILE)
        self._parts = [head]
        self._left = limit - len(task_code_block(head)) - OMITTED_CHARS
        self._complete: list[Excerpt] = []
        self._brief: list[Excerpt] = []
        self._omitted: list[str] = []

    def _read_call(self, excerpt: Excerpt) -> str:
        path, start, end = excerpt.source.path, excerpt.start, excerpt.end
        if self._code_mode:
            return f'read("{path}", {start}, {end})'
        return f'{TOOL_READ_FILE}(path="{path}", start_line={start}, end_line={end})'

    def _place(self, title: str, excerpt: Excerpt, body: str) -> bool:
        heading = title.format(
            path=excerpt.source.path,
            start=excerpt.start,
            end=excerpt.end,
            total=len(excerpt.source.lines),
            call=self._read_call(excerpt),
        )
        part = f"{heading}\n{body}"
        if not body or len(part) + 1 > self._left:
            return False
        self._parts.append(part)
        self._left -= len(part) + 1
        return True

    def add(self, excerpt: Excerpt) -> None:
        if excerpt in self._brief or any(shown.covers(excerpt) for shown in self._complete):
            return
        source, start, end = excerpt.source, excerpt.start, excerpt.end
        size = len("\n".join(source.lines[start - 1 : end]))
        if size <= excerpt.full_chars_limit and self._place(
            self._texts.title, excerpt, source.numbered(start, end)
        ):
            self._complete.append(excerpt)
        elif self._place(self._texts.brief_title, excerpt, source.outline(start, end)):
            self._brief.append(excerpt)
        else:
            self._omitted.append(self._read_call(excerpt))

    def _omitted_line(self) -> str:
        calls = list(dict.fromkeys(self._omitted))
        line = self._texts.omitted.format(calls="; ".join(calls))
        while len(line) >= OMITTED_CHARS:
            calls.pop()
            line = self._texts.omitted.format(calls="; ".join([*calls, "..."]))
        return line

    def render(self) -> str:
        if len(self._parts) == 1:
            return ""
        omitted = [self._omitted_line()] if self._omitted else []
        return task_code_block("\n".join([*self._parts, *omitted]))


def section_limit(window_tokens: int) -> int:
    return min(SECTION_CHARS, int(window_tokens * CHARS_PER_TOKEN * SECTION_WINDOW_SHARE))


async def task_code_section(
    task: str,
    sandbox: Sandbox,
    root: Path,
    secret_paths: Sequence[str],
    window_tokens: int,
    *,
    code_mode: bool,
    lang: str,
) -> str:
    files = ProjectFiles(sandbox, root, secret_paths)
    await files.load_paths()
    section = Section(TEXTS[lang], code_mode, section_limit(window_tokens))
    for excerpt in await _excerpts(task, files):
        section.add(excerpt)
    return section.render()
