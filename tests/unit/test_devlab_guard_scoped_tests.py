from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from sa_home_devlab.agent.guard import FinishGuard
from sa_home_devlab.agent.sandbox import ExecResult, LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.config import DevlabConfig
from sa_home_devlab.executor.app import agent_limits
from sa_home_devlab.executor.spec import ProjectSpec

TEST_ARGV = ("python", "-m", "pytest", "-q")
IMPORTER = "tests/unit/test_app.py"
DEFAULT_GREP = ExecResult(0, IMPORTER + "\n")


class ScopedSandbox(LocalSandbox):
    def __init__(self, root, digests, grep: ExecResult | None = None):
        super().__init__(root)
        self._digests = digests
        self._grep = DEFAULT_GREP if grep is None else grep
        self.calls: list[list[str]] = []

    async def exec(self, argv, timeout_s):
        self.calls.append(list(argv))
        if argv[0] == "grep":
            return self._grep
        return ExecResult(0, "ok")

    async def changed_paths(self):
        return list(self._digests)

    async def changed_digests(self):
        return dict(self._digests)

    def pytest_calls(self):
        return [argv for argv in self.calls if "pytest" in argv]


async def run_guard(tmp_path, digests, **sandbox_kwargs):
    sandbox = ScopedSandbox(tmp_path, digests, **sandbox_kwargs)
    guard = FinishGuard(sandbox, AgentSpec(test_argv=TEST_ARGV, scoped_tests=True))
    assert await guard.verify_green() == []
    return sandbox


@pytest.mark.parametrize(
    ("digests", "expected"),
    [
        ({"src/pkg/app.py": "x"}, [*TEST_ARGV, IMPORTER]),
        ({"tests/unit/test_b.py": "x"}, [*TEST_ARGV, "tests/unit/test_b.py"]),
        ({"src/pkg/conftest.py": "x"}, list(TEST_ARGV)),
        ({"tests/unit/support/fakes.py": "x"}, list(TEST_ARGV)),
    ],
)
async def test_finish_runs_only_tests_of_changed_code(tmp_path, digests, expected):
    sandbox = await run_guard(tmp_path, digests)
    assert sandbox.pytest_calls() == [expected]


class RealGrepSandbox(ScopedSandbox):
    async def exec(self, argv, timeout_s):
        if argv[0] == "grep":
            return await LocalSandbox.exec(self, argv, timeout_s)
        return await super().exec(argv, timeout_s)


PROJECT_FILES = {
    "src/core/app.py": "",
    "src/core/lonely.py": "",
    "src/core/chained.py": "",
    "src/core/fixtured.py": "",
    "src/core/schema.sql": "",
    "plugins/conftest.py": "",
    "plugins/one/src/plugin_one/config.py": "",
    "plugins/one/tests/conftest.py": "",
    "plugins/one/tests/support/__init__.py": "",
    "plugins/one/tests/support/fakes.py": "from plugin_one.config import x\n",
    "plugins/one/tests/test_config.py": "",
    "plugins/one/tests/deep/test_other.py": "",
    "plugins/two/src/plugin_two/app.py": "",
    "plugins/two/tests/support/fakes.py": "",
    "plugins/two/tests/test_two.py": "from support.fakes import x\n",
    "plugins/two/tests/test_uses_one.py": "def test_x():\n    from plugin_one import config\n",
    "plugins/bare/src/plugin_bare/app.py": "",
    "tests/unit/test_app.py": "from core.app import run\n",
    "tests/unit/test_plugins.py": "import plugin_one.config\n",
    "tests/unit/support/__init__.py": "",
    "tests/unit/support/world.py": "from core.chained import x\n",
    "tests/unit/support/people.py": "from .world import x\n",
    "tests/unit/support/loop.py": "from . import (\n    people,\n)\nfrom .last import x\n",
    "tests/unit/support/last.py": "from .loop import x\n",
    "tests/unit/test_last.py": "from tests.unit.support.last import x\n",
    "tests/unit/test_stranger.py": "import json\n",
    "tests/web/web_kit.py": "import core.fixtured\n",
    "tests/web/conftest.py": "pytest_plugins = ['web_kit']\n",
    "tests/web/test_page.py": "",
}
PLUGIN_ONE_TESTS = [
    "plugins/one/tests/deep/test_other.py",
    "plugins/one/tests/test_config.py",
]


