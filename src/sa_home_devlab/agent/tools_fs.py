from __future__ import annotations

import re
from typing import Any

from sa_home_devlab.agent.paths import matches
from sa_home_devlab.agent.sandbox import Sandbox, safe_relative
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools_base import ToolError, argument

LOCKED_PATH_TEXT = (
    "путь {path} — тест-файл тестера, запись закрыта; её открывает отвечающий, когда "
    "возвращает задание с этим путём в unlock"
)


LIST_MAX_ENTRIES = 200
GREP_MAX_MATCHES = 50
GREP_MAX_FILE_BYTES = 200_000
GREP_LINE_CHARS = 200
NEWLINE_ADDED = "; в конец файла дописан перевод строки"


def _with_final_newline(data: bytes) -> bytes | None:
    if not data or data.endswith(b"\n") or b"\0" in data:
        return None
    try:
        data.decode()
    except UnicodeDecodeError:
        return None
    crlf = b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")
    return data + (b"\r\n" if crlf else b"\n")


class FileTools:
    def __init__(self, sandbox: Sandbox, spec: AgentSpec, read_lines: int) -> None:
        self._sandbox = sandbox
        self._spec = spec
        self._read_lines = read_lines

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
        data = await self._sandbox.read_bytes(path)
        if data is None:
            raise ToolError(f"файл {path} не найден")
        try:
            return data.decode()
        except UnicodeDecodeError as exc:
            raise ToolError(f"файл {path} не текстовый") from exc

    async def list_files(self, args: dict[str, Any]) -> str:
        prefix = argument(args, "prefix", str, "")
        files = [f for f in await self._sandbox.list_files() if f.startswith(prefix)]
        shown = files[:LIST_MAX_ENTRIES]
        tail = f"\n... ещё {len(files) - len(shown)}" if len(files) > len(shown) else ""
        return "\n".join(shown) + tail if shown else "файлов нет"

    async def read_file(self, args: dict[str, Any]) -> str:
        path = argument(args, "path", str)
        lines = (await self._read_text(path)).splitlines()
        start = max(1, argument(args, "start_line", int, 1))
        end = min(len(lines), argument(args, "end_line", int, start + self._read_lines - 1))
        end = min(end, start + self._read_lines - 1)
        if start > len(lines):
            raise ToolError(f"в файле {path} только {len(lines)} строк")
        body = "\n".join(f"{n}\t{lines[n - 1]}" for n in range(start, end + 1))
        return f"{path}, строки {start}-{end} из {len(lines)}\n{body}"

    async def grep(self, args: dict[str, Any]) -> str:
        try:
            pattern = re.compile(argument(args, "pattern", str))
        except re.error as exc:
            raise ToolError(f"регулярное выражение: {exc}") from exc
        prefix = argument(args, "path_prefix", str, "")
        matches: list[str] = []
        for path in await self._sandbox.list_files():
            if not path.startswith(prefix):
                continue
            data = await self._sandbox.read_bytes(path)
            if data is None or len(data) > GREP_MAX_FILE_BYTES:
                continue
            try:
                text = data.decode()
            except UnicodeDecodeError:
                continue
            for number, line in enumerate(text.splitlines(), 1):
                if pattern.search(line):
                    matches.append(f"{path}:{number}:{line[:GREP_LINE_CHARS]}")
                    if len(matches) >= GREP_MAX_MATCHES:
                        return "\n".join(matches) + f"\n... показаны первые {GREP_MAX_MATCHES}"
        return "\n".join(matches) if matches else "совпадений нет"

    async def edit_file(self, args: dict[str, Any]) -> str:
        path = self._check_writable(argument(args, "path", str))
        old = argument(args, "old", str)
        new = argument(args, "new", str)
        text = await self._read_text(path)
        found = text.count(old)
        if not old or found != 1:
            raise ToolError(
                f"фрагмент old найден {found} раз в {path}: нужно ровно один, добавь контекста"
            )
        data = text.replace(old, new, 1).encode()
        fixed = _with_final_newline(data)
        await self._sandbox.write_bytes(path, fixed or data)
        return f"правка {path}: заменён один фрагмент" + (NEWLINE_ADDED if fixed else "")

    async def write_file(self, args: dict[str, Any]) -> str:
        path = self._check_writable(argument(args, "path", str))
        content = argument(args, "content", str)
        data = content.encode()
        fixed = _with_final_newline(data)
        await self._sandbox.write_bytes(path, fixed or data)
        return f"записан {path}: {len(content)} симв." + (NEWLINE_ADDED if fixed else "")
