from __future__ import annotations

import inspect
import json
from dataclasses import dataclass

from sa_home_devlab.agent import pytest_failures
from sa_home_devlab.agent.notes import NOTES_LIMIT_CHARS
from sa_home_devlab.agent.sandbox import IGNORED_DIRS

CONTROL_STEP_DONE = "step_done"
CONTROL_FINISH = "finish"
CONTROL_ASK_OWNER = "ask_owner"
CONTROL_ORDER_TEST = "order_test"
SCRIPT_GREP_MAX_MATCHES = 200
SCRIPT_CODE_GRAPH_MAX_LINES = 200
SCRIPT_GREP_MAX_FILE_BYTES = 200_000
SCRIPT_FILENAME = "<script>"
SCRIPT_FAILED_HEAD = "[скрипт упал]"
SCRIPT_OUTPUT_CHARS = 8_000
SCRIPT_CLIPPED_HINT = (
    "; печатай только нужное: grep() и ls() возвращают список строк, срез [:n] режет строки"
)
ASK_OWNER_DENIED = "ask_owner недоступен профилю тестера: вопрос не отправлен"
ASK_OWNER_PROFILE_DENIED = "ask_owner недоступен этому профилю: вопрос не отправлен"
ORDER_TEST_DENIED = (
    "order_test недоступен этому профилю: заказ не принят, задание продолжается; "
    "замечание к тесту напиши в итоге finish()"
)
BASE_TEST_NOTE_RED = (
    "упал тест, существовавший до правок задания; у профиля тестера запись открыта "
    "только в тестах"
)
HOST_CLOSED = "хост закрыл канал: вызов из скрипта не выполнен"
PROCESS_FORBIDDEN = (
    "процесс не запущен: subprocess и os.system в скрипте закрыты, "
    "процессы запускаются через run()/run_tests()"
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
        ("пути файлов проекта по шаблону от корня: * внутри каталога, ** через каталоги, ? один "
        "символ; glob(\"**/*.py\")"),
    ),
    (
        "read",
        "def read(path: str, start: int = 1, end: int | None = None) -> str: ...",
        ("текст файла, строки start..end (с 1, end включительно), без start и end — весь файл; "
        "точный текст, годится для old в edit(); нет файла, файл не текстовый или start за "
        "концом файла — EditError («в файле N строк»)"),
    ),
    (
        "read_numbered",
        "def read_numbered(path: str, start: int = 1, end: int | None = None) -> str: ...",
        "то же с номерами «n<TAB>строка», для просмотра; для old в edit() не годится",
    ),
    (
        "read_many",
        "def read_many(paths: list[str]) -> dict[str, str]: ...",
        "словарь путь → текст файла целиком, как read(); нет файла — EditError",
    ),
    (
        "grep",
        'def grep(pattern: str, prefix: str = "", context: int = 0) -> list[str]: ...',
        ("регулярное выражение Python по строкам файлов с путём от prefix; возвращает список "
        "строк «путь:n:строка» (контекст «путь-n-строка»), не больше 200; pattern — имя функции, "
        "метода или класса проекта: отдельно печатается его код и кто его вызывает; оболочки "
        "нет, срез делай в Python: grep(...)[:40], а не | head"),
    ),
    (
        "definition",
        "def definition(name: str) -> list[str]: ...",
        ("определения name в рабочем дереве на момент вызова, строки «путь:строка: имя.модуля»; "
        "несколько — строка «уточни: несколько определений», ни одного — «не найдено: name»"),
    ),
    (
        "source",
        "def source(name: str, full: bool = False) -> str: ...",
        ("код одной функции, метода или класса по имени: первая строка «путь:начало-конец», дальше "
        "точный текст с декораторами; большой класс — поля и список методов, один метод — "
        "source(\"Класс.метод\"), весь код — full=True; несколько определений — те же строки, что у definition(), "
        "тогда передай имя с классом или модулем"),
    ),
    (
        "replace_source",
        "def replace_source(name: str, *new: str) -> None: ...",
        ("заменить функцию, метод или класс целиком, вместе с декораторами, на new; старый текст не "
        "нужен; new можно писать без отступа и из нескольких определений, одним текстом или "
        "несколькими; имени нет или оно не "
        "одно, код не разбирается, закрытый путь, новые комментарии или докстринги в коде "
        ".py — EditError, файл не меняется"),
    ),
    (
        "outline",
        "def outline(path: str) -> list[str]: ...",
        ("оглавление файла .py: строки «начало-конец: имя(параметры)» для каждого класса, функции "
        "и метода, вложенные с отступом; дешевле, чем read() большого файла"),
    ),
    (
        "callers",
        "def callers(name: str) -> list[str]: ...",
        ("места вызова name по рабочему дереву на момент вызова: строки «путь:строка: имя "
        "вызывающего»; вызов через чужой объект — «путь:строка: выражение.имя (possible)», "
        "упоминание без вызова — «... (reference)»; при нуле одна строка о том, что другие репо "
        "и динамические вызовы не проверены; несколько определений name — в конце строка "
        "«уточни…», тогда передай имя с модулем; не больше 200 строк"),
    ),
    (
        "callees",
        "def callees(name: str) -> list[str]: ...",
        ("вызовы внутри определения name: строки «путь:строка: цель», все нераспозванные сводятся "
        "в одну строку «... N нераспозванных вызовов», не больше 200 строк"),
    ),
    (
        "importers",
        "def importers(module: str) -> list[str]: ...",
        ("кто импортирует модуль, пакет или имя из него (хвост пути модуля тоже подходит: "
        "\"graph_memory\", \"people.claims\"): строки «путь:строка: текст импорта», "
        "относительные импорты разрешены; не больше 200 строк"),
    ),
    (
        "imports",
        "def imports(module: str) -> list[str]: ...",
        ("что импортирует модуль (имя модуля или путь .py): строки «путь:строка: текст импорта» "
        "по порядку"),
    ),
    (
        "edit",
        "def edit(path: str, old: str, new: str) -> None: ...",
        ("заменить в файле единственное вхождение old на new сразу; 0 или больше 1 вхождения "
        "(в тексте номера строк совпадений), закрытый путь, новые комментарии или докстринги "
        "в коде .py — EditError, правка не применяется"),
    ),
    (
        "write",
        "def write(path: str, content: str) -> None: ...",
        ("создать или перезаписать файл сразу; закрытый путь или новые комментарии и докстринги "
        "в коде .py — EditError, правка не применяется"),
    ),
    (
        "run",
        "def run(command: str) -> Result: ...",
        ("разрешённая команда строкой без оболочки: без |, &&, > и подстановок (pytest…, ruff…); "
        "вернёт Result; недопустимая команда — Result с кодом 126, исключения нет"),
    ),
    (
        "run_tests",
        "def run_tests(paths: list[str]) -> Result: ...",
        ("pytest по списку путей тестов (можно путь::имя_теста); вернёт Result; если упал тест, "
        "существовавший до правок задания, в output строка «упал тест, существовавший до правок "
        "задания»"),
    ),
    (
        CONTROL_STEP_DONE,
        "def step_done(text: str) -> None: ...",
        ("необязательная промежуточная проверка шага с итогом text (finish() сам закрывает все "
        "шаги); страж прогонит изменённые тесты; "
        "принят — возвращает управление, скрипт идёт дальше; не принят — StepRejected с "
        "причиной, скрипт останавливается"),
    ),
    (
        CONTROL_FINISH,
        "def finish(summary: str) -> NoReturn: ...",
        ("завершить задание с итогом summary; страж проверит дифф, тесты и правила проекта; "
        "завершает скрипт; длинный итог — в тройных кавычках: "
        "finish(\"\"\"Итог: \"x\" готов.\"\"\")"),
    ),
    (
        CONTROL_ASK_OWNER,
        "def ask_owner(question: str) -> NoReturn: ...",
        ("вопрос владельцу (длинный — в тройных кавычках, как у finish()); ответ придёт "
        "следующим сообщением; завершает скрипт"),
    ),
    (
        CONTROL_ORDER_TEST,
        "def order_test(path: str, reason: str) -> NoReturn: ...",
        ("заказать прогон файла path с замечанием reason: заказ закрывает задание, хаб "
        "перезапустит задание, которое проверяет этот файл, с этим замечанием; завершает скрипт"),
    ),
    (
        "diff",
        "def diff() -> str: ...",
        ("унифицированный дифф всех изменённых текстовых файлов рабочей копии против базы "
        "задания (src, tests, docs и остальные)"),
    ),
    (
        "note",
        "def note(text: str) -> None: ...",
        ("дописать заметку в файл заметок задания: он переживает свёртку истории и перезапуск, "
        "его текст показан тебе в начале; пиши сигнатуры, пути, ожидаемые значения, решения, "
        f"что уже сделано; лимит {NOTES_LIMIT_CHARS} симв., при переполнении заметка не "
        "пишется, а печатается просьба сжать через notes_set()"),
    ),
    (
        "notes",
        "def notes() -> str: ...",
        "текущий текст заметок задания",
    ),
    (
        "notes_set",
        "def notes_set(text: str) -> None: ...",
        "заменить все заметки целиком, чтобы сжать их, когда они заполнены",
    ),
    (
        "Result",
        "class Result: ...",
        ("итог run()/run_tests(): code: int, output: str (хвост вывода), ok: bool (code == "
        "0); print(r) печатает «[код N]» и вывод; run_tests() добавляет в output строки "
        "«комментарии запрещены: путь:строка …» и ставит ok=False, если в изменённых "
        "файлах .py есть комментарии или докстринги"),
    ),
    (
        "StepRejected",
        "class StepRejected(Exception): ...",
        "страж не принял step_done(): причина в тексте исключения, скрипт останавливается",
    ),
    (
        "EditError",
        "class EditError(Exception): ...",
        ("правка или чтение не удались: фрагмент не найден или найден не один раз, файла нет или "
        "он не текстовый, start за концом файла, путь закрыт"),
    ),
)

