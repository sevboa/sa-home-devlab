import sys

import pytest

from sa_home_devlab.agent.prompt_en import SCRIPT_API_EN
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.script import (
    SCRIPT_API,
    api_stubs,
    parse_reply,
    request_payload,
    worker_argv,
)

CONFIG = {
    "closed": [],
    "write_prefixes": [],
    "allowed": [[sys.executable, "-c"]],
    "test_argv": [sys.executable, "-m", "pytest", "-q"],
    "command_timeout": 30,
    "test_timeout": 60,
    "budget": 100,
    "output_chars": 6000,
}

A_SOURCE = (
    "def alpha():\n"
    "    return 1\n"
    "\n"
    "\n"
    "def helper():\n"
    "    alpha()\n"
    "\n"
    "\n"
    "class Widget:\n"
    "    def method(self):\n"
    "        return alpha()\n"
)

B_SOURCE = 'from a import alpha\n\n\ndef use(it):\n    alpha()\n    getattr(it, "hook")()\n'

CALLERS_OF_ALPHA = [
    "src/a.py:11: a.Widget.method",
    "src/a.py:6: a.helper",
    "src/b.py:5: b.use",
]


class Session:
    def __init__(self, root, **config):
        self.sandbox = LocalSandbox(root)
        self.argv = worker_argv({**CONFIG, **config}, python=sys.executable)

    async def run(self, code, timeout_s=120, on_call=None):
        reply = await self.sandbox.session_request(self.argv, request_payload(code), timeout_s, on_call)
        return reply if reply.data is None else parse_reply(reply.data)

    async def close(self):
        await self.sandbox.session_close()


async def run_script(root, code, on_call=None, **config):
    session = Session(root, **config)
    try:
        return await session.run(code, on_call=on_call)
    finally:
        await session.close()


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text(A_SOURCE)
    (tmp_path / "src" / "b.py").write_text(B_SOURCE)
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("alpha\n")
    return tmp_path


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("alpha", "src/a.py:1: a.alpha"),
        ("helper", "src/a.py:5: a.helper"),
        ("Widget", "src/a.py:9: a.Widget"),
        ("method", "src/a.py:10: a.Widget.method"),
        ("use", "src/b.py:4: b.use"),
    ],
)
async def test_definition_reports_path_line_and_qualified_name(project, name, expected):
    run = await run_script(project, f"print(chr(10).join(definition({name!r})))")
    assert not run.failed
    assert run.output == expected


async def test_definition_of_unknown_name_reports_only_missing(project):
    run = await run_script(project, "print(chr(10).join(definition('нет_такого')))")
    assert run.output == "не найдено: нет_такого"


async def test_several_definitions_add_a_hint_line(project):
    (project / "src" / "c.py").write_text("def alpha():\n    return 3\n")
    run = await run_script(project, "print(chr(10).join(definition('alpha')))")
    lines = run.output.splitlines()
    assert sorted(lines[:-1]) == ["src/a.py:1: a.alpha", "src/c.py:1: c.alpha"]
    assert lines[-1] == "уточни: несколько определений"


async def test_callers_lists_call_sites_with_the_qualified_name_of_the_caller(project):
    run = await run_script(project, "print(chr(10).join(callers('alpha')))")
    assert sorted(run.output.splitlines()) == sorted(CALLERS_OF_ALPHA)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.Widget.method", ["src/a.py:11: a.alpha"]),
        ("a.helper", ["src/a.py:6: a.alpha"]),
    ],
)
async def test_callees_lists_calls_of_a_definition(project, name, expected):
    run = await run_script(project, f"print(chr(10).join(callees({name!r})))")
    assert sorted(run.output.splitlines()) == sorted(expected)


async def test_callers_marks_a_call_on_an_object_as_a_candidate(project):
    (project / "src" / "c.py").write_text(
        "def serve(router):\n    router.add_local_service(handler)\n"
    )
    run = await run_script(project, "print(chr(10).join(callers('add_local_service')))")
    assert run.output == "src/c.py:2: router.add_local_service (possible)"


