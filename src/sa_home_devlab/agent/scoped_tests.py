from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from pathlib import PurePosixPath

from sa_home_devlab.agent.sandbox import Sandbox
from sa_home_devlab.agent.tools_exec import changed_test_files, is_test_file

DOCS_ROOT = "docs/"
TESTS_ROOT = "tests/"
PY_SUFFIX = ".py"
PACKAGE_INIT = ".__init__"
CONFTEST = "conftest.py"
FULL_RUN_FILES = (CONFTEST, "pyproject.toml", "pytest.ini", "setup.cfg")
GREP_NO_MATCH_EXIT = 1
SOURCE_ROOT_RE = re.compile(r"^(?:plugins/[^/]+/)?src/")
PLUGIN_TESTS_RE = re.compile(r"^plugins/[^/]+/tests/")
PLUGIN_CODE_RE = re.compile(r"^(plugins/[^/]+/)(?:src|tests)/")


def _is_test_path(path: str) -> bool:
    return is_test_file(PurePosixPath(path).name)


def _forces_full_run(path: str) -> bool:
    if PLUGIN_TESTS_RE.match(path):
        return False
    if PurePosixPath(path).name in FULL_RUN_FILES:
        return True
    if path.startswith(TESTS_ROOT):
        return not _is_test_path(path)
    return bool(SOURCE_ROOT_RE.match(path)) and not path.endswith(PY_SUFFIX)


def _source_module(path: str) -> str:
    dotted = SOURCE_ROOT_RE.sub("", path).removesuffix(PY_SUFFIX).replace("/", ".")
    return dotted.removesuffix(PACKAGE_INIT)


def _source_import_args(modules: Iterable[str]) -> list[str]:
    arguments = ["-F"]
    for module in modules:
        parent, _, _ = module.rpartition(".")
        arguments += ["-e", module]
        if parent:
            arguments += ["-e", f"from {parent} import"]
    return arguments


def _helper_name(helper: str) -> str:
    path = PurePosixPath(helper)
    return path.parent.name if path.name == "__init__.py" else path.stem


def _helper_import_args(helper: str) -> list[str]:
    name = re.escape(_helper_name(helper))
    one_line_import = rf"\b(?:from|import)\s[^\n]*\b{name}\b"
    bracketed_import = rf"\bimport\s*\([^)]*\b{name}\b"
    quoted_module = rf"[\"'](?:[\w.]*\.)?{name}[\"']"
    return ["-Pz", "-e", "|".join((one_line_import, bracketed_import, quoted_module))]


def _tests_root(path: str) -> str | None:
    if path.startswith(TESTS_ROOT):
        return TESTS_ROOT
    plugin_tests = PLUGIN_TESTS_RE.match(path)
    return plugin_tests.group() if plugin_tests else None


class _TestTree:
    def __init__(self, files: Sequence[str]) -> None:
        self._tests = [path for path in files if _is_test_path(path)]
        self._helper_names: dict[str, set[str]] = {}
        self._outer_conftests = []
        for path in files:
            root = _tests_root(path)
            if root is not None:
                names = self._helper_names.setdefault(root, set())
                if path.endswith(PY_SUFFIX) and not _is_test_path(path):
                    names.add(_helper_name(path))
            elif PurePosixPath(path).name == CONFTEST:
                self._outer_conftests.append(path)

    def tests_under(self, directory: str) -> set[str]:
        return {path for path in self._tests if path.startswith(directory)}

    def tests_served_by(self, conftest: str) -> set[str]:
        return self.tests_under(conftest.removesuffix(CONFTEST))

    def search_paths(self) -> list[str]:
        return [*(sorted(self._helper_names) or [TESTS_ROOT]), *self._outer_conftests]

    def search_paths_for_helper(self, helper: str) -> list[str]:
        if not PLUGIN_TESTS_RE.match(helper):
            return self.search_paths()
        name = _helper_name(helper)
        own_root = _tests_root(helper)
        shadowed = {
            root for root, names in self._helper_names.items() if root != own_root and name in names
        }
        return [path for path in self.search_paths() if path not in shadowed]


class _ImportSearch:
    def __init__(self, sandbox: Sandbox, tree: _TestTree, timeout_s: float) -> None:
        self._sandbox = sandbox
        self._tree = tree
        self._timeout_s = timeout_s

    async def _files_matching(self, arguments: list[str], paths: list[str]) -> set[str] | None:
        argv = ["grep", "-rl", "--include=*.py", *arguments, *paths]
        result = await self._sandbox.exec(argv, self._timeout_s)
        if result.exit_code == GREP_NO_MATCH_EXIT:
            return set()
        if not result.ok:
            return None
        return {line.strip() for line in result.output.splitlines() if line.strip()}

    async def dependent_tests(
        self, modules: list[str], changed_helpers: list[str]
    ) -> set[str] | None:
        importers = set(changed_helpers)
        if modules:
            found = await self._files_matching(
                _source_import_args(modules), self._tree.search_paths()
            )
            if found is None:
                return None
            importers |= found
        tests: set[str] = set()
        visited: set[str] = set()
        while importers:
            path = importers.pop()
            visited.add(path)
            if _is_test_path(path):
                tests.add(path)
                continue
            if PurePosixPath(path).name == CONFTEST:
                tests |= self._tree.tests_served_by(path)
            found = await self._files_matching(
                _helper_import_args(path), self._tree.search_paths_for_helper(path)
            )
            if found is None:
                return None
            importers |= found - visited
        return tests


async def select_scoped_tests(
    sandbox: Sandbox, digests: Mapping[str, str], excluded: set[str], timeout_s: float
) -> list[str] | None:
    changed = [path for path in digests if not path.startswith(DOCS_ROOT)]
    if any(_forces_full_run(path) for path in changed):
        return None
    changed_code = [
        path for path in changed if path.endswith(PY_SUFFIX) and not _is_test_path(path)
    ]
    shared = [path for path in changed if not _is_test_path(path)]
    tree = _TestTree(await sandbox.list_files())
    targets = set(changed_test_files(digests))
    for path in shared:
        plugin = PLUGIN_CODE_RE.match(path)
        if plugin:
            targets |= tree.tests_under(f"{plugin.group(1)}{TESTS_ROOT}")
    modules = [_source_module(path) for path in changed_code if SOURCE_ROOT_RE.match(path)]
    helpers = [path for path in changed_code if PLUGIN_TESTS_RE.match(path)]
    dependent = await _ImportSearch(sandbox, tree, timeout_s).dependent_tests(modules, helpers)
    if dependent is None:
        return None
    selected = sorted((targets | dependent) - excluded)
    return None if changed_code and not selected else selected