SCRIPT_RUN_TESTS_R2_ABOUT = (
    "pytest по списку путей тестов (можно путь::имя_теста); вернёт Result; зелёный прогон — "
    "одна строка итога, красный — только упавшие тесты с коротким трейсом; если упал тест, "
    "существовавший до правок задания, в output строка «упал тест, существовавший до правок "
    "задания»"
)
SCRIPT_CHECK_R2 = (
    "check",
    "def check(paths: list[str] | None = None) -> Result: ...",
    ("одним вызовом: узкие тесты (paths или изменённые тестовые файлы задания) и стражи проекта "
    "(ruff и др.); Result со сводкой «OK …» или «FAIL …» по каждой проверке"),
)


def with_check_api(
    api: tuple[tuple[str, str, str], ...],
    run_tests_about: str,
    check: tuple[str, str, str],
) -> tuple[tuple[str, str, str], ...]:
    result: list[tuple[str, str, str]] = []
    for name, stub, about in api:
        if name == "run_tests":
            result.append((name, stub, run_tests_about))
            result.append(check)
        else:
            result.append((name, stub, about))
    return tuple(result)


SCRIPT_API_R2 = with_check_api(SCRIPT_API, SCRIPT_RUN_TESTS_R2_ABOUT, SCRIPT_CHECK_R2)