async def test_callers_marks_a_use_without_a_call_as_a_reference(project):
    (project / "src" / "c.py").write_text(
        "def serve(router):\n    handler = router.add_local_service\n"
    )
    run = await run_script(project, "print(chr(10).join(callers('add_local_service')))")
    assert run.output == "src/c.py:2: router.add_local_service (reference)"


async def test_callers_without_any_hit_says_which_calls_are_not_covered(project):
    run = await run_script(project, "print(chr(10).join(callers('нет_такого')))")
    assert run.output == (
        "вызовов в этом репо не найдено; другие репо и динамические вызовы не проверены"
    )


async def test_code_graph_walk_skips_built_virtualenv_and_hidden_trees(project):
    (project / "build").mkdir()
    (project / "build" / "gen.py").write_text("def generated():\n    alpha()\n")
    (project / "dist").mkdir()
    (project / "dist" / "copy.py").write_text("def packed():\n    alpha()\n")
    (project / ".venv").mkdir()
    (project / ".venv" / "lib.py").write_text(
        "from a import alpha\n\n\ndef lib():\n    alpha()\n"
    )
    (project / ".claude" / "worktrees" / "copy" / "src").mkdir(parents=True)
    (project / ".claude" / "worktrees" / "copy" / "src" / "a.py").write_text("def old():\n    alpha()\n")
    (project / "src" / "__pycache__").mkdir()
    (project / "src" / "__pycache__" / "a.py").write_text("def stale():\n    alpha()\n")
    run = await run_script(project, "print(chr(10).join(callers('alpha')))")
    assert sorted(run.output.splitlines()) == sorted(CALLERS_OF_ALPHA)


async def test_callees_summarises_unresolved_calls_in_one_line(project):
    run = await run_script(project, "print(chr(10).join(callees('b.use')))")
    assert sorted(run.output.splitlines()) == sorted(["src/b.py:5: a.alpha", "... 1 нераспозванных вызовов"])


async def test_callers_sees_a_file_written_in_the_same_run(project):
    code = (
        "write('src/c.py', 'from a import alpha' + chr(10) + chr(10) + chr(10) "
        "+ 'def go():' + chr(10) + '    alpha()' + chr(10))\n"
        "print(chr(10).join(callers('alpha')))"
    )
    run = await run_script(project, code)
    assert sorted(run.output.splitlines()) == sorted(
        [
            "src/a.py:11: a.Widget.method",
            "src/a.py:6: a.helper",
            "src/b.py:5: b.use",
            "src/c.py:5: c.go",
        ]
    )


async def test_callers_sees_an_edit_of_the_same_run(project):
    code = (
        "callers('alpha')\n"
        "edit('src/a.py', 'class Widget:', 'def other():' + chr(10) + '    alpha()'"
        " + chr(10) + chr(10) + chr(10) + 'class Widget:')\n"
        "print(chr(10).join(callers('alpha')))"
    )
    run = await run_script(project, code)
    assert sorted(run.output.splitlines()) == sorted(
        [
            "src/a.py:10: a.other",
            "src/a.py:15: a.Widget.method",
            "src/a.py:6: a.helper",
            "src/b.py:5: b.use",
        ]
    )


NORMALIZE_SOURCE = "def normalize(value):\n    return value\n"
SERVICE_SOURCE = (
    "from ..people import claims as people_claims\n"
    "from ..people.claims import normalize\n"
    "\n"
    "\n"
    "def claim(value):\n"
    "    people_claims.normalize(value)\n"
    "    return normalize(value)\n"
)


@pytest.fixture
def twin_project(project):
    for package in ("pkg", "pkg/graph", "pkg/people"):
        (project / "src" / package).mkdir()
        (project / "src" / package / "__init__.py").write_text("")
    (project / "src" / "pkg" / "graph" / "people.py").write_text(NORMALIZE_SOURCE)
    (project / "src" / "pkg" / "people" / "claims.py").write_text(NORMALIZE_SOURCE)
    (project / "src" / "pkg" / "graph" / "service.py").write_text(SERVICE_SOURCE)
    return project


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        (
            "graph.people.normalize",
            ["вызовов в этом репо не найдено; другие репо и динамические вызовы не проверены"],
        ),
        (
            "people.claims.normalize",
            [
                "src/pkg/graph/service.py:6: pkg.graph.service.claim",
                "src/pkg/graph/service.py:7: pkg.graph.service.claim",
            ],
        ),
        (
            "pkg.people.claims.normalize",
            [
                "src/pkg/graph/service.py:6: pkg.graph.service.claim",
                "src/pkg/graph/service.py:7: pkg.graph.service.claim",
            ],
        ),
    ],
)
async def test_callers_of_a_qualified_name_skip_calls_resolved_to_another_definition(
    twin_project, name, expected
):
    run = await run_script(twin_project, f"print(chr(10).join(callers({name!r})))")
    assert run.output.splitlines() == expected


