from __future__ import annotations

import asyncio
import fnmatch
from collections.abc import Callable

from sa_home_devlab.agent.sandbox import FileSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.protocol import RED_TESTS_ITEM, RED_TESTS_MARKER

VERDICT_ACCEPTED = "ВЕРДИКТ: принято"
VERDICT_REWORK = "ВЕРДИКТ: доработать"
PYTEST_FAILED_EXIT = 1
RERUN_MAX_IDS = 5
BASE_RED_NOTE = "красные на базе, не блокируют: {tests}"
PhaseListener = Callable[[bool], None]
PLANS_DIR = "plans/"
PLAN_SUFFIX = ".json"
PLAN_FIELDS = ("title", "paths")
SOURCE_ROOT = "src/"
TESTS_ROOT = "tests/"
PY_SUFFIX = ".py"
PACKAGE_INIT = ".__init__"
FULL_RUN_FILES = ("conftest.py", "pyproject.toml", "pytest.ini", "setup.cfg")
GREP_NO_MATCH_EXIT = 1
COLLECT_ARGS = ("--collect-only", "-q")
COLLECT_BROKEN = (
    "тест не собирается (ошибка на уровне модуля), а тесты до кода обязаны собираться:\n"
    "{output}\n"
    "Правило: на уровне модуля импортируй только то, что уже есть в репозитории; ещё не "
    "написанный код импортируй внутри тела тестовой функции (`from пакет import новое`). "
    "Тогда без кода тест падает красным, а не ломает сбор. Синтаксис должен быть корректным."
)


def red_tests_block(tests: list[str]) -> str:
    if not tests:
        return ""
    return "\n\n" + RED_TESTS_MARKER + "\n" + "\n".join(RED_TESTS_ITEM + test for test in tests)


def _is_list_of(value: object, kind: type) -> bool:
    return isinstance(value, list) and all(
        isinstance(v, kind) and not isinstance(v, bool) for v in value
    )


def _in_allowed(path: str, allowed: tuple[str, ...]) -> bool:
    return any(
        path.startswith(item) if item.endswith("/") else fnmatch.fnmatch(path, item)
        for item in allowed
    )


class FinishGuard:
    def __init__(
        self,
        sandbox: FileSandbox,
        spec: AgentSpec,
        heavy: asyncio.Lock | None = None,
        on_phase: PhaseListener | None = None,
        task: str = "",
    ) -> None:
        self._sandbox = sandbox
        self._spec = spec
        self._task = task
        self._heavy = heavy or asyncio.Lock()
        self._on_phase = on_phase
        self._base_red: set[str] = set()
        self._excused: list[str] = []
        self._red: list[str] = []

    @property
    def excused(self) -> list[str]:
        return list(self._excused)

    @property
    def red_tests(self) -> list[str]:
        return list(self._red)

    def check(self) -> bool:
        return True

    async def verify(self) -> list[str]:
        spec = self._spec
        if not spec.test_argv:
            return []
        return await self.verify_green()

    def verify_summary(self, summary: str) -> list[str]:
        spec = self._spec
        if not spec.require_verdict:
            return []
        if any(
            line.strip().startswith((VERDICT_ACCEPTED, VERDICT_REWORK))
            for line in summary.splitlines()
        ):
            return []
        return [
            ("нет вердикта: добавь в summary строку "
            "«ВЕРДИКТ: принято» или «ВЕРДИКТ: доработать» и пункты замечаний")
        ]

    async def verify_green(self) -> list[str]:
        spec = self._spec
        failures: list[str] = []
        self._excused = []
        self._red = []
        if self._on_phase is not None:
            self._on_phase(True)
        try:
            async with self._heavy:
                if spec.test_argv:
                    argv = list(spec.test_argv)
                    result = self._sandbox.exec(argv, spec.test_timeout_s)
                    if not result.ok:
                        failures.append(
                            "тесты не зелёные:\n"
                            + result.summary(spec.output_chars, spec.test_timeout_s)
                        )
                failures += await self._checks()
        finally:
            if self._on_phase is not None:
                self._on_phase(False)
        return failures

    async def verify_step(self) -> list[str]:
        spec = self._spec
        failures: list[str] = []
        if spec.test_argv:
            argv = list(spec.test_argv)
            result = self._sandbox.exec(argv, spec.narrow_test_timeout_s)
            if not result.ok:
                failures.append(
                    "изменённые тесты не зелёные:\n"
                    + result.summary(spec.output_chars, spec.narrow_test_timeout_s)
                )
        return failures + await self._checks()

    async def _checks(self) -> list[str]:
        spec = self._spec
        failures: list[str] = []
        for argv in spec.checks:
            result = self._sandbox.exec(list(argv), spec.command_timeout_s)
            if not result.ok:
                failures.append(
                    f"страж {' '.join(argv)} красный:\n"
                    + result.summary(spec.output_chars, spec.command_timeout_s)
                )
        return failures
