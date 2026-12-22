from __future__ import annotations

import ast
import io
import re
import tokenize
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

DEFAULT_ROOTS = ("src", "tests", "docs")
DEFAULT_TEXT_EXTS = frozenset({".py", ".md", ".json", ".ndjson", ".toml", ".txt"})
DEFAULT_MAX_WHY = 5
DEFAULT_MAX_WHY_LEN = 100
ENV_FORBID_REGEX = "SA_HOME_HYGIENE_FORBID_REGEX"
HIDDEN_DIRS = frozenset({".git", "__pycache__", ".venv", ".pytest_cache", ".ruff_cache", ".mypy_cache"})
PRAGMA_RE = re.compile(r"^#\s*(?:noqa\b|type:|pragma\b|fmt:|ruff:)")
WHY_RE = re.compile(r"^#\s*(WHY|INVARIANT):(.*)$")
CGNAT_RE = re.compile(r"(?<![\d.])100\.(?!64\.0\.\d(?!\d))\d{1,3}\.\d{1,3}")


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    code: str
    message: str

    def format(self) -> str:
        return f"{self.path}:{self.line}: {self.message}"


@dataclass
class FileStats:
    why: int = 0
    invariant: int = 0


@dataclass
class HygieneReport:
    files_checked: int
    py_files_checked: int
    findings: list[Finding]
    by_file: dict[str, FileStats]

    def to_stats_dict(self) -> dict[str, Any]:
        why_total = sum(stat.why for stat in self.by_file.values())
        invariant_total = sum(stat.invariant for stat in self.by_file.values())
        by_file_dict = {
            path: {"why": stat.why, "invariant": stat.invariant}
            for path, stat in sorted(self.by_file.items())
            if stat.why or stat.invariant
        }
        return {
            "files_checked": self.files_checked,
            "py_files_checked": self.py_files_checked,
            "why": why_total,
            "invariant": invariant_total,
            "total_annotated": why_total + invariant_total,
            "by_file": by_file_dict,
            "error_count": len(self.findings),
        }


def should_check_path(
    path: str,
    *,
    has_patterns: bool,
    py_only: bool = False,
    text_exts: Collection[str] = DEFAULT_TEXT_EXTS,
    exclude_parts: Collection[str] = (),
) -> bool:
    pure = PurePosixPath(path.replace("\\", "/"))
    exclude = set(exclude_parts)
    if any(part in HIDDEN_DIRS or part in exclude for part in pure.parts):
        return False
    suffix = pure.suffix
    if suffix == ".py":
        return True
    if not has_patterns or py_only:
        return False
    return suffix in text_exts


def check_python_source(
    source: str,
    path: str = "<string>",
    *,
    max_why: int = DEFAULT_MAX_WHY,
    max_why_len: int = DEFAULT_MAX_WHY_LEN,
) -> tuple[list[Finding], FileStats]:
    findings: list[Finding] = []
    stats = FileStats()
    try:
        tree = ast.parse(source)
    except SyntaxError as exc:
        findings.append(Finding(path, exc.lineno or 1, "syntax", f"синтаксическая ошибка: {exc.msg}"))
        return findings, stats
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if ast.get_docstring(node, clean=False) is not None:
                name = getattr(node, "name", "<module>")
                lineno = node.body[0].lineno if node.body else getattr(node, "lineno", 1)
                findings.append(Finding(path, lineno, "docstring", f"докстринг {name}"))
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except tokenize.TokenError as exc:
        pos = exc.args[1] if len(exc.args) > 1 else None
        lineno = pos[0] if isinstance(pos, tuple) and pos and isinstance(pos[0], int) else 1
        detail = exc.args[0] if exc.args else exc
        findings.append(Finding(path, lineno, "syntax", f"ошибка разбора: {detail}"))
        findings.sort(key=lambda item: (item.line, item.code, item.message))
        return findings, stats
    for token in tokens:
        if token.type != tokenize.COMMENT:
            continue
        text = token.string
        lineno = token.start[0]
        if PRAGMA_RE.match(text):
            continue
        match = WHY_RE.match(text)
        if match is None:
            findings.append(Finding(path, lineno, "comment", f"комментарий: {text}"))
            continue
        tag, body = match.group(1), match.group(2)
        if not body.strip():
            findings.append(Finding(path, lineno, "empty_why", "пустой # WHY:/# INVARIANT:"))
            continue
        if tag == "WHY":
            stats.why += 1
        else:
            stats.invariant += 1
        if len(text) > max_why_len:
            findings.append(
                Finding(
                    path,
                    lineno,
                    "why_too_long",
                    f"комментарий длиннее {max_why_len} символов ({len(text)})",
                )
            )
    total = stats.why + stats.invariant
    if total > max_why:
        findings.append(
            Finding(
                path,
                1,
                "too_many_why",
                f"слишком много # WHY:/# INVARIANT: ({total} > {max_why})",
            )
        )
    findings.sort(key=lambda item: (item.line, item.code, item.message))
    return findings, stats


