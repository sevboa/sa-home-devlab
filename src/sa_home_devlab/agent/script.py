from __future__ import annotations

import json
from dataclasses import dataclass

SCRIPT_GREP_MAX_MATCHES = 200
SCRIPT_GREP_MAX_FILE_BYTES = 200_000
SCRIPT_FILENAME = "<script>"
SCRIPT_FAILED_HEAD = "[скрипт упал]"
SCRIPT_OUTPUT_CHARS = 8_000
SCRIPT_CLIPPED_HINT = (
    "; печатай только нужное: grep() и ls() возвращают список строк, срез [:n] режет строки"
)

SCRIPT_API: tuple[tuple[str, str, str], ...] = (
    (
        "ls",
        'def ls(prefix: str = "") -> list[str]: ...',
        "отсортированный список путей файлов проекта, начинающихся с prefix",
    ),
    (
        "glob",
        "def glob(pattern: str) -> list[str]: ...",
        "пути файлов проекта по шаблону от корня",
    ),
    (
        "read",
        "def read(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "текст файла, строки start..end",
    ),
    (
        "read_numbered",
        "def read_numbered(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "то же с номерами",
    ),
    (
        "read_many",
        "def read_many(paths: list[str]) -> dict[str, str]: ...",
        "словарь путь к текст файла целиком",
    ),
    (
        "grep",
        'def grep(pattern: str, prefix: str = "", context: int = 0) -> list[str]: ...',
        "регулярное выражение Python по строкам файлов",
    ),
    (
        "edit",
        "def edit(path: str, old: str, new: str) -> None: ...",
        "заменить в файле единственное вхождение old на new",
    ),
    (
        "write",
        "def write(path: str, content: str) -> None: ...",
        "создать или перезаписать файл",
    ),
    (
        "run",
        "def run(command: str) -> Result: ...",
        "разрешённая команда строкой",
    ),
    (
        "run_tests",
        "def run_tests(paths: list[str]) -> Result: ...",
        "pytest по списку путей тестов",
    ),
    (
        "step_done",
        "def step_done(text: str) -> None: ...",
        "промежуточная проверка шага",
    ),
    (
        "finish",
        "def finish(summary: str) -> NoReturn: ...",
        "завершить задание с итогом",
    ),
    (
        "ask_owner",
        "def ask_owner(question: str) -> NoReturn: ...",
        "вопрос владельцу",
    ),
    (
        "diff",
        "def diff() -> str: ...",
        "унифицированный дифф",
    ),
    (
        "note",
        "def note(text: str) -> None: ...",
        "дописать заметку",
    ),
    (
        "notes",
        "def notes() -> str: ...",
        "текущий текст заметок",
    ),
    (
        "notes_set",
        "def notes_set(text: str) -> None: ...",
        "заменить все заметки",
    ),
    (
        "Result",
        "class Result: ...",
        "итог run()/run_tests()",
    ),
    (
        "StepRejected",
        "class StepRejected(Exception): ...",
        "страж не принял step_done()",
    ),
    (
        "EditError",
        "class EditError(Exception): ...",
        "правка или чтение не удались",
    ),
)


@dataclass(frozen=True)
class ScriptControl:
    tool: str
    args: dict[str, str]


@dataclass(frozen=True)
class TestCounts:
    key: str
    failed: int
    passed: int


@dataclass(frozen=True)
class ScriptRun:
    output: str
    failed: bool
    control: ScriptControl | None = None
    green: bool | None = None
    blocked: str | None = None
    tests: TestCounts | None = None


def _tests(payload: object) -> TestCounts | None:
    if not isinstance(payload, list) or len(payload) != 3:
        return None
    key, failed, passed = payload
    if not isinstance(key, str) or not isinstance(failed, int) or not isinstance(passed, int):
        return None
    return TestCounts(key, failed, passed)


def _control(payload: object) -> ScriptControl | None:
    if not isinstance(payload, dict):
        return None
    tool, args = payload.get("tool"), payload.get("args")
    if not isinstance(tool, str) or not isinstance(args, dict):
        return None
    return ScriptControl(tool, args)


def parse_reply(data: bytes) -> ScriptRun:
    text = data.decode(errors="replace")
    try:
        payload = json.loads(data)
    except ValueError:
        return ScriptRun(text.rstrip(), True)
    if not isinstance(payload, dict) or not isinstance(payload.get("output"), str):
        return ScriptRun(text.rstrip(), True)
    green = payload.get("green")
    blocked = payload.get("blocked")
    return ScriptRun(
        payload["output"].strip(),
        bool(payload.get("failed", True)),
        _control(payload.get("control")),
        green if isinstance(green, bool) else None,
        blocked if isinstance(blocked, str) and blocked else None,
        _tests(payload.get("tests")),
    )


def api_stubs(query: str = "", api: tuple[tuple[str, str, str], ...] = SCRIPT_API) -> str:
    needle = query.strip().lower()
    return "\n".join(
        f"{stub}  # {about}"
        for name, stub, about in api
        if needle in name.lower() or needle in about.lower()
    )


def api_functions(claude_read: bool = False, compact: bool = False) -> frozenset[str]:
    names = {name for name, stub, _ in SCRIPT_API if stub.startswith("def ")}
    if claude_read:
        return frozenset(names | {"todo"})
    if compact:
        return frozenset(names | {"check"})
    return frozenset(names)


def worker_argv(config: dict[str, object], python: str = "python") -> list[str]:
    return [python, "-I", "-c", "pass"]


def request_payload(code: str) -> bytes:
    return json.dumps({"code": code}).encode()