async def scoped_run(root, changed, **spec_fields):
    for path, text in PROJECT_FILES.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    sandbox = RealGrepSandbox(root, dict.fromkeys(changed, "x"))
    spec = AgentSpec(test_argv=TEST_ARGV, scoped_tests=True, **spec_fields)
    assert await FinishGuard(sandbox, spec).verify_green() == []
    calls = sandbox.pytest_calls()
    return calls[0][len(TEST_ARGV) :] if calls else None


@pytest.mark.parametrize(
    ("changed", "expected"),
    [
        (["src/core/app.py"], ["tests/unit/test_app.py"]),
        (
            ["plugins/one/src/plugin_one/config.py"],
            [*PLUGIN_ONE_TESTS, "plugins/two/tests/test_uses_one.py", "tests/unit/test_plugins.py"],
        ),
        (["src/core/chained.py"], ["tests/unit/test_last.py"]),
        (["src/core/fixtured.py"], ["tests/web/test_page.py"]),
        (["plugins/one/tests/conftest.py"], PLUGIN_ONE_TESTS),
        (["plugins/one/tests/support/fakes.py"], PLUGIN_ONE_TESTS),
        (["plugins/one/tests/support/data.json"], PLUGIN_ONE_TESTS),
        (["plugins/one/tests/test_config.py"], ["plugins/one/tests/test_config.py"]),
        (["docs/guide.md", "docs/conf.py", "README.md"], None),
        (["src/core/lonely.py"], []),
        (["plugins/bare/src/plugin_bare/app.py"], []),
        (["tools/build.py"], []),
        (["src/core/schema.sql"], []),
        (["plugins/one/src/plugin_one/page.html"], []),
        (["plugins/one/pyproject.toml"], []),
        (["plugins/conftest.py"], []),
        (["tests/unit/data.json"], []),
    ],
)
async def test_finish_selects_tests_that_depend_on_the_change(tmp_path, changed, expected):
    assert await scoped_run(tmp_path, changed) == expected


@pytest.mark.parametrize(
    ("changed", "skipped", "other_tests_selected"),
    [
        ("plugins/one/src/plugin_one/config.py", "plugins/one/tests/test_config.py", True),
        ("src/core/app.py", "tests/unit/test_app.py", False),
    ],
)
async def test_tests_of_later_tasks_stay_excluded(tmp_path, changed, skipped, other_tests_selected):
    arguments = await scoped_run(tmp_path, [changed], skip_tests=(skipped,))
    assert f"--ignore={skipped}" in arguments
    targets = [argument for argument in arguments if not argument.startswith("--ignore=")]
    assert skipped not in targets
    assert bool(targets) is other_tests_selected


