from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from sa_home_devlab.hygiene.checker import (
    DEFAULT_MAX_WHY,
    DEFAULT_MAX_WHY_LEN,
    DEFAULT_ROOTS,
    ENV_FORBID_REGEX,
    check_paths,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m sa_home_devlab.hygiene")
    parser.add_argument("paths", nargs="*", help="файлы или каталоги для проверки")
    parser.add_argument("--public", action="store_true", help="включить публичную проверку и env regex")
    parser.add_argument(
        "--forbid-regex",
        action="append",
        default=[],
        help="дополнительное регулярное выражение запрещённых строк",
    )
    parser.add_argument(
        "--forbid-file",
        action="append",
        default=[],
        help="файл со списком регулярных выражений (по одному на строку)",
    )
    parser.add_argument("--forbid-hint", default="", help="подсказка при нарушении запрещённого слова")
    parser.add_argument("--max-why", type=int, default=DEFAULT_MAX_WHY)
    parser.add_argument("--max-why-len", type=int, default=DEFAULT_MAX_WHY_LEN)
    parser.add_argument("--exclude-part", action="append", default=[], help="исключить часть пути")
    parser.add_argument("--py-only", action="store_true", help="проверять только .py-файлы")
    parser.add_argument("--stats-json", action="store_true", help="вывести статистику JSON в stdout")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    roots = [Path(p) for p in args.paths] if args.paths else [Path(r) for r in DEFAULT_ROOTS if Path(r).exists()]
    report = check_paths(
        roots,
        public=args.public,
        forbid_regexes=args.forbid_regex,
        forbid_files=[Path(p) for p in args.forbid_file],
        env_regex=os.environ.get(ENV_FORBID_REGEX, ""),
        forbid_hint=args.forbid_hint,
        max_why=args.max_why,
        max_why_len=args.max_why_len,
        exclude_parts=args.exclude_part,
        py_only=args.py_only,
    )
    out = sys.stderr if args.stats_json else sys.stdout
    for finding in report.findings:
        print(finding.format(), file=out)
    if args.stats_json:
        print(json.dumps(report.to_stats_dict(), ensure_ascii=False, indent=2))
    return 1 if report.findings else 0