PROLOGUE = r'''import ast
import builtins
import fnmatch
import hashlib
import importlib
import importlib.util
import io
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
import traceback
import types

_START = time.monotonic()
_IGNORED = frozenset(_CONFIG["ignored"])
_EMPTY_SEARCH_HINT_AFTER = 2
_HARD_READ_LIMIT_FACTOR = 2
_ROOT = os.getcwd()
_PLUGINS_DIR = os.path.join(_ROOT, "plugins")
if os.path.isdir(_PLUGINS_DIR):
    for _entry in sorted(os.listdir(_PLUGINS_DIR), reverse=True):
        _plugin_src = os.path.join(_PLUGINS_DIR, _entry, "src")
        if os.path.isdir(_plugin_src) and _plugin_src not in sys.path:
            sys.path.insert(0, _plugin_src)
for _path in (os.path.join(_ROOT, "src"), _ROOT):
    if os.path.isdir(_path) and _path not in sys.path:
        sys.path.insert(0, _path)

_real_popen_init = subprocess.Popen.__init__
_real_open = builtins.open
_BACKUPS = {}
_STATE = {
    "green": None,
    "tests": None,
    "reads": 0,
    "drafted": False,
    "over_limit": False,
    "depth": 0,
    "max_test_funcs": 0,
    "owned_test_files": set(),
    "empty_searches": {},
    "grep_shown": set(),
    "grep_room": 0,
}


def _forbidden(*args, **kwargs):
    raise EditError(_CONFIG["forbidden"])


subprocess.Popen.__init__ = _forbidden
for _name in dir(os):
    if _name in ("system", "popen", "fork", "forkpty") or _name.startswith(
        ("exec", "spawn", "posix_spawn")
    ):
        setattr(os, _name, _forbidden)


class EditError(Exception):
    pass


class Result:
    def __init__(self, code, output):
        self.code = code
        self.output = output

    @property
    def ok(self):
        return self.code == 0

    def __str__(self):
        return f"[код {self.code}]\n{self.output}".rstrip()

    __repr__ = __str__


class StepRejected(Exception):
    pass


class _Signal(BaseException):
    def __init__(self, tool, args):
        super().__init__(tool)
        self.tool = tool
        self.payload = args


def _signal(tool, **payload):
    raise _Signal(tool, {key: str(value) for key, value in payload.items()})


def _call(name, args):
    global _START
    began = time.monotonic()
    _send({"call": name, "args": args})
    head = _wire_in.readline()
    if not head:
        raise EditError(_CONFIG["host_closed"])
    reply = json.loads(_wire_in.read(int(head)).decode())
    _START += time.monotonic() - began
    return reply


def step_done(text):
    if not isinstance(text, str):
        raise TypeError("step_done: аргумент text должен быть строкой")
    reply = _call("step_done", {"title": text})
    if not reply.get("ok"):
        raise StepRejected(str(reply.get("reason", "")))


def diff():
    reply = _call("diff", {})
    if not reply.get("ok"):
        raise EditError(str(reply.get("reason", "")))
    return str(reply.get("value", ""))


def _notes_send(op, text):
    reply = _call("notes", {"op": op, "text": text})
    if not reply.get("ok"):
        print(str(reply.get("reason", "")))
        return None
    return str(reply.get("value", ""))


def note(text):
    if not isinstance(text, str):
        raise TypeError("note: аргумент text должен быть строкой")
    _notes_send("add", text)


def notes():
    return _notes_send("get", "") or ""


def notes_set(text):
    if not isinstance(text, str):
        raise TypeError("notes_set: аргумент text должен быть строкой")
    _notes_send("replace", text)


def finish(summary):
    _signal("finish", summary=summary)


def ask_owner(question):
    if _CONFIG.get("ask_denied"):
        raise EditError(_CONFIG["ask_denied"])
    _signal("ask_owner", question=question)


def order_test(path, reason):
    if _CONFIG.get("order_test_denied"):
        raise EditError(_CONFIG["order_test_denied"])
    _signal("order_test", path=path, reason=reason)


def _relative(path):
    path = os.fspath(path)
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    return os.path.relpath(os.path.join(_ROOT, path), _ROOT).replace(os.sep, "/")


def _matches(relative, patterns):
    return any(
        fnmatch.fnmatch(relative, pattern)
        or (pattern.endswith("/") and relative.startswith(pattern))
        for pattern in patterns
    )


def _violation(relative):
    if _resource_file(relative) is not None:
        return f"путь {relative} — ресурс только для чтения (исходники зависимости), правка закрыта"
    if relative.startswith("../") or os.path.isabs(relative):
        return f"путь {relative} вне проекта: запись открыта только для путей внутри проекта"
    if _matches(relative, _CONFIG.get("locked", [])):
        return (
            f"путь {relative} — тест-файл тестера, запись закрыта; её открывает отвечающий, "
            "когда возвращает задание с этим путём в unlock"
        )
    if _matches(relative, _CONFIG["closed"]):
        return f"путь {relative} закрыт для правок правилами проекта"
    prefixes = _CONFIG["write_prefixes"]
    if prefixes and not any(relative.startswith(prefix) for prefix in prefixes):
        return f"путь {relative} вне путей роли: {', '.join(prefixes)}"
    return None


def _backup(path):
    relative = _relative(path)
    if relative in _BACKUPS or relative.startswith("../"):
        return
    try:
        with _real_open(relative, "rb") as handle:
            _BACKUPS[relative] = handle.read()
    except OSError:
        _BACKUPS[relative] = None


_OPEN_WRITE_HINT = (
    "open() на запись в проекте не сохраняет файл: новый файл — write(path, content), "
    "правка — edit(path, old, new); например, write(\"plans/x.json\", "
    "json.dumps(data, ensure_ascii=False, indent=1))"
)


def _open(file, mode="r", *args, **kwargs):
    if isinstance(file, (str, bytes, os.PathLike)) and any(
        flag in str(kwargs.get("mode", mode)) for flag in "wax+"
    ):
        if _violation(_relative(file)) is None:
            raise EditError(_OPEN_WRITE_HINT)
        _backup(file)
    return _real_open(file, mode, *args, **kwargs)


builtins.open = _open
io.open = _open


def _walk():
    for root, dirs, files in os.walk("."):
        dirs[:] = [d for d in dirs if d not in _IGNORED]
        for name in files:
            yield os.path.relpath(os.path.join(root, name), ".").replace(os.sep, "/")


def _resource_roots():
    roots = {}
    for item in _CONFIG.get("resources", []):
        try:
            found = importlib.util.find_spec(item["package"])
        except (ImportError, ValueError):
            found = None
        locations = list(found.submodule_search_locations or []) if found else []
        if locations:
            roots[item["prefix"]] = locations[0]
    return roots


_RESOURCES = _resource_roots()


def _resource_file(relative):
    for prefix, root in _RESOURCES.items():
        if relative.startswith(prefix):
            return os.path.join(root, relative[len(prefix):])
    return None


def _resource_walk(prefix):
    for top, root in _RESOURCES.items():
        if not (top.startswith(prefix) or prefix.startswith(top)):
            continue
        for base, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in _IGNORED]
            for name in files:
                if name.endswith(".pyc"):
                    continue
                inner = os.path.relpath(os.path.join(base, name), root).replace(os.sep, "/")
                yield top + inner


def _listing(prefix):
    yield from _walk()
    if prefix:
        yield from _resource_walk(prefix)


def _resources_note():
    if not _RESOURCES:
        return ""
    return "; исходники зависимостей только для чтения: " + ", ".join(_RESOURCES)


def _missing_path_hint(prefix):
    if os.path.exists(prefix.rstrip("/") or ".") or _resource_file(prefix) is not None:
        return
    print(f"[путь {prefix} не найден в проекте{_resources_note()}]")


def _stats():
    found = {}
    for relative in _walk():
        try:
            info = os.stat(relative)
        except OSError:
            continue
        found[relative] = (info.st_size, info.st_mtime_ns)
    return found


_BASE = _stats()
_ORIGINAL = frozenset(_BASE)
_BASE_TEST_NOTE = _CONFIG.get("base_test_note") or (
    "упал тест, существовавший до правок задания"
)


def ls(prefix=""):
    found = sorted(relative for relative in _listing(prefix) if relative.startswith(prefix))
    if not found and prefix:
        _missing_path_hint(prefix)
    return found


def _bytes(path):
    real = _resource_file(_relative(path)) or path
    try:
        with _real_open(real, "rb") as handle:
            return handle.read()
    except FileNotFoundError:
        raise EditError(f"файл {path} не найден") from None


def _text(path):
    try:
        return _bytes(path).decode()
    except UnicodeDecodeError:
        raise EditError(f"файл {path} не текстовый") from None


def _journal(path, text, start, end, total):
    if not _CONFIG.get("markup"):
        return
    last = total if end is None else min(end, total)
    if last < start:
        return
    digest = hashlib.sha1(text.encode()).hexdigest()
    reply = _call(
        "reads",
        {"path": _relative(path), "digest": digest, "start": start, "end": last, "total": total},
    )
    hint = reply.get("value") if reply.get("ok") else None
    if isinstance(hint, str) and hint:
        print(hint)


def _journal_read(path, text, start, end, total):
    last = min(end, total)
    if _CONFIG.get("claude_read"):
        _unchanged(path, text, start, last, total)
    else:
        _journal(path, text, start, last, total)


def _unchanged(path, text, start, end, total):
    if end < start:
        return None
    digest = hashlib.sha1(text.encode()).hexdigest()
    reply = _call(
        "seen",
        {"path": _relative(path), "digest": digest, "start": start, "end": end, "total": total},
    )
    value = reply.get("value") if reply.get("ok") else None
    if isinstance(value, str) and value:
        print(value)


def _span(path, total, start, end, offset, limit):
    if start is None:
        start = 1 if offset is None else offset
    if end is None and limit is not None:
        end = start + max(0, limit) - 1
    elif end is not None and end < start:
        count = end
        end = start + max(0, count) - 1
        print(f"[read: end {count} меньше start {start}, взято как число строк: {start}-{end}]")
    start = max(1, start)
    if start > max(1, total):
        raise EditError(f"в файле {path} {total} строк")
    return start, total if end is None else min(end, total)


def read(path, start=None, end=None, *, offset=None, limit=None):
    text = _text(path)
    lines = text.splitlines(keepends=True)
    start, end = _span(path, len(lines), start, end, offset, limit)
    _journal_read(path, text, start, end, len(lines))
    return "".join(lines[start - 1 : end])


def read_numbered(path, start=None, end=None, *, offset=None, limit=None):
    text = _text(path)
    lines = text.splitlines()
    start, end = _span(path, len(lines), start, end, offset, limit)
    _journal_read(path, text, start, end, len(lines))
    return "\n".join(f"{n}\t{lines[n - 1]}" for n in range(start, end + 1))


def read_many(paths):
    return {path: read(path) for path in paths}


def _glob_regex(pattern):
    out = ""
    index = 0
    pattern = pattern[2:] if pattern.startswith("./") else pattern
    while index < len(pattern):
        if pattern.startswith("**/", index):
            out += "(?:.*/)?"
            index += 3
        elif pattern.startswith("**", index):
            out += ".*"
            index += 2
        elif pattern[index] == "*":
            out += "[^/]*"
            index += 1
        elif pattern[index] == "?":
            out += "[^/]"
            index += 1
        else:
            out += re.escape(pattern[index])
            index += 1
    return re.compile(out + r"\Z")


def glob(pattern, *args, **kwargs):
    compiled = _glob_regex(pattern)
    bare = pattern[2:] if pattern.startswith("./") else pattern
    literal = re.split(r"[*?\[]", bare, maxsplit=1)[0]
    return sorted(relative for relative in _listing(literal) if compiled.match(relative))


def _todo_send(op, items):
    reply = _call("todo", {"op": op, "items": items})
    if not reply.get("ok"):
        print(str(reply.get("reason", "")))
        return None
    return str(reply.get("value", ""))


def todo(items=None):
    if items is None:
        return _todo_send("get", []) or ""
    if isinstance(items, str):
        items = [items]
    entries = []
    for item in items:
        if isinstance(item, str):
            entries.append([item, "pending"])
        elif (
            isinstance(item, (list, tuple))
            and len(item) == 2
            and all(isinstance(part, str) for part in item)
        ):
            entries.append([item[0], item[1]])
        else:
            raise TypeError("todo: элементы — строки или пары (текст, статус)")
    _todo_send("set", entries)


def _grep_prefixes(args, prefix, path, paths, file):
    found = []
    context = 0
    for item in (*args, prefix, path, paths, file):
        if item is None:
            continue
        if isinstance(item, (list, tuple, set, frozenset)):
            found.extend(str(part) for part in item)
        elif isinstance(item, int) and not isinstance(item, bool):
            context = item
        else:
            found.append(os.fspath(item))
    return found or [""], context


def grep(
    pattern=None, *args, context=None, regex=None, prefix=None, path=None, paths=None, file=None
):
    if pattern is None:
        pattern = regex
    if pattern is None:
        raise TypeError("grep: не передан pattern")
    prefixes, positional_context = _grep_prefixes(args, prefix, path, paths, file)
    if context is None:
        context = positional_context
    try:
        compiled = re.compile(pattern)
    except re.error:
        compiled = re.compile(re.escape(pattern))
        print("[шаблон не регулярное выражение: искал как текст]")
    found = []
    total = 0
    for name in sorted({found for start in prefixes for found in ls(start)}):
        if os.path.getsize(_resource_file(name) or name) > _CONFIG["max_bytes"]:
            continue
        try:
            lines = _text(name).splitlines()
        except (EditError, OSError):
            continue
        hits = []
        for index, line in enumerate(lines):
            if compiled.search(line):
                hits.append(index)
                total += 1
                if total >= _CONFIG["max_matches"]:
                    break
        shown = sorted({
            near
            for hit in hits
            for near in range(max(0, hit - context), min(len(lines), hit + context + 1))
        })
        marks = set(hits)
        for index in shown:
            sep = ":" if index in marks else "-"
            found.append(f"{name}{sep}{index + 1}{sep}{lines[index]}")
        if total >= _CONFIG["max_matches"]:
            found.append(f"... показаны первые {_CONFIG['max_matches']} совпадений")
            break
    if not found:
        _note_empty_search(pattern)
    else:
        _show_definition(pattern, tuple(prefixes))
    return found


_CODE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*")


def _show_definition(name, prefixes):
    if not _CODE_NAME.fullmatch(name) or name in _STATE["grep_shown"]:
        return
    found = _found_definitions(name)
    if not found:
        return
    _STATE["grep_shown"].add(name)
    notes = list(_definition_notes(name, found))
    if not any(relative.startswith(prefixes) for relative, _, _, _ in found):
        notes = notes[-1:]
    for text in notes:
        if len(text) < _STATE["grep_room"]:
            _STATE["grep_room"] -= len(text) + 1
            print(text)
            break


def _definition_notes(name, found):
    if len(found) > 1:
        places = _first_items(_definition_places(found), _GREP_PLACES, f"definition({name!r})")
        head = f"[«{name}»: определений {len(found)}, код одного — source() с классом или модулем в имени:]"
        yield "\n".join([head, *places])
        return
    relative, _, _, node = found[0]
    start, end = _definition_span(node)
    place = f"{relative}:{start}-{end}"
    calls = [" ".join(line.split())[:_GREP_LINE_CHARS] for line in callers(name)]
    calls.sort(key=lambda line: line.endswith("(reference)"))
    shown_calls = "\n".join(
        [f"[кто вызывает «{name}»:]", *_first_items(calls, _GREP_PLACES, f"callers({name!r})")]
    )
    yield f"[определение «{name}»:]\n{source(name)}\n{shown_calls}"
    yield f"[определение «{name}»: {place}, код — source({name!r})]\n{shown_calls}"
    yield f"[определение «{name}»: {place}, код — source({name!r}), вызовы — callers({name!r})]"


def _first_items(lines, count, rest):
    shown = [f"  {line}" for line in lines[:count]]
    if len(lines) > count:
        shown.append(f"  ... ещё {len(lines) - count}: {rest}")
    return shown


def _note_empty_search(pattern):
    count = _STATE["empty_searches"].get(pattern, 0) + 1
    _STATE["empty_searches"][pattern] = count
    if count >= _EMPTY_SEARCH_HINT_AFTER:
        print(
            f"[«{pattern}» не найден уже {count} раз{_resources_note()}. Имени, которого нет ни в "
            "проекте, ни в ресурсах, ещё нет: если задача его вводит, искать дальше не нужно]"
        )


def _module_name(relative):
    parts = relative[: -len(".py")].split("/")
    if "src" in parts[:-1]:
        parts = parts[len(parts) - 1 - parts[::-1].index("src") + 1 :]
    elif parts[0] == "tests":
        parts = parts[1:]
    return ".".join(part for part in parts if part != "__init__")


def _import_origin(node, package):
    if not node.level:
        return node.module
    parts = package.split(".") if package else []
    if node.level - 1 > len(parts):
        return None
    base = parts[: len(parts) - (node.level - 1)]
    return ".".join([*base, node.module] if node.module else base)


def _import_origins(node, package):
    if isinstance(node, ast.Import):
        return [alias.name for alias in node.names]
    origin = _import_origin(node, package)
    if origin is None:
        return []
    return [origin, *(f"{origin}.{alias.name}" for alias in node.names if alias.name != "*")]


def _imported_names(node, package):
    if isinstance(node, ast.Import):
        return {alias.asname or alias.name: alias.name for alias in node.names}
    found = {}
    if not isinstance(node, ast.ImportFrom):
        return found
    origin = _import_origin(node, package)
    if origin is None:
        return found
    for alias in node.names:
        if alias.name != "*":
            found[alias.asname or alias.name] = ".".join(filter(None, (origin, alias.name)))
    return found


def _file_graph(relative, source):
    module = _module_name(relative)
    package = module if relative.endswith("__init__.py") else module.rpartition(".")[0]
    graph = {
        "module": module,
        "source": source,
        "definitions": {},
        "imports": {},
        "calls": [],
        "names": [],
        "import_nodes": [],
    }

    def visit_call(call, owner):
        for part in ast.iter_child_nodes(call):
            if part is call.func and isinstance(call.func, ast.Call):
                continue
            visit(part, owner)

    def visit(node, owner):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qualified = f"{owner}.{child.name}" if owner else f"{module}.{child.name}"
                graph["definitions"][qualified] = child
                visit(child, qualified)
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                graph["imports"].update(_imported_names(child, package))
                graph["import_nodes"].append((child, _import_origins(child, package)))
            elif isinstance(child, ast.Call):
                graph["calls"].append((child, owner or module))
                visit_call(child, owner)
            else:
                visit(child, owner)

    tree = ast.parse(source)
    visit(tree, "")
    graph["names"] = _name_nodes(tree, graph["calls"])
    return graph


def _name_nodes(tree, calls):
    called = {id(call.func) for call, _ in calls}
    return [
        (node, id(node) in called)
        for node in ast.walk(tree)
        if isinstance(node, (ast.Name, ast.Attribute))
    ]


_CLASS_SOURCE_CHARS = 4000
_CLASS_FIELDS_CHARS = 1200
_CLASS_METHODS_CHARS = 2000
_FIELD_LINE_CHARS = 160
_PARAMETERS_CHARS = 60
_GREP_ADDED_CHARS = 5000
_GREP_PLACES = 10
_GREP_LINE_CHARS = 200
_DEFINITION_NODES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_GRAPH_SKIPPED_DIRS = frozenset({"build", "dist", "__pycache__"})
_GRAPH_CACHE = {}


def _skipped_for_graph(relative):
    folders = relative.split("/")[:-1]
    return any(folder in _GRAPH_SKIPPED_DIRS or folder.startswith(".") for folder in folders)


def _cached_graph(relative, source):
    cached = _GRAPH_CACHE.get(relative)
    if cached is not None and cached[0] == source:
        return cached[1]
    graph = _file_graph(relative, source)
    _GRAPH_CACHE[relative] = (source, graph)
    return graph


def _python_files():
    for relative in _walk():
        if relative.endswith(".py") and not _skipped_for_graph(relative):
            yield relative


def _code_graph(needed=""):
    for relative in _python_files():
        try:
            text = _text(relative)
            if not re.search(needed, text):
                continue
            graph = _cached_graph(relative, text)
        except (EditError, OSError, SyntaxError, ValueError, RecursionError):
            continue
        yield relative, graph


def _word_of(name):
    return rf"\b{re.escape(name.rsplit('.', 1)[-1])}\b"


def _resolve_target(graph, target, owner):
    if isinstance(target, ast.Name):
        imported = graph["imports"].get(target.id)
        if imported:
            return imported
        own = f"{graph['module']}.{target.id}"
        return own if own in graph["definitions"] else target.id
    if isinstance(target, ast.Attribute) and isinstance(target.value, ast.Name):
        base = target.value.id
        if base in graph["imports"]:
            return f"{graph['imports'][base]}.{target.attr}"
        if base in ("self", "cls") and owner:
            enclosing = owner.rsplit(".", 1)[0] if "." in owner else graph["module"]
            for scope in (owner, enclosing):
                if f"{scope}.{target.attr}" in graph["definitions"]:
                    return f"{scope}.{target.attr}"
    return None


def _dotted_match(left, right):
    return left == right or left.endswith(f".{right}") or right.endswith(f".{left}")


def _target_matches(target, name):
    if target is None:
        return None
    if "." in target:
        return _dotted_match(target, name)
    if "." not in name:
        return target == name
    return None


def _same_name(qualified, name):
    return qualified == name or qualified.endswith(f".{name}")


def _cap_graph(lines):
    limit = _CONFIG["max_graph_lines"]
    if len(lines) <= limit:
        return lines
    return lines[: limit - 1] + [f"... показаны первые {limit - 1} строк из {len(lines)}"]


def definition(name):
    found = _found_definitions(name)
    if not found:
        return [f"не найдено: {name}"]
    capped = _cap_graph(_definition_places(found))
    if len(found) > 1:
        capped.append("уточни: несколько определений")
    return capped


def _definition_places(found):
    return sorted(f"{relative}:{node.lineno}: {qualified}" for relative, _, qualified, node in found)


def _found_definitions(name):
    return [
        (relative, graph, qualified, node)
        for relative, graph in _code_graph(rf"\b(?:def|class)[\s\\]+{_word_of(name)}")
        for qualified, node in graph["definitions"].items()
        if _same_name(qualified, name)
    ]


def _definition_span(node):
    decorated_from = [decorator.lineno for decorator in getattr(node, "decorator_list", [])]
    return min([node.lineno, *decorated_from]), node.end_lineno


_SOURCE_LINE = re.compile(r"[^\r\n]*(?:\r\n|\r|\n)|[^\r\n]+")


def source(name, full=False):
    found = _found_definitions(name)
    if len(found) != 1:
        return "\n".join(definition(name))
    relative, graph, qualified, node = found[0]
    start, end = _definition_span(node)
    lines = _SOURCE_LINE.findall(graph["source"])
    text = "".join(lines[start - 1 : end]).rstrip("\r\n")
    if isinstance(node, ast.ClassDef) and len(text) > _CLASS_SOURCE_CHARS and not full:
        text = _class_summary(name, graph, qualified, node, lines, len(text))
    return f"{relative}:{start}-{end}\n{text}"


def _class_summary(name, graph, qualified, node, lines, size):
    start = _definition_span(node)[0]
    head = lines[start - 1 : _definition_span(node.body[0])[0] - 1]
    fields = [
        _first_line(lines[item.lineno - 1], item.end_lineno > item.lineno)
        for item in node.body
        if not isinstance(item, _DEFINITION_NODES)
    ]
    method = next(
        (item.name for item in node.body if isinstance(item, _DEFINITION_NODES[:2])), None
    )
    one_method = f"один метод — source({f'{name}.{method}'!r}), " if method else ""
    return "\n".join(
        [
            *_within([*(line.rstrip() for line in head), *fields], _CLASS_FIELDS_CHARS),
            *_within(_outline_lines(graph, qualified), _CLASS_METHODS_CHARS),
            f"[класс на {size} знаков показан кратко: {one_method}"
            f"весь код — source({name!r}, full=True)]",
        ]
    )


def _first_line(line, continues):
    text = line.rstrip()
    if len(text) > _FIELD_LINE_CHARS:
        return f"{text[:_FIELD_LINE_CHARS]} ..."
    return f"{text} ..." if continues else text


def _within(lines, limit):
    shown = []
    for line in lines:
        limit -= len(line) + 1
        if limit < 0:
            return [*shown, f"... ещё {len(lines) - len(shown)} строк"]
        shown.append(line)
    return shown


def _lines_inside_strings(tree):
    return {
        number
        for node in ast.walk(tree)
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and node.end_lineno > node.lineno
        for number in range(node.lineno + 1, node.end_lineno + 1)
    }


def _with_indent(new, indent):
    if not indent or new[:1].isspace():
        return new
    try:
        kept = _lines_inside_strings(ast.parse(new))
    except (SyntaxError, ValueError):
        kept = frozenset()
    return "".join(
        line if number in kept or not line.strip() else indent + line
        for number, line in enumerate(_SOURCE_LINE.findall(new), 1)
    )


def _definitions_in(owner):
    body = getattr(owner, "body", None)
    return [item for item in body if isinstance(item, _DEFINITION_NODES)] if isinstance(body, list) else []


def _definitions_beside(source, node):
    for owner in ast.walk(ast.parse(source)):
        around = _definitions_in(owner)
        if any(item.lineno == node.lineno for item in around):
            return {item.name for item in around if item.lineno != node.lineno}
    return set()


def _defined_names(text):
    try:
        tree = ast.parse(f"if True:\n{text}" if text[:1].isspace() else text)
    except (SyntaxError, ValueError):
        return set()
    return {item.name for item in _definitions_in(tree.body[0] if text[:1].isspace() else tree)}


def _check_not_repeated(relative, before, node, texts):
    added = set().union(*map(_defined_names, texts)) - {node.name}
    repeated = sorted(added & _definitions_beside(before, node))
    if repeated:
        raise EditError(
            f"рядом с {node.name} в {relative} уже есть {', '.join(repeated)}: правка не применена; "
            "каждое определение меняй своим replace_source()"
        )


def replace_source(name, *new):
    if not new or not all(isinstance(text, str) and text.strip() for text in new):
        raise EditError("new должен быть непустой строкой с кодом")
    texts = [text.strip("\r\n") for text in new]
    found = _found_definitions(name)
    if len(found) != 1:
        raise EditError("\n".join([*definition(name), "правка не применена"]))
    found_in, graph, _, node = found[0]
    relative = _writable(found_in)
    before = graph["source"]
    start, end = _definition_span(node)
    _check_not_repeated(relative, before, node, texts)
    lines = _SOURCE_LINE.findall(before)
    old_first, old_last = lines[start - 1], lines[end - 1]
    indent = old_first[: len(old_first) - len(old_first.lstrip())]
    ending = old_last[len(old_last.rstrip("\r\n")) :]
    between = "\n\n" if indent else "\n\n\n"
    body = between.join(_with_indent(text, indent) for text in texts) + ending
    after = "".join([*lines[: start - 1], body, *lines[end:]])
    try:
        ast.parse(after)
    except (SyntaxError, ValueError) as error:
        raise EditError(f"{relative} после замены не разбирается: {error}; правка не применена") from None
    _check_comments(relative, before, after)
    _store(relative, after.encode())


def outline(path):
    relative = _relative(path)
    try:
        graph = _file_graph(relative, _text(relative))
    except (SyntaxError, ValueError) as error:
        raise EditError(f"{relative} не разбирается как Python: {error}") from None
    return _Lines(_cap_graph(_outline_lines(graph, graph["module"])))


class _Lines(list):
    def __str__(self):
        return "\n".join(self) or "[]"

    def __getitem__(self, key):
        found = super().__getitem__(key)
        return _Lines(found) if isinstance(key, slice) else found


def _outline_lines(graph, owner):
    prefix = f"{owner}."
    rows = sorted(
        (*_definition_span(node), qualified[len(prefix) :], node)
        for qualified, node in graph["definitions"].items()
        if qualified.startswith(prefix)
    )
    return [
        f"{start}-{end}: {'  ' * inner.count('.')}{_signature(node)}"
        for start, end, inner, node in rows
    ]


def _signature(node):
    if isinstance(node, ast.ClassDef):
        return f"class {node.name}"
    names = _parameter_names(node.args)
    shown = ", ".join(names)
    while len(shown) > _PARAMETERS_CHARS:
        names.pop()
        shown = ", ".join([*names, "..."])
    return f"{node.name}({shown})"


def _parameter_names(arguments):
    names = [item.arg for item in arguments.posonlyargs]
    if names:
        names.append("/")
    names += [item.arg for item in arguments.args]
    if arguments.vararg:
        names.append(f"*{arguments.vararg.arg}")
    elif arguments.kwonlyargs:
        names.append("*")
    names += [item.arg for item in arguments.kwonlyargs]
    if arguments.kwarg:
        names.append(f"**{arguments.kwarg.arg}")
    return names


CALLERS_INCOMPLETE = (
    "вызовов в этом репо не найдено; другие репо и динамические вызовы не проверены"
)


def _source_text(graph, node):
    return ast.get_source_segment(graph["source"], node) or ast.unparse(node)


def _named_tail(node, name):
    last = node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", None)
    return last == name.rsplit(".", 1)[-1]


def _caller_lines(relative, graph, name):
    exact, settled = [], set()
    for call, owner in graph["calls"]:
        matches = _target_matches(_resolve_target(graph, call.func, owner), name)
        if matches is None:
            continue
        settled.add(id(call.func))
        if matches:
            exact.append(f"{relative}:{call.lineno}: {owner}")
    marked = []
    for node, called in graph["names"]:
        if id(node) in settled or not _named_tail(node, name):
            continue
        if not called and _target_matches(_resolve_target(graph, node, None), name) is False:
            continue
        label = "possible" if called else "reference"
        marked.append(f"{relative}:{node.lineno}: {_source_text(graph, node)} ({label})")
    return exact + marked


def _callers_several_definitions(name):
    return (
        f"уточни: несколько определений {name}, строки выше смешивают их вызовы; "
        "передай имя с модулем, например пакет.модуль.имя"
    )


def callers(name):
    found, definitions = [], 0
    for relative, graph in _code_graph(_word_of(name)):
        definitions += sum(1 for qualified in graph["definitions"] if _same_name(qualified, name))
        found.extend(_caller_lines(relative, graph, name))
    lines = _cap_graph(sorted(found)) if found else [CALLERS_INCOMPLETE]
    if definitions > 1:
        lines.append(_callers_several_definitions(name))
    return lines


IMPORTERS_NONE = "импортов {name} в этом репо не найдено; другие репо и importlib не проверены"


def _imports_name(origin, name):
    return f".{name}." in f".{origin}."


def importers(module):
    found = [
        f"{relative}:{node.lineno}: {_source_text(graph, node)}"
        for relative, graph in _code_graph()
        if not _dotted_match(graph["module"], module)
        for node, origins in graph["import_nodes"]
        if any(_imports_name(origin, module) for origin in origins)
    ]
    if not found:
        return [IMPORTERS_NONE.format(name=module)]
    return _cap_graph(sorted(found))


def imports(module):
    found = [
        f"{relative}:{node.lineno}: {_source_text(graph, node)}"
        for relative, graph in _code_graph()
        if relative == module or _dotted_match(graph["module"], module)
        for node, _ in sorted(graph["import_nodes"], key=lambda pair: pair[0].lineno)
    ]
    return _cap_graph(found) if found else [f"не найдено: {module}"]


def callees(name):
    found, unresolved = [], 0
    for relative, graph in _code_graph():
        own = [qualified for qualified in graph["definitions"] if _same_name(qualified, name)]
        if not own:
            continue
        for call, owner in graph["calls"]:
            if owner not in own and not any(owner.startswith(f"{part}.") for part in own):
                continue
            target = _resolve_target(graph, call.func, owner)
            if target is None:
                unresolved += 1
            else:
                found.append(f"{relative}:{call.lineno}: {target}")
    if unresolved:
        found.append(f"... {unresolved} нераспозванных вызовов")
    return _cap_graph(sorted(found))


def _draft_stats():
    found = {}
    for prefix in _CONFIG["write_prefixes"]:
        top = prefix if prefix.endswith("/") else os.path.dirname(prefix)
        if top and not os.path.isdir(top):
            continue
        for root, dirs, files in os.walk(top or "."):
            dirs[:] = [d for d in dirs if d not in _IGNORED]
            for name in files:
                relative = os.path.relpath(os.path.join(root, name), ".").replace(os.sep, "/")
                if not relative.startswith(prefix):
                    continue
                try:
                    info = os.stat(relative)
                except OSError:
                    continue
                found[relative] = (info.st_size, info.st_mtime_ns)
    return found


def _draft_digest(relative):
    try:
        with _real_open(relative, "rb") as handle:
            data = handle.read()
    except OSError:
        return None, None
    return data, hashlib.sha256(data).hexdigest()


def _draft_snapshot():
    return {
        relative: (stat, _draft_digest(relative)[1]) for relative, stat in _draft_stats().items()
    }


def _catch_up_drafts():
    seen = _STATE["draft_seen"]
    now = {}
    for relative, stat in _draft_stats().items():
        previous = seen.get(relative)
        if previous and previous[0] == stat:
            now[relative] = previous
            continue
        data, digest = _draft_digest(relative)
        if data is None:
            continue
        now[relative] = (stat, digest)
        if previous is None and not data:
            continue
        _account(relative, data, previous is None or previous[1] != digest)
    _STATE["draft_seen"] = now


def _draft_where():
    return ", ".join(_CONFIG["write_prefixes"])


def _draft_denial(limit):
    where = _draft_where()
    draft_path = _CONFIG.get("draft_path")
    if _CONFIG.get("draft_needs_tests", False):
        next_step = f'write("{draft_path}", ...)' if draft_path else "запиши новый тест в tests/"
        return (
            f"Чтение не выполнено. В tests/ нет нового теста, а чтений до черновика {limit}.\n"
            f"Лимит сбрасывается, когда в tests/ появляется новая функция test_. "
            f"Следующий шаг: {next_step}."
        )
    next_step = f'write("{draft_path}", ...)' if draft_path else f"запиши файл в {where}"
    return (
        f"Чтение не выполнено. В {where} нет черновика, а чтений до черновика {limit}.\n"
        f"Лимит сбрасывается при записи файла в {where}. Следующий шаг: {next_step}."
    )


def _reads_left_note(reads_before):
    limit = _CONFIG.get("draft_after_reads", 0)
    left = limit - _STATE["reads"]
    if not limit or _STATE["drafted"] or _STATE["reads"] == reads_before or left > limit // 2:
        return None
    if _CONFIG.get("draft_needs_tests", False):
        draft = "новой функции test_ в tests/"
    else:
        draft = f"файла в {_draft_where()}"
    if left > 0:
        return f"[чтений до записи {draft} осталось: {left}; потом чтение закроется до этой записи]"
    return f"[чтения закрыты до записи {draft}; следующий блок начни с неё]"


def _over_limit_note():
    if not _STATE["over_limit"]:
        return None
    _STATE["over_limit"] = False
    limit = _CONFIG.get("draft_after_reads", 0)
    if _CONFIG.get("draft_needs_tests", False):
        reset = ", когда в tests/ появляется новая функция test_"
        what = "без нового теста"
    else:
        reset = f" при записи файла в {_draft_where()}"
        what = f"без правки {_draft_where()}"
    return (
        f"[лимит чтений превышен: {_STATE['reads']} чтений подряд {what}, лимит {limit}; "
        f"чтения выполнены, с {limit * _HARD_READ_LIMIT_FACTOR}-го закрываются, кроме своих "
        f"файлов. Следующий шаг: {_next_step()}. Лимит сбрасывается{reset} или run_tests().]"
    )


def _next_step():
    if _CONFIG.get("draft_needs_tests", False):
        return (
            "запусти run_tests() своих тестов; если красные только от отсутствующего кода "
            "или нового поведения — finish()"
        )
    if any(prefix.startswith("plans/") for prefix in _CONFIG["write_prefixes"]):
        return "допиши план в plans/ или вызови finish(), если план готов"
    return "правь свои файлы и запусти run_tests()"


def _own_path(path):
    if not isinstance(path, (str, os.PathLike)):
        return False
    relative = _relative(path)
    return relative in _STATE["owned_test_files"] or any(
        relative.startswith(prefix) for prefix in _CONFIG["write_prefixes"]
    )


def _own_read(name, args, kwargs):
    if name in ("read", "read_numbered"):
        return _own_path(args[0] if args else kwargs.get("path"))
    if name == "read_many":
        paths = args[0] if args else kwargs.get("paths")
        return isinstance(paths, (list, tuple)) and all(_own_path(path) for path in paths)
    return False


def _hard_limit_denial(limit):
    return (
        f"Чтение не выполнено: {_STATE['reads']} чтений подряд, лимит {limit}. Дальше читаются "
        f"только свои файлы ({_draft_where()}). Следующий шаг: {_next_step()}. "
        "Лимит сбрасывается правкой своего файла или run_tests()."
    )


def _is_empty_search(name, result):
    if name in ("ls", "glob"):
        return not result
    if name == "grep":
        return not result
    return False


def _is_free_read(function_name, args, kwargs):
    if function_name not in ("read", "read_numbered", "read_many"):
        return False
    free_reads = _CONFIG.get("free_reads", [])
    if not free_reads:
        return False
    if function_name in ("read", "read_numbered"):
        path = args[0] if args else kwargs.get("path")
        return isinstance(path, str) and path in free_reads
    if function_name == "read_many":
        paths = args[0] if args else kwargs.get("paths")
        return isinstance(paths, (list, tuple)) and all(p in free_reads for p in paths)
    return False


def _gated(function):
    def wrapper(*args, **kwargs):
        limit = _CONFIG.get("draft_after_reads", 0)
        if not limit or _STATE["depth"]:
            return function(*args, **kwargs)
        if _is_free_read(function.__name__, args, kwargs):
            return function(*args, **kwargs)
        _catch_up_drafts()
        if _STATE["reads"] >= limit:
            if not _STATE["drafted"]:
                raise EditError(_draft_denial(limit))
            if _STATE["reads"] >= limit * _HARD_READ_LIMIT_FACTOR and not _own_read(
                function.__name__, args, kwargs
            ):
                raise EditError(_hard_limit_denial(limit))
            _STATE["over_limit"] = True
        _STATE["depth"] += 1
        try:
            result = function(*args, **kwargs)
            if not _is_empty_search(function.__name__, result):
                _STATE["reads"] += 1
            return result
        finally:
            _STATE["depth"] -= 1

    wrapper.__name__ = function.__name__
    wrapper.__doc__ = function.__doc__
    return wrapper


for _name in ("ls", "read", "read_numbered", "read_many", "glob", "grep"):
    globals()[_name] = _gated(globals()[_name])
glob.glob = glob
glob.iglob = lambda *args, **kwargs: iter(glob(*args, **kwargs))
_STATE["draft_seen"] = _draft_snapshot() if _CONFIG.get("draft_after_reads", 0) else {}


def _writable(path):
    if not isinstance(path, str) or not path.strip():
        raise EditError("путь должен быть непустой строкой")
    relative = _relative(path)
    reason = _violation(relative)
    if reason:
        raise EditError(reason)
    return relative


def _changed(relative, data):
    try:
        with _real_open(relative, "rb") as handle:
            return handle.read() != data
    except OSError:
        return True


def _count_test_funcs(path, data=None):
    try:
        if data is not None:
            text = data.decode()
        else:
            text = _text(path)
        tree = ast.parse(text, filename=path)
        count = 0
        for node in ast.walk(tree):
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                and node.name.startswith("test_")):
                count += 1
        return count
    except (SyntaxError, OSError, EditError, UnicodeDecodeError):
        return 0


def _account(relative, data, content_changed):
    needs_tests = _CONFIG.get("draft_needs_tests", False)
    file_name = os.path.basename(relative)
    is_test_file = "tests" in relative.split("/")[:-1] and (
        file_name.startswith("test_") and file_name.endswith(".py")
        or file_name.endswith("_test.py")
    )
    drafted_now = False
    if needs_tests and is_test_file:
        _STATE["owned_test_files"].add(relative)
        total = 0
        for f in _STATE["owned_test_files"]:
            if f == relative:
                total += _count_test_funcs(f, data)
            else:
                total += _count_test_funcs(f)
        if total > _STATE["max_test_funcs"]:
            _STATE["max_test_funcs"] = total
            _STATE["reads"] = 0
            drafted_now = True
    elif not needs_tests and content_changed:
        _STATE["reads"] = 0
        drafted_now = True
    if drafted_now:
        _STATE["drafted"] = True


def _store(relative, data):
    if data and not data.endswith(b"\n") and b"\0" not in data:
        crlf = b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
        data += b"\r\n" if crlf else b"\n"
    _backup(relative)
    changed = _changed(relative, data)
    _account(relative, data, changed)
    parent = os.path.dirname(relative)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with _real_open(relative, "wb") as handle:
        handle.write(data)
    if _CONFIG.get("draft_after_reads", 0) and relative.startswith(
        tuple(_CONFIG["write_prefixes"])
    ):
        info = os.stat(relative)
        stat = (info.st_size, info.st_mtime_ns)
        _STATE["draft_seen"][relative] = (stat, hashlib.sha256(data).hexdigest())
    _report_store(relative, changed)


def _report_store(relative, changed):
    is_plan = relative.startswith("plans/") and relative.endswith(".json")
    if not changed:
        tail = " Если план готов — вызови finish()." if is_plan else ""
        print(f"[файл {relative} не изменился: этот текст в нём уже записан.{tail}]")
    elif is_plan:
        print(f"[план {relative} сохранён. Если план готов — finish(): страж проверит его]")


def _check_comments(relative, before, after):
    if not relative.endswith(".py") or not relative.startswith(("src/", "tests/")):
        return
    reply = _call("check_comments", {"path": relative, "old": before, "new": after})
    notes = reply.get("value") if reply.get("ok") else None
    if isinstance(notes, list) and notes:
        raise EditError("\n".join(map(str, notes)) + "\n(правка не применена)")


def edit(path, old, new):
    relative = _writable(path)
    if not isinstance(old, str) or not isinstance(new, str):
        raise EditError("old и new должны быть строками")
    text = _text(relative)
    found = text.count(old)
    if not old or found != 1:
        where = ""
        if found > 1:
            lines = []
            position = text.find(old)
            while position != -1 and len(lines) < 5:
                lines.append(str(text.count("\n", 0, position) + 1))
                position = text.find(old, position + 1)
            where = f" (строки {', '.join(lines)})"
        raise EditError(
            f"фрагмент old найден {found} раз в {relative}{where}: правка не применена; "
            "edit() применяется, когда old встречается в файле ровно один раз"
        )
    updated = text.replace(old, new, 1)
    _check_comments(relative, text, updated)
    _store(relative, updated.encode())


def write(path, content):
    relative = _writable(path)
    if not isinstance(content, str):
        raise EditError("content должен быть строкой")
    if _CONFIG.get("write_new_only") and relative in _ORIGINAL and _text(relative):
        raise EditError(
            f"файл {relative} был до задания: write() только для новых файлов, "
            "меняй его через edit(path, old, new)"
        )
    try:
        previous = _text(relative)
    except EditError:
        previous = None
    _check_comments(relative, previous, content)
    _store(relative, content.encode())


''' + inspect.getsource(pytest_failures) + r'''


_PROGRESS = re.compile(r"^[.FEsxX]+(\s*\[\s*\d+%\])?\s*$")


def _is_pytest(argv):
    return argv[:1] == ["pytest"] or argv[1:3] == ["-m", "pytest"]


def _compact_flags(argv):
    flags = []
    if not any(arg.startswith("--tb") for arg in argv):
        flags.append("--tb=short")
    if not any(arg == "--quiet" or re.match(r"-q+$", arg) for arg in argv):
        flags.append("-q")
    if "no:cacheprovider" not in argv:
        flags += ["-p", "no:cacheprovider"]
    return flags


def _compact_pytest(text, code):
    lines = text.splitlines()
    if code == 0:
        filled = [line for line in lines if line.strip()]
        return filled[-1] if filled else ""
    return "\n".join(line for line in lines if not _PROGRESS.match(line))


def _run_process(argv, limit):
    compact = bool(_CONFIG.get("compact_tests")) and _is_pytest(argv)
    if compact:
        argv = [*argv, *_compact_flags(argv)]
    left = _CONFIG["budget"] - (time.monotonic() - _START)
    timeout = min(limit, left)
    if timeout < 1:
        return -1, "не хватает времени на выполнение скрипта"
    process = subprocess.Popen.__new__(subprocess.Popen)
    try:
        _real_popen_init(
            process,
            argv,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as error:
        return 127, f"{type(error).__name__}: {error}"
    try:
        output, _ = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
        process.communicate()
        return -1, f"[таймаут {timeout:g} с]"
    finally:
        _BASE.clear()
        _BASE.update({k: v for k, v in _stats().items() if k not in _BACKUPS})
    text = output.decode(errors="replace")
    if compact:
        text = _compact_pytest(text, process.returncode)
    return process.returncode, text


def _shown_result(argv, code, text):
    limit = _CONFIG["output_chars"]
    shorten = failure_report if code != 0 and _is_pytest(argv) else clip_tail
    return Result(code, shorten(text, limit))


def _execute(argv, limit):
    return _shown_result(argv, *_run_process(argv, limit))


def run(command):
    try:
        argv = shlex.split(command)
    except (ValueError, AttributeError) as error:
        return Result(2, f"команда не разобрана: {error}")
    if argv and argv[0] == "git":
        return Result(1, "git в песочнице нет: изменения показывает diff()")
    if not any(argv[: len(allowed)] == allowed for allowed in _CONFIG["allowed"]):
        listed = ", ".join(" ".join(allowed) for allowed in _CONFIG["allowed"])
        return Result(126, f"команда не разрешена; разрешены: {listed}")
    return _execute(argv, _CONFIG["command_timeout"])


def run_tests(paths):
    if not _CONFIG["test_argv"]:
        return Result(127, "команда тестов не задана")
    listed = [paths] if isinstance(paths, str) else list(paths)
    tokens = " ".join(listed).split()
    if not tokens:
        return Result(2, "paths обязателен: укажи свои тесты, весь набор проверит finish")
    if any(token.startswith("-") for token in tokens):
        return Result(2, "paths — только пути тестов, без флагов pytest")
    for token in tokens:
        if token.startswith("/") or ".." in token.split("/"):
            return Result(2, f"путь {token!r} недопустим: нужен относительный путь внутри проекта")
    if _STATE["drafted"]:
        _STATE["reads"] = 0
    argv = [*_CONFIG["test_argv"], *tokens]
    code, text = _run_process(argv, _CONFIG["test_timeout"])
    result = _shown_result(argv, code, text)
    notes = _call("comments", {}).get("value")
    if isinstance(notes, list) and notes:
        output = "\n".join(part for part in [result.output, *map(str, notes)] if part)
        result = Result(result.code or 1, output)
    failed = [
        [match.group(1), match.group(2)]
        for match in re.finditer(r"^FAILED (\S+?)::(?:\S+::)?([^\s\[]+)", text, re.M)
    ]
    if failed and _call("base_tests", {"failed": failed}).get("value") is True:
        result = Result(result.code, f"{result.output}\n{_BASE_TEST_NOTE}")
    if _CONFIG.get("expect_red") and not result.ok:
        red = _red_note(text)
        if red:
            result = Result(result.code, f"{result.output}\n{red}")
    _STATE["green"] = result.ok
    _STATE["tests"] = _test_counts(tokens, text)
    return result


_RED_LINE = re.compile(r"^(?:FAILED|ERROR) \S+(?: - (.*))?$", re.M)
_MISSING_CODE = ("ModuleNotFoundError", "ImportError", "AttributeError", "NotImplementedError")
_TEST_FAULTS = ("NameError", "SyntaxError", "IndentationError", "fixture '")


def _red_kind(reason):
    if any(mark in reason for mark in _TEST_FAULTS):
        return "test"
    if reason.startswith(_MISSING_CODE):
        return "missing"
    return "behaviour"


def _red_note(output):
    kinds = {"missing": 0, "behaviour": 0, "test": 0}
    for reason in _RED_LINE.findall(output):
        kinds[_red_kind(reason)] += 1
    if not any(kinds.values()):
        return None
    head = (
        f"[красные: {kinds['missing']} — нет нового кода (ImportError/AttributeError), "
        f"{kinds['behaviour']} — assert или другая ошибка поведения, {kinds['test']} — ошибка "
        "в самом тесте (NameError/SyntaxError/фикстура)."
    )
    if kinds["test"]:
        return head + " Почини ошибки в самом тесте; остальные красные для тестера — норма.]"
    return head + (
        " Для тестера это норма: тест красный от отсутствующего кода или нового поведения. "
        "Если тесты покрывают задачу — finish().]"
    )


_TEST_SUMMARY = re.compile(r"^[=\s]*((?:\d+ \w+, )*\d+ \w+) in [\d.]+s", re.M)


def _test_counts(tokens, output):
    found = _TEST_SUMMARY.findall(output)
    if not found:
        return None
    counts = {}
    for number, kind in re.findall(r"(\d+) (\w+)", found[-1]):
        counts[kind] = counts.get(kind, 0) + int(number)
    failed = counts.get("failed", 0) + counts.get("error", 0) + counts.get("errors", 0)
    return [" ".join(sorted(tokens)), failed, counts.get("passed", 0)]


def _section(label, result):
    if result.ok:
        filled = [line for line in result.output.splitlines() if line.strip()]
        return f"OK {label}: {filled[-1] if filled else 'ок'}"
    return f"FAIL {label}:\n{result.output}"


def check(paths=None):
    tests = [paths] if isinstance(paths, str) else list(paths or [])
    if not tests:
        tests = _call("changed_tests", {}).get("value") or []
    sections = []
    ok = True
    if tests and _CONFIG["test_argv"]:
        result = run_tests(tests)
        ok = ok and result.ok
        sections.append(_section("тесты " + " ".join(tests), result))
    for argv in _CONFIG.get("checks", []):
        result = _execute(argv, _CONFIG["command_timeout"])
        ok = ok and result.ok
        sections.append(_section(" ".join(argv), result))
    _STATE["green"] = ok
    if not sections:
        return Result(0, "нечего проверять: изменённых тестов и стражей нет")
    return Result(0 if ok else 1, "\n".join(sections))


def _differs_from_backup(relative):
    try:
        with _real_open(relative, "rb") as handle:
            return handle.read() != _BACKUPS[relative]
    except OSError:
        return _BACKUPS[relative] is not None


def _finalize():
    changed = set()
    for relative in _BACKUPS:
        if _differs_from_backup(relative):
            changed.add(relative)
    now = _stats()
    for relative in now.keys() | _BASE.keys():
        if relative not in _BACKUPS and now.get(relative) != _BASE.get(relative):
            changed.add(relative)
    notes = []
    for relative in sorted(changed):
        reason = _violation(relative)
        if reason is None:
            continue
        if relative in _BACKUPS:
            if _BACKUPS[relative] is None:
                os.remove(relative)
            else:
                with _real_open(relative, "wb") as handle:
                    handle.write(_BACKUPS[relative])
            notes.append(f"[правка отклонена, файл возвращён как был: {reason}]")
        else:
            notes.append(f"[правка недопустима, откатить не удалось: {reason}]")
    return notes
'''