async def test_callers_of_a_name_with_several_definitions_asks_to_qualify(twin_project):
    run = await run_script(twin_project, "print(chr(10).join(callers('normalize')))")
    lines = run.output.splitlines()
    assert lines[:-1] == [
        "src/pkg/graph/service.py:6: pkg.graph.service.claim",
        "src/pkg/graph/service.py:7: pkg.graph.service.claim",
    ]
    assert lines[-1].startswith("уточни: несколько определений normalize")


@pytest.mark.parametrize(
    ("module", "expected"),
    [
        (
            "people.claims",
            [
                "src/pkg/graph/service.py:1: from ..people import claims as people_claims",
                "src/pkg/graph/service.py:2: from ..people.claims import normalize",
            ],
        ),
        ("pkg.graph.people", ["импортов pkg.graph.people в этом репо не найдено; другие репо и importlib не проверены"]),
    ],
)
async def test_importers_list_import_statements_of_a_module(twin_project, module, expected):
    run = await run_script(twin_project, f"print(chr(10).join(importers({module!r})))")
    assert run.output.splitlines() == expected


@pytest.mark.parametrize("module", ["pkg.graph.service", "src/pkg/graph/service.py"])
async def test_imports_list_what_a_module_imports(twin_project, module):
    run = await run_script(twin_project, f"print(chr(10).join(imports({module!r})))")
    assert run.output.splitlines() == [
        "src/pkg/graph/service.py:1: from ..people import claims as people_claims",
        "src/pkg/graph/service.py:2: from ..people.claims import normalize",
    ]


async def test_modules_under_a_nested_src_are_named_from_their_package(project):
    plugin = project / "plugins" / "memory" / "src" / "memory_plugin"
    plugin.mkdir(parents=True)
    (plugin / "service.py").write_text("def serve():\n    return 1\n")
    run = await run_script(project, "print(chr(10).join(definition('serve')))")
    assert run.output == "plugins/memory/src/memory_plugin/service.py:1: memory_plugin.service.serve"


@pytest.mark.parametrize(
    ("pattern", "hinted"),
    [("alpha", True), ("Widget", True), ("alpha\\(", False), ("нет_такого", False)],
)
async def test_grep_of_a_code_name_points_to_the_graph_once(project, pattern, hinted):
    code = f"grep({pattern!r})\ngrep({pattern!r})"
    run = await run_script(project, code)
    assert run.output.count("callers(") == (1 if hinted else 0)


async def test_code_graph_answers_are_capped_at_two_hundred_lines(project):
    code = (
        "lines = ['from a import alpha']\n"
        "for index in range(250):\n"
        "    lines += ['', '', f'def f{index}():', '    alpha()']\n"
        "write('src/many.py', chr(10).join(lines) + chr(10))\n"
        "print(len(callers('alpha')))"
    )
    run = await run_script(project, code)
    assert run.output == "200"


@pytest.mark.parametrize("api", [SCRIPT_API, SCRIPT_API_EN], ids=["ru", "en"])
def test_api_lists_the_code_graph_functions(api):
    stubs = api_stubs("", api)
    for name in ("definition", "callers", "callees", "importers", "imports"):
        assert f"def {name}(" in stubs


async def test_project_fixture_and_sandbox_work_before_the_new_functions(project):
    run = await run_script(project, "print(ls('src'))")
    assert not run.failed
    assert run.output == "['src/a.py', 'src/b.py']"
    assert (project / "src" / "a.py").read_text().startswith("def alpha():")