async def test_finish_rejects_a_plugin_change_that_breaks_its_tests(tmp_path):
    module = tmp_path / "plugins/one/src/plugin_one.py"
    test_file = tmp_path / "plugins/one/tests/test_one.py"
    for path in (module, test_file):
        path.parent.mkdir(parents=True)
    module.write_text("def build():\n    return 1\n")
    test_file.write_text(
        f"import sys\nsys.path.insert(0, {str(module.parent)!r})\nimport plugin_one\n\n"
        "def test_build():\n    assert plugin_one.build() == 1\n"
    )
    sandbox = LocalSandbox(tmp_path)
    module.write_text("def build(model):\n    return 1\n")
    test_argv = (sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider")
    guard = FinishGuard(sandbox, AgentSpec(test_argv=test_argv, scoped_tests=True))
    [failure] = await guard.verify_green()
    assert (
        "1 × TypeError: build() missing 1 required positional argument: 'model'\n"
        "FAILED plugins/one/tests/test_one.py::test_build"
    ) in failure


async def test_new_tests_of_the_tester_do_not_trigger_a_run(tmp_path):
    new_test = "plugins/one/tests/test_config.py"
    (tmp_path / new_test).parent.mkdir(parents=True)
    (tmp_path / new_test).write_text("")
    sandbox = RealGrepSandbox(tmp_path, {new_test: "x"})
    spec = AgentSpec(test_argv=TEST_ARGV, scoped_tests=True, expect_red=True)
    assert await FinishGuard(sandbox, spec).verify_green() == []
    collect, record_red = sandbox.pytest_calls()
    assert "--collect-only" in collect
    assert record_red == [*TEST_ARGV, new_test]


async def test_docs_only_change_runs_no_tests(tmp_path):
    sandbox = await run_guard(tmp_path, {"docs/x.md": "x"})
    assert sandbox.pytest_calls() == []


async def test_grep_failure_falls_back_to_full_run(tmp_path):
    sandbox = await run_guard(tmp_path, {"src/pkg/app.py": "x"}, grep=ExecResult(2, "boom"))
    assert sandbox.pytest_calls() == [list(TEST_ARGV)]


async def test_grep_looks_for_module_and_parent_imports(tmp_path):
    sandbox = await run_guard(tmp_path, {"src/pkg/sub/app.py": "x"})
    grep = next(argv for argv in sandbox.calls if argv[0] == "grep")
    assert "pkg.sub.app" in grep
    assert "from pkg.sub import" in grep


def test_scoped_tests_on_by_default_for_projects():
    assert AgentSpec.from_project(ProjectSpec()).scoped_tests is True
    assert AgentSpec().scoped_tests is False


def test_finish_nudge_after_comes_from_config():
    assert DevlabConfig().agent_finish_nudge_after == 3
    cfg = DevlabConfig(agent_finish_nudge_after=5)
    assert agent_limits(cfg).finish_nudge_after == 5


@pytest.mark.parametrize("tool", ["ty", "pyrefly"])
@pytest.mark.parametrize(
    ("digests", "expected"),
    [
        ({"src/pkg/app.py": "x", "docs/readme.md": "x"}, ["check", "src/pkg/app.py"]),
        ({"tests/unit/test_app.py": "x", "docs/readme.md": "x"}, None),
        ({"src/pkg/app.py": "x", "src/pkg/gone.py": ""}, ["check", "src/pkg/app.py"]),
    ],
)
async def test_scoped_check_argv_for_type_checkers(tmp_path, tool, digests, expected):
    sandbox = ScopedSandbox(tmp_path, digests)
    guard = FinishGuard(sandbox, AgentSpec(checks=((tool, "check", "src"),)))
    result = await guard._scoped_check_argv((tool, "check", "src"))
    assert result == (None if expected is None else [tool, *expected])


async def test_scoped_ty_resolves_imports_of_unchanged_module(tmp_path, monkeypatch):
    bin_dir = str(Path(sys.executable).parent)
    if (Path(bin_dir) / "ty").is_file():
        monkeypatch.setenv("PATH", bin_dir + os.pathsep + os.environ.get("PATH", ""))
    (tmp_path / "pyproject.toml").write_text('[tool.ty.environment]\nroot = ["./src"]\n', encoding="utf-8")
    pkg = tmp_path / "src" / "demo"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (pkg / "base.py").write_text("VALUE: int = 1\n", encoding="utf-8")
    (pkg / "app.py").write_text("from demo.base import VALUE\n\nRESULT: int = VALUE\n", encoding="utf-8")
    sandbox = LocalSandbox(tmp_path)
    (pkg / "app.py").write_text("from demo.base import VALUE\n\nRESULT: int = VALUE + 1\n", encoding="utf-8")
    guard = FinishGuard(sandbox, AgentSpec(checks=(("ty", "check", "src"),)))
    assert await guard.verify_green() == []
    (pkg / "app.py").write_text('from demo.base import VALUE\n\nRESULT: int = "bad"\n', encoding="utf-8")
    failures = await guard.verify_green()
    assert len(failures) == 1
    assert "ty check src/demo/app.py" in failures[0]