_WORKER = r'''
def _show(value):
    if value in ("", [], {}):
        print(repr(value))
    elif isinstance(value, str):
        print(value)
    elif isinstance(value, list) and all(isinstance(item, str) for item in value):
        print("\n".join(value))
    elif isinstance(value, dict) and all(isinstance(item, str) for item in value.values()):
        print("\n".join(f"=== {key} ===\n{item}" for key, item in value.items()))
    else:
        print(repr(value))


_wire_in = os.fdopen(os.dup(0), "rb")
_wire_out = os.fdopen(os.dup(1), "wb")
_null = os.open(os.devnull, os.O_RDWR)
for _fd in (0, 1, 2):
    os.dup2(_null, _fd)
sys.stdin = io.StringIO("")
_KNOWN_MODULES = frozenset(sys.modules)
_real_import = builtins.__import__


def _import(name, globals=None, locals=None, fromlist=(), level=0):
    if name == "glob" and level == 0:
        return glob
    return _real_import(name, globals, locals, fromlist, level)


_namespace = {
    "__name__": "__main__",
    "__builtins__": {**vars(builtins), "__import__": _import},
    **{name: globals()[name] for name in _CONFIG["names"]},
}
_API = {name: _namespace[name] for name in _CONFIG["names"]}


def _restore_api():
    notes = []
    for name, original in _API.items():
        current = _namespace.get(name, original)
        if current is original:
            continue
        _namespace[name] = original
        if isinstance(current, types.ModuleType):
            notes.append(
                f"[note] import {name} shadowed the API function {name}; it is restored"
                f" - use the module as import {name} as {name}mod"
            )
        else:
            notes.append(
                f"[note] assigning {name} shadowed the API function {name}; it is restored"
                " - use another variable name"
            )
    return notes


def _stopped_note(last_line, error):
    at = error.__traceback__.tb_next
    if last_line is None or at is None:
        return ""
    stored = ", ".join(sorted(relative for relative in _BACKUPS if _differs_from_backup(relative)))
    parts = [f"правки до неё записаны: {stored}"] if stored else []
    if at.tb_lineno < last_line:
        parts.append("код после неё не выполнен")
    return f"[скрипт остановлен на строке {at.tb_lineno}: {'; '.join(parts)}]" if parts else ""


def _drop_project_modules():
    stale = [
        name
        for name, module in list(sys.modules.items())
        if name not in _KNOWN_MODULES
        and str(getattr(module, "__file__", None) or "").startswith(_ROOT + os.sep)
    ]
    for name in stale:
        del sys.modules[name]
    importlib.invalidate_caches()


def _run_one(code):
    global _START
    _START = time.monotonic()
    _BACKUPS.clear()
    _BASE.clear()
    _BASE.update(_stats())
    _STATE["green"] = None
    _STATE["tests"] = None
    _STATE["grep_shown"].clear()
    _STATE["grep_room"] = _GREP_ADDED_CHARS
    _drop_project_modules()
    reads_before = _STATE["reads"]
    buffer = io.StringIO()
    failed = False
    denial = None
    control = None
    last_line = None
    stopped = ""
    sys.stdout = buffer
    try:
        try:
            tree = ast.parse(code, _CONFIG["filename"])
            last = None
            last_line = tree.body[-1].lineno if tree.body else None
            if tree.body and isinstance(tree.body[-1], ast.Expr):
                last = ast.Expression(tree.body.pop().value)
            exec(compile(tree, _CONFIG["filename"], "exec"), _namespace)
            if last is not None:
                value = eval(compile(last, _CONFIG["filename"], "eval"), _namespace)
                if value is not None:
                    _show(value)
        except _Signal as signal_exit:
            control = {"tool": signal_exit.tool, "args": signal_exit.payload}
        except SystemExit as exit_request:
            failed = exit_request.code not in (None, 0)
        except EditError as error:
            denial = str(error)
            print(denial)
            stopped = _stopped_note(last_line, error)
        except StepRejected as error:
            print(f"StepRejected: {error}")
        except BaseException as error:
            failed = True
            traceback.print_exception(
                type(error), error, error.__traceback__.tb_next, file=sys.stdout
            )
            stopped = _stopped_note(last_line, error)
        if stopped:
            print(stopped)
        over = _over_limit_note()
        if over:
            print(over)
        reads_left = None if denial or control else _reads_left_note(reads_before)
        if reads_left:
            print(reads_left)
        for note in _restore_api():
            print(note)
        try:
            for note in _finalize():
                print(note)
        except Exception as error:
            print(f"[проверка путей записи не удалась: {error}]")
    finally:
        sys.stdout = sys.__stdout__
    return {
        "output": buffer.getvalue(),
        "failed": failed,
        "denial": denial,
        "control": control,
        "green": _STATE["green"],
        "tests": _STATE["tests"],
    }


def _send(payload):
    data = json.dumps(payload).encode()
    _wire_out.write(str(len(data)).encode() + b"\n" + data)
    _wire_out.flush()


while True:
    _head = _wire_in.readline()
    if not _head:
        break
    _request = json.loads(_wire_in.read(int(_head)).decode())
    _send(_run_one(_request["code"]))
'''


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
    denial: str | None = None
    tests: TestCounts | None = None