def check_forbidden_text(
    source: str,
    path: str,
    patterns: Sequence[re.Pattern[str]],
    hint: str = "",
) -> list[Finding]:
    findings: list[Finding] = []
    suffix = f" — {hint}" if hint else ""
    for lineno, line in enumerate(source.splitlines(), 1):
        for pattern in patterns:
            match = pattern.search(line)
            if match is not None:
                findings.append(
                    Finding(
                        path,
                        lineno,
                        "forbidden",
                        f"запрещённое слово «{match.group(0)}»{suffix}",
                    )
                )
                break
    return findings


def check_text(
    source: str,
    path: str,
    *,
    patterns: Sequence[re.Pattern[str]] = (),
    forbid_hint: str = "",
    max_why: int = DEFAULT_MAX_WHY,
    max_why_len: int = DEFAULT_MAX_WHY_LEN,
    py_only: bool = False,
    text_exts: Collection[str] = DEFAULT_TEXT_EXTS,
    exclude_parts: Collection[str] = (),
) -> tuple[list[Finding], FileStats | None]:
    if not should_check_path(
        path,
        has_patterns=bool(patterns),
        py_only=py_only,
        text_exts=text_exts,
        exclude_parts=exclude_parts,
    ):
        return [], None
    suffix = PurePosixPath(path.replace("\\", "/")).suffix
    allowed_exts = {".py"} if py_only else set(text_exts)
    findings: list[Finding] = []
    stats: FileStats | None = None
    if suffix == ".py":
        py_findings, stats = check_python_source(
            source,
            path,
            max_why=max_why,
            max_why_len=max_why_len,
        )
        findings.extend(py_findings)
    if patterns and suffix in allowed_exts:
        findings.extend(check_forbidden_text(source, path, patterns, forbid_hint))
    findings.sort(key=lambda item: (item.line, item.code, item.message))
    return findings, stats


def check_bytes(
    data: bytes,
    path: str,
    *,
    patterns: Sequence[re.Pattern[str]] = (),
    forbid_hint: str = "",
    max_why: int = DEFAULT_MAX_WHY,
    max_why_len: int = DEFAULT_MAX_WHY_LEN,
    py_only: bool = False,
    text_exts: Collection[str] = DEFAULT_TEXT_EXTS,
    exclude_parts: Collection[str] = (),
) -> tuple[list[Finding], FileStats | None]:
    if not should_check_path(
        path,
        has_patterns=bool(patterns),
        py_only=py_only,
        text_exts=text_exts,
        exclude_parts=exclude_parts,
    ):
        return [], None
    suffix = PurePosixPath(path.replace("\\", "/")).suffix
    try:
        source = data.decode("utf-8")
    except UnicodeDecodeError:
        if suffix == ".py":
            return [Finding(path, 1, "encoding", "файл не в кодировке UTF-8")], FileStats()
        source = data.decode("utf-8", errors="replace")
    return check_text(
        source,
        path,
        patterns=patterns,
        forbid_hint=forbid_hint,
        max_why=max_why,
        max_why_len=max_why_len,
        py_only=py_only,
        text_exts=text_exts,
        exclude_parts=exclude_parts,
    )


