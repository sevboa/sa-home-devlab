from __future__ import annotations

import hashlib
import json
import re
import shlex
from dataclasses import dataclass
from typing import Any

from sa_home_devlab.agent.paths import matches
from sa_home_devlab.agent.readstate import STYLE_CB_V5, RepeatLog
from sa_home_devlab.agent.sandbox import FileSandbox, SandboxPathError, safe_relative
from sa_home_devlab.agent.script import (
    TestCounts,
    api_functions,
    api_stubs,
)
from sa_home_devlab.agent.spec import AgentSpec

TOOL_LIST_FILES = "list_files"
TOOL_READ_FILE = "read_file"
TOOL_GREP = "grep"
TOOL_EDIT_FILE = "edit_file"
TOOL_WRITE_FILE = "write_file"
TOOL_RUN_COMMAND = "run_command"
TOOL_RUN_TESTS = "run_tests"
TOOL_FINISH = "finish"
TOOL_ASK_OWNER = "ask_owner"
TOOL_STEP_DONE = "step_done"
TOOL_SEARCH = "search"
TOOL_EXECUTE = "execute"
UNKNOWN_TOOL_EXAMPLE = f"; код идёт строкой Python в аргументе code инструмента {TOOL_EXECUTE}"

READ_ONLY_TOOLS = frozenset({TOOL_LIST_FILES, TOOL_READ_FILE, TOOL_GREP, TOOL_SEARCH})
MUTATING_TOOLS = frozenset({TOOL_EDIT_FILE, TOOL_WRITE_FILE, TOOL_RUN_COMMAND})

LIST_MAX_ENTRIES = 200
GREP_MAX_MATCHES = 50
GREP_MAX_FILE_BYTES = 200_000
GREP_LINE_CHARS = 200

SEARCH_EMPTY = 'функций с таким словом нет; search("") покажет все'
UNKNOWN_TOOL_TEXT = "инструмента {name!r} нет; есть: {names}"
LOCKED_PATH_TEXT = (
    "путь {path} — тест-файл тестера, запись закрыта; её открывает отвечающий, когда "
    "возвращает задание с этим путём в unlock"
)
NEWLINE_ADDED = "; в конец файла дописан перевод строки"


class ToolError(Exception):
    pass


@dataclass(frozen=True)
class ControlRequest:
    tool: str
    args: dict[str, str]
    label: str


@dataclass(frozen=True)
class ToolOutcome:
    text: str
    mutating: bool = False
    green: bool | None = None
    control: ControlRequest | None = None
    denial: str | None = None
    blocked: str | None = None
    tests: TestCounts | None = None


def _schema(name: str, description: str, **properties: dict[str, str]) -> dict[str, Any]:
    required = [key for key, spec in properties.items() if not spec.pop("optional", None)]
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _text(description: str, optional: bool = False) -> dict[str, Any]:
    return {
        "type": "string",
        "description": description,
        **({"optional": True} if optional else {}),
    }


def _integer(description: str) -> dict[str, Any]:
    return {"type": "integer", "description": description, "optional": True}


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    _schema(
        TOOL_LIST_FILES,
        "Список файлов проекта (относительные пути).",
        prefix=_text("Только пути, начинающиеся с этого префикса", optional=True),
    ),
    _schema(
        TOOL_READ_FILE,
        "Читает файл по строкам.",
        path=_text("Путь файла"),
        start_line=_integer("Первая строка, с 1"),
        end_line=_integer("Последняя строка включительно"),
    ),
    _schema(
        TOOL_GREP,
        "Поиск регулярного выражения по текстовым файлам проекта.",
        pattern=_text("Регулярное выражение"),
        path_prefix=_text("Искать только в путях с этим префиксом", optional=True),
    ),
    _schema(
        TOOL_EDIT_FILE,
        "Заменяет в файле один фрагмент old на new.",
        path=_text("Путь файла"),
        old=_text("Заменяемый фрагмент"),
        new=_text("Новый фрагмент"),
    ),
    _schema(
        TOOL_WRITE_FILE,
        "Создаёт файл или полностью перезаписывает его.",
        path=_text("Путь файла"),
        content=_text("Содержимое файла"),
    ),
    _schema(
        TOOL_RUN_COMMAND,
        "Запускает разрешённую команду без оболочки.",
        command=_text("Команда одной строкой"),
    ),
    _schema(
        TOOL_RUN_TESTS,
        "Запускает указанные тесты проекта.",
        paths=_text("Пути тестов через пробел"),
    ),
    _schema(
        TOOL_STEP_DONE,
        "Фиксирует законченный шаг.",
        title=_text("Что сделано на этом шаге"),
    ),
    _schema(
        TOOL_ASK_OWNER,
        "Задаёт вопрос владельцу.",
        question=_text("Вопрос"),
    ),
    _schema(
        TOOL_FINISH,
        "Завершает работу.",
        summary=_text("Что сделано"),
    ),
]