def _tests(payload: object) -> TestCounts | None:
    if not isinstance(payload, list) or len(payload) != 3:
        return None
    key, failed, passed = payload
    if not isinstance(key, str) or not isinstance(failed, int) or not isinstance(passed, int):
        return None
    return TestCounts(key, failed, passed)


def api_stubs(query: str = "", api: tuple[tuple[str, str, str], ...] = SCRIPT_API) -> str:
    needle = query.strip().lower()
    return "\n".join(
        f"{stub}  # {about}"
        for name, stub, about in api
        if needle in name.lower() or needle in about.lower()
    )


def api_functions(
    claude_read: bool = False,
    compact: bool = False,
    *,
    allow_ask_owner: bool = True,
) -> frozenset[str]:
    names = {name for name, stub, _ in SCRIPT_API if stub.startswith("def ")}
    if claude_read:
        names.add("todo")
    if compact:
        names.add("check")
    if not allow_ask_owner:
        names.discard(CONTROL_ASK_OWNER)
    return frozenset(names)


def worker_argv(config: dict[str, object], python: str = "python") -> list[str]:
    ask_denied = (
        ASK_OWNER_DENIED
        if config.get("expect_red")
        else ASK_OWNER_PROFILE_DENIED
        if not config.get("allow_ask_owner", True)
        else ""
    )
    full = {
        **config,
        "ignored": sorted(IGNORED_DIRS),
        "forbidden": PROCESS_FORBIDDEN,
        "host_closed": HOST_CLOSED,
        "max_bytes": SCRIPT_GREP_MAX_FILE_BYTES,
        "max_matches": SCRIPT_GREP_MAX_MATCHES,
        "max_graph_lines": SCRIPT_CODE_GRAPH_MAX_LINES,
        "ask_denied": ask_denied,
        "order_test_denied": "" if config.get("allow_order_test", True) else ORDER_TEST_DENIED,
        "base_test_note": BASE_TEST_NOTE_RED if config.get("expect_red") else "",
        "names": [name for name, _, _ in SCRIPT_API]
        + ["Result", "EditError"]
        + (["todo"] if config.get("claude_read") else [])
        + (["check"] if config.get("compact_tests") else []),
        "filename": SCRIPT_FILENAME,
    }
    source = f"_CONFIG = json.loads({json.dumps(full)!r})\n"
    return [python, "-I", "-c", f"import json\n{source}{PROLOGUE}\n{_WORKER}"]


def request_payload(code: str) -> bytes:
    return json.dumps({"code": code}).encode()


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
    denial = payload.get("denial")
    return ScriptRun(
        payload["output"].rstrip(),
        bool(payload.get("failed", True)),
        _control(payload.get("control")),
        green if isinstance(green, bool) else None,
        denial if isinstance(denial, str) and denial else None,
        _tests(payload.get("tests")),
    )