def diff_findings(
    current: Sequence[Finding],
    base: Sequence[Finding],
    *,
    current_stats: FileStats | None = None,
    base_stats: FileStats | None = None,
) -> tuple[list[Finding], int]:
    remaining = Counter((item.path, item.code, item.message) for item in base)
    base_too_many = {item.path for item in base if item.code == "too_many_why"}
    new_findings: list[Finding] = []
    excused = 0
    for item in current:
        if (
            item.code == "too_many_why"
            and item.path in base_too_many
            and current_stats is not None
            and base_stats is not None
            and (current_stats.why + current_stats.invariant)
            <= (base_stats.why + base_stats.invariant)
        ):
            excused += 1
            continue
        key = (item.path, item.code, item.message)
        if remaining[key] > 0:
            remaining[key] -= 1
            excused += 1
        else:
            new_findings.append(item)
    return new_findings, excused


def load_forbid_patterns(
    *,
    public: bool,
    regexes: Sequence[str],
    files: Sequence[Path],
    env_regex: str = "",
) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    if public:
        patterns.append(CGNAT_RE)
        if env_regex.strip():
            patterns.append(re.compile(env_regex, re.IGNORECASE))
    for raw in regexes:
        if raw.strip():
            patterns.append(re.compile(raw, re.IGNORECASE))
    for file_path in files:
        for line in file_path.read_text(encoding="utf-8").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                continue
            patterns.append(re.compile(stripped, re.IGNORECASE))
    return patterns


def _iter_target_files(roots: Sequence[Path], exclude_parts: Collection[str]) -> list[Path]:
    exclude = set(exclude_parts)
    seen: set[Path] = set()
    collected: list[Path] = []
    for root in roots:
        if root.is_file():
            resolved = root.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append(root)
            continue
        if not root.is_dir():
            continue
        for candidate in sorted(root.rglob("*")):
            if not candidate.is_file():
                continue
            rel = candidate.relative_to(root)
            if any(part in HIDDEN_DIRS or part in exclude for part in rel.parts):
                continue
            resolved = candidate.resolve()
            if resolved not in seen:
                seen.add(resolved)
                collected.append(candidate)
    return collected


def check_paths(
    roots: Sequence[Path],
    *,
    public: bool = False,
    forbid_regexes: Sequence[str] = (),
    forbid_files: Sequence[Path] = (),
    env_regex: str = "",
    forbid_hint: str = "",
    max_why: int = DEFAULT_MAX_WHY,
    max_why_len: int = DEFAULT_MAX_WHY_LEN,
    exclude_parts: Collection[str] = (),
    py_only: bool = False,
    text_exts: Collection[str] = DEFAULT_TEXT_EXTS,
) -> HygieneReport:
    patterns = load_forbid_patterns(
        public=public,
        regexes=forbid_regexes,
        files=forbid_files,
        env_regex=env_regex,
    )
    allowed_exts = {".py"} if py_only else set(text_exts)
    files_checked = 0
    py_files_checked = 0
    findings: list[Finding] = []
    by_file: dict[str, FileStats] = {}
    for target in _iter_target_files(roots, exclude_parts):
        suffix = target.suffix
        is_py = suffix == ".py"
        if not is_py and (not patterns or suffix not in allowed_exts):
            continue
        files_checked += 1
        display = target.as_posix()
        text = target.read_text(encoding="utf-8")
        if is_py:
            py_files_checked += 1
            py_findings, stats = check_python_source(
                text,
                display,
                max_why=max_why,
                max_why_len=max_why_len,
            )
            findings.extend(py_findings)
            by_file[display] = stats
        if patterns and suffix in allowed_exts:
            findings.extend(check_forbidden_text(text, display, patterns, forbid_hint))
    return HygieneReport(
        files_checked=files_checked,
        py_files_checked=py_files_checked,
        findings=findings,
        by_file=by_file,
    )