SEARCH_DEFINITION = _schema(
    TOOL_SEARCH,
    "Сигнатуры функций API.",
    query=_text("Слово из имени или описания функции"),
)
EXECUTE_DEFINITION = _schema(
    TOOL_EXECUTE,
    "Исполняет код Python.",
    code=_text("Код Python"),
)


def _argument(args: dict[str, Any], key: str, kind: type, default: Any = None) -> Any:
    value = args.get(key, default)
    if value is None and default is None and kind is not int:
        raise ToolError(f"не хватает аргумента {key}")
    if value is not None and not isinstance(value, kind):
        raise ToolError(f"аргумент {key}: ожидается {kind.__name__}")
    return value


def _with_final_newline(data: bytes) -> bytes | None:
    if not data or data.endswith(b"\n") or b"\0" in data:
        return None
    try:
        data.decode()
    except UnicodeDecodeError:
        return None
    crlf = b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
    return data + (b"\r\n" if crlf else b"\n")


class ToolBox:
    def __init__(
        self,
        sandbox: FileSandbox,
        spec: AgentSpec,
        read_lines: int = 200,
    ) -> None:
        self._sandbox = sandbox
        self._spec = spec
        self._read_lines = read_lines
        self._repeats = RepeatLog() if spec.code_mode and spec.prompt_style == STYLE_CB_V5 else None
        self._script_names = api_functions(claude_read=self._repeats is not None)
        self._handlers: dict[str, Any] = {
            TOOL_LIST_FILES: self._list_files,
            TOOL_READ_FILE: self._read_file,
            TOOL_GREP: self._grep,
            TOOL_EDIT_FILE: self._edit_file,
            TOOL_WRITE_FILE: self._write_file,
            TOOL_RUN_COMMAND: self._run_command,
            TOOL_RUN_TESTS: self._run_tests,
        }
        if spec.code_mode:
            self._handlers = {TOOL_SEARCH: self._search, TOOL_EXECUTE: self._execute}

    @property
    def code_mode(self) -> bool:
        return self._spec.code_mode

    @property
    def definitions(self) -> list[dict[str, Any]]:
        if self._spec.code_mode:
            return [SEARCH_DEFINITION, EXECUTE_DEFINITION]
        return TOOL_DEFINITIONS

    def dispatch(self, name: str, args: dict[str, Any]) -> Any:
        handler = self._handlers.get(name)
        if handler is None:
            raise ToolError(self.unknown_text(name))
        return handler(args)

    def knows(self, name: str) -> bool:
        if name in self._handlers:
            return True
        return bool(self._spec.code_mode and name in self._script_names)

    async def tree_fingerprint(self) -> str:
        changed = await self._sandbox.changed_digests()
        return hashlib.sha256(json.dumps(changed, sort_keys=True).encode()).hexdigest()

    def script_code(self, name: str, args: dict[str, Any]) -> str | None:
        if name == TOOL_EXECUTE:
            code = args.get("code")
            return code if isinstance(code, str) else None
        return None

    def unknown_text(self, name: str) -> str:
        names = ", ".join(d["function"]["name"] for d in self.definitions)
        return UNKNOWN_TOOL_TEXT.format(name=name, names=names)

    async def call(
        self, name: str, args: dict[str, Any], step_gate: Any = None
    ) -> ToolOutcome:
        self._step_gate = step_gate
        handler = self._handlers.get(name)
        if handler is None:
            raise ToolError(self.unknown_text(name))
        try:
            result = await handler(args)
        except SandboxPathError as exc:
            raise ToolError(str(exc)) from exc
        if isinstance(result, ToolOutcome):
            return result
        return ToolOutcome(result, mutating=name in MUTATING_TOOLS)

    def _check_writable(self, path: str) -> str:
        relative = safe_relative(path)
        if matches(relative, self._spec.locked_paths):
            raise ToolError(LOCKED_PATH_TEXT.format(path=relative))
        if matches(relative, self._spec.forbidden_paths + self._spec.secret_paths):
            raise ToolError(f"путь {relative} закрыт для правок правилами проекта")
        if self._spec.write_prefixes and not any(
            relative.startswith(prefix) for prefix in self._spec.write_prefixes
        ):
            raise ToolError(
                f"путь {relative} вне путей роли: {', '.join(self._spec.write_prefixes)}"
            )
        return relative

    async def _read_text(self, path: str) -> str:
        try:
            data = self._sandbox.read_file(path)
        except (FileNotFoundError, OSError):
            raise ToolError(f"файл {path} не найден")
        try:
            return data.decode()
        except UnicodeDecodeError as exc:
            raise ToolError(f"файл {path} не текстовый") from exc

    async def _list_files(self, args: dict[str, Any]) -> str:
        prefix = _argument(args, "prefix", str, "")
        files = [f for f in self._sandbox.list_files() if f.startswith(prefix)]
        shown = files[:LIST_MAX_ENTRIES]
        tail = f"\n... ещё {len(files) - len(shown)}" if len(files) > len(shown) else ""
        return "\n".join(shown) + tail if shown else "файлов нет"

    def sync_reads(self, live_calls: list[int]) -> None:
        if self._repeats is not None:
            self._repeats.sync(live_calls)

    async def _read_file(self, args: dict[str, Any]) -> str:
        path = _argument(args, "path", str)
        text = await self._read_text(path)
        lines = text.splitlines()
        start = max(1, _argument(args, "start_line", int, 1))
        end_line = _argument(args, "end_line", int, start + self._read_lines - 1)
        if end_line < start:
            raise ToolError("end_line меньше start_line")
        end = min(len(lines), end_line)
        end = min(end, start + self._read_lines - 1)
        if start > len(lines):
            raise ToolError(f"в файле {path} только {len(lines)} строк")
        body = "\n".join(f"{n}\t{lines[n - 1]}" for n in range(start, end + 1))
        return f"{path}, строки {start}-{end} из {len(lines)}\n{body}"

    async def _grep(self, args: dict[str, Any]) -> str:
        try:
            pattern = re.compile(_argument(args, "pattern", str))
        except re.error as exc:
            raise ToolError(f"регулярное выражение: {exc}") from exc
        prefix = _argument(args, "path_prefix", str, "")
        found: list[str] = []
        for path in self._sandbox.list_files():
            if not path.startswith(prefix):
                continue
            try:
                data = self._sandbox.read_file(path)
            except (FileNotFoundError, OSError):
                continue
            if data is None or len(data) > GREP_MAX_FILE_BYTES:
                continue
            try:
                text = data.decode()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    found.append(f"{path}:{number}:{line[:GREP_LINE_CHARS]}")
                    if len(found) >= GREP_MAX_MATCHES:
                        return "\n".join(found) + f"\n... показаны первые {GREP_MAX_MATCHES}"
        return "\n".join(found) if found else "совпадений нет"

    async def _edit_file(self, args: dict[str, Any]) -> str:
        path = self._check_writable(_argument(args, "path", str))
        old = _argument(args, "old", str)
        new = _argument(args, "new", str)
        text = await self._read_text(path)
        found = text.count(old)
        if not old or found != 1:
            raise ToolError(
                f"фрагмент old найден {found} раз в {path}: нужно ровно один, добавь контекста"
            )
        data = text.replace(old, new, 1).encode()
        fixed = _with_final_newline(data)
        self._sandbox.write_file(path, fixed or data)
        return f"правка {path}: заменён один фрагмент" + (NEWLINE_ADDED if fixed else "")

    async def _write_file(self, args: dict[str, Any]) -> str:
        path = self._check_writable(_argument(args, "path", str))
        content = _argument(args, "content", str)
        data = content.encode()
        fixed = _with_final_newline(data)
        self._sandbox.write_file(path, fixed or data)
        return f"записан {path}: {len(content)} симв." + (NEWLINE_ADDED if fixed else "")

    async def _run_command(self, args: dict[str, Any]) -> str:
        try:
            argv = shlex.split(_argument(args, "command", str))
        except ValueError as exc:
            raise ToolError(f"команда не разобрана: {exc}") from exc
        if not any(argv[: len(allowed)] == allowed for allowed in self._allowed()):
            raise ToolError(
                f"команда не разрешена; разрешены: {', '.join(self._spec.allowed_commands)}"
            )
        result = self._sandbox.exec(argv, self._spec.command_timeout_s)
        return result.summary(self._spec.output_chars, self._spec.command_timeout_s)

    def _allowed(self) -> list[list[str]]:
        return [shlex.split(entry) for entry in self._spec.allowed_commands if entry.strip()]

    async def _run_tests(self, args: dict[str, Any]) -> ToolOutcome:
        if not self._spec.test_argv:
            raise ToolError("команда тестов не задана")
        tokens = _argument(args, "paths", str, "").split()
        if not tokens:
            raise ToolError("paths обязателен: укажи свои тесты, весь набор проверит finish")
        if any(t.startswith("-") for t in tokens):
            raise ToolError("paths — только пути тестов, без флагов pytest")
        paths = [safe_relative(t) for t in tokens]
        argv = [*self._spec.test_argv, *paths]
        timeout_s = self._spec.narrow_test_timeout_s
        result = self._sandbox.exec(argv, timeout_s)
        text = result.summary(self._spec.output_chars, timeout_s)
        return ToolOutcome(text, green=result.ok)

    async def _search(self, args: dict[str, Any]) -> str:
        return api_stubs(_argument(args, "query", str, "")) or SEARCH_EMPTY

    async def _execute(self, args: dict[str, Any]) -> str:
        code = _argument(args, "code", str)
        return f"выполнен код: {len(code)} симв."
