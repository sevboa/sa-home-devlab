from __future__ import annotations

import argparse
import ast
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_LEGACY_FILE = Path(__file__).resolve().parent / "legacy_imports.toml"
PACKAGE_NAME = "sa_home_devlab"
CORE_PACKAGE = "sa_home_node"
INTERNAL_PACKAGES = frozenset({"hub", "executor", "agent", "models", "bot"})
FORBIDDEN_BY_PACKAGE: dict[str, frozenset[str]] = {
    "hub": frozenset({"executor", "agent", "models", "bot"}),
    "executor": frozenset({"hub", "models", "bot"}),
    "agent": frozenset({"hub", "executor", "models", "bot"}),
    "models": frozenset({"hub", "agent", "executor", "bot"}),
    "bot": frozenset({"hub", "executor", "agent", "models"}),
}
WIRE_ALLOWED = frozenset({f"{PACKAGE_NAME}.protocol"})


def _resolve_import_from(node: ast.ImportFrom, pkg_parts: tuple[str, ...]) -> list[str]:
    if node.level == 0:
        if not node.module:
            return []
        base_mod = node.module
    else:
        trim = node.level - 1
        if trim > len(pkg_parts):
            return []
        base_parts = (PACKAGE_NAME, *pkg_parts[: len(pkg_parts) - trim])
        base_mod = ".".join((*base_parts, node.module)) if node.module else ".".join(base_parts)
    parts = base_mod.split(".")
    if node.module is None and node.level > 0:
        return [f"{base_mod}.{alias.name}" for alias in node.names if alias.name != "*"]
    if parts[0] == PACKAGE_NAME and (
        len(parts) == 1 or (len(parts) == 2 and parts[1] in INTERNAL_PACKAGES)
    ):
        expanded = [f"{base_mod}.{alias.name}" for alias in node.names if alias.name != "*"]
        return expanded or [base_mod]
    return [base_mod]


def imported_modules(source: str, rel_path: Path) -> list[tuple[int, str]]:
    pkg_parts = rel_path.with_suffix("").parts[:-1]
    modules: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.extend((node.lineno, alias.name) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            for module in _resolve_import_from(node, pkg_parts):
                modules.append((node.lineno, module))
    return modules


def load_known_exceptions(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    entries = tomllib.loads(path.read_text(encoding="utf-8")).get("known", [])
    return {(entry["source"], entry["target"]) for entry in entries}


def _target_key(module: str) -> str:
    parts = module.split(".")
    if parts[0] == PACKAGE_NAME and len(parts) >= 2:
        return ".".join(parts[1:3])
    return module


def _is_forbidden_edge(rel_path: Path, module: str) -> bool:
    rel_posix = rel_path.as_posix()
    parts = rel_path.with_suffix("").parts
    is_root = len(parts) == 1
    owner = parts[0]
    target_parts = module.split(".")
    is_self_pkg = target_parts[0] == PACKAGE_NAME
    is_core = target_parts[0] == CORE_PACKAGE

    if rel_posix == "protocol.py":
        return is_self_pkg or is_core
    if rel_posix == "wire.py":
        if is_self_pkg and module in WIRE_ALLOWED:
            return False
        return is_self_pkg or is_core
    if not is_self_pkg or len(target_parts) < 2:
        return False
    target_top = target_parts[1]
    if target_top not in INTERNAL_PACKAGES:
        return False
    if rel_posix == "__init__.py":
        return not (len(target_parts) == 3 and target_parts[2] == "app")
    if is_root:
        return True
    if owner in FORBIDDEN_BY_PACKAGE:
        return target_top in FORBIDDEN_BY_PACKAGE[owner]
    return True


def check_repository(root: Path, legacy_path: Path) -> tuple[list[str], list[tuple[str, str]]]:
    known = load_known_exceptions(legacy_path)
    src_pkg = root / "src" / PACKAGE_NAME
    violations: list[str] = []
    seen_known: set[tuple[str, str]] = set()
    for source_file in sorted(src_pkg.rglob("*.py")):
        rel_path = source_file.relative_to(src_pkg)
        rel_posix = rel_path.as_posix()
        for line, module in imported_modules(source_file.read_text(encoding="utf-8"), rel_path):
            if not _is_forbidden_edge(rel_path, module):
                continue
            key = (rel_posix, _target_key(module))
            if key in known:
                seen_known.add(key)
            else:
                violations.append(f"{rel_posix}:{line}: запрещённый импорт {key[1]}")
    stale = sorted(known - seen_known)
    return violations, stale


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=REPOSITORY_ROOT)
    parser.add_argument("--legacy", type=Path, default=DEFAULT_LEGACY_FILE)
    parser.add_argument("--stale", choices=("warn", "error"), default="error")
    args = parser.parse_args(argv)
    violations, stale = check_repository(args.root, args.legacy)
    if violations:
        print("\n".join(violations))
        print(f"Найдено новых нарушений границ импорта: {len(violations)}")
    if stale:
        label = "ПРЕДУПРЕЖДЕНИЕ" if args.stale == "warn" else "ОШИБКА"
        for source, target in stale:
            print(f"{label}: устаревшая запись в {args.legacy.name}: {source} -> {target}")
    if violations:
        return 1
    if stale and args.stale == "error":
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
