from __future__ import annotations

import asyncio
import fnmatch
import json
import re
from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import PurePosixPath

from sa_home_devlab.agent.markup import task_paths
from sa_home_devlab.agent.sandbox import (
    ExecResult,
    Sandbox,
    SandboxPathError,
    clip_tail,
    failed_test_ids,
    reported_failures,
)
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools_exec import changed_test_files, is_test_file, without_xdist
from sa_home_devlab.hub.epic_plan import PlanTask, check_plan, plan_test_files
from sa_home_devlab.hub.task_parts import compose_task, part_reasons
from sa_home_devlab.hygiene.checker import (
    Finding,
    check_bytes,
    diff_findings,
    load_forbid_patterns,
    should_check_path,
)
from sa_home_devlab.protocol import RED_TESTS_ITEM, RED_TESTS_MARKER

VERDICT_ACCEPTED = "ВЕРДИКТ: принято"
VERDICT_REWORK = "ВЕРДИКТ: доработать"
PYTEST_FAILED_EXIT = 1
RERUN_MAX_IDS = 5
SCOPED_CHECK_TOOLS = frozenset({"ruff", "pyrefly", "ty"})
ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*m")
TY_CONCISE_RE = re.compile(
    r"^(?:(?P<path>.+?):(?P<line>\d+):(?P<col>\d+):\s+)?"
    r"(?P<severity>error|warning)\[(?P<rule>[^\]]+)\]\s+(?P<message>.+)$"
)
TY_DIAG_EXIT_CODES = frozenset({0, 1})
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


def _parse_ty_concise(output: str) -> list[tuple[tuple[str, str, str], str]]:
    parsed: list[tuple[tuple[str, str, str], str]] = []
    for raw_line in ANSI_ESCAPE_RE.sub("", output).splitlines():
        line = raw_line.strip()
        match = TY_CONCISE_RE.match(line)
        if not match:
            continue
        raw_path = match.group("path") or ""
        rel_path = raw_path.replace("\\", "/").removeprefix("./")
        key = (rel_path, f"{match.group('severity')}[{match.group('rule')}]", match.group("message"))
        parsed.append((key, line))
    return parsed


def _diff_ty_diagnostics(
    current: Sequence[tuple[tuple[str, str, str], str]],
    base: Sequence[tuple[tuple[str, str, str], str]],
) -> tuple[list[str], int]:
    remaining = Counter(key for key, _ in base)
    new_lines: list[str] = []
    excused = 0
    for key, line in current:
        if remaining[key] > 0:
            remaining[key] -= 1
            excused += 1
        else:
            new_lines.append(line)
    return new_lines, excused


def _ty_concise_argv(flags: Sequence[str], files: Sequence[str]) -> list[str]:
    kept = [flag for flag in flags if not flag.startswith("--output-format")]
    return ["ty", "check", "--output-format=concise", *kept, *files]


def red_tests_block(tests: list[str]) -> str:
    if not tests:
        return ""
    return "\n\n" + RED_TESTS_MARKER + "\n" + "\n".join(RED_TESTS_ITEM + test for test in tests)


def _plan_tasks(name: str, raw: bytes) -> tuple[list[PlanTask], str]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        return [], f"{name}: не JSON ({exc})"
    if not isinstance(data, list) or not data:
        return [], f"{name}: ожидается непустой JSON-список задач"
    tasks = []
    for index, item in enumerate(data):
        if not isinstance(item, dict):
            return [], f"{name}: элемент {index} не объект"
        missing = [key for key in PLAN_FIELDS if key not in item]
        if missing:
            return [], f"{name}: в элементе {index} нет полей {', '.join(missing)}"
        parts = part_reasons(item)
        if parts:
            return [], f"{name}: элемент {index}: {'; '.join(map(str, parts))}"
        paths, deps = item["paths"], item.get("depends_on", [])
        if not isinstance(item["title"], str):
            return [], f"{name}: в элементе {index} title должен быть строкой"
        if not _is_list_of(paths, str) or not _is_list_of(deps, int):
            return [], f"{name}: в элементе {index} paths и depends_on должны быть списками"
        fields = {"profile": item["profile"]} if isinstance(item.get("profile"), str) else {}
        tasks.append(
            PlanTask(
                title=item["title"],
                task=compose_task(item),
                model="",
                paths=tuple(paths),
                depends_on=tuple(deps),
                **fields,
            )
        )
    return tasks, ""


def _forces_full_run(path: str) -> bool:
    name = PurePosixPath(path).name
    if name in FULL_RUN_FILES:
        return True
    return path.startswith(TESTS_ROOT) and name.endswith(PY_SUFFIX) and not is_test_file(name)


def _is_source_module(path: str) -> bool:
    return path.startswith(SOURCE_ROOT) and path.endswith(PY_SUFFIX)


def _module_of(path: str) -> str:
    dotted = path[len(SOURCE_ROOT) : -len(PY_SUFFIX)].replace("/", ".")
    return dotted.removesuffix(PACKAGE_INIT)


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
        sandbox: Sandbox,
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
        self._flaky: list[str] = []
        self._red: list[str] = []

    @property
    def plan_check(self) -> bool:
        return self._spec.plan_check

    @property
    def excused(self) -> list[str]:
        return list(self._excused)

    @property
    def flaky(self) -> list[str]:
        return list(self._flaky)

    @property
    def red_tests(self) -> list[str]:
        return list(self._red)

    async def _own_test_files(self) -> list[str]:
        if not self._spec.expect_red:
            return []
        return changed_test_files(await self._sandbox.changed_digests())

    async def _uncollectable(self, files: list[str]) -> list[str]:
        spec = self._spec
        argv = without_xdist([*spec.test_argv, *COLLECT_ARGS, *files])
        result = await self._sandbox.exec(argv, spec.narrow_test_timeout_s)
        if result.ok:
            return []
        return [
            COLLECT_BROKEN.format(
                output=result.failure_summary(spec.output_chars, spec.narrow_test_timeout_s)
            )
        ]

    async def _record_red(self, files: list[str]) -> None:
        spec = self._spec
        argv = without_xdist([*spec.test_argv, *files])
        result = await self._sandbox.exec(argv, spec.test_timeout_s)
        if result.ok:
            self._red = []
            return
        self._red = failed_test_ids(result.output) or list(files)

    async def _plan_failures(self, changed: list[str]) -> list[str]:
        plans = [
            p
            for p in changed
            if p.startswith(PLANS_DIR)
            and PurePosixPath(p).parent.as_posix() + "/" == PLANS_DIR
            and p.endswith(PLAN_SUFFIX)
        ]
        if not plans:
            return []
        existing = plan_test_files(await self._sandbox.list_files())
        failures: list[str] = []
        for path in plans:
            raw = await self._sandbox.read_bytes(path)
            if raw is None:
                continue
            tasks, error = _plan_tasks(path, raw)
            reasons = [error] if error else check_plan(tasks, existing)
            failures += [f"план {reason}" for reason in reasons]
        return failures

    async def verify(self) -> list[str]:
        spec = self._spec
        changed = await self._sandbox.changed_paths()
        allowed = task_paths(self._task)
        if allowed:
            changed = [p for p in changed if _in_allowed(p, allowed)]
        elif spec.write_prefixes:
            changed = [p for p in changed if p.startswith(spec.write_prefixes)]
        elif spec.diff_prefixes:
            changed = [p for p in changed if p.startswith(spec.diff_prefixes)]
        if spec.plan_check:
            plan_failures = await self._plan_failures(changed)
            if plan_failures:
                return plan_failures
        if not changed:
            if spec.allow_no_changes:
                return await self.verify_green()
            scope = allowed or spec.write_prefixes or spec.diff_prefixes
            where = f" в {', '.join(scope)}" if scope else ""
            return [f"нет изменений{where}: правок не сделано, задача не выполнена"]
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
            "нет вердикта: добавь в summary строку "
            "«ВЕРДИКТ: принято» или «ВЕРДИКТ: доработать» и пункты замечаний"
        ]

    async def verify_green(self) -> list[str]:
        spec = self._spec
        failures: list[str] = []
        self._excused = []
        self._flaky = []
        self._red = []
        if self._on_phase is not None:
            self._on_phase(True)
        try:
            async with self._heavy:
                own = await self._own_test_files() if spec.test_argv else []
                if own:
                    failures += await self._uncollectable(own)
                targets = await self._scoped_targets(own) if spec.scoped_tests else None
                if spec.test_argv and targets != []:
                    ignored = [f"--ignore={path}" for path in own]
                    argv = [*spec.test_argv, *await self._skip_args(), *ignored, *(targets or [])]
                    result = await self._sandbox.exec(argv, spec.test_timeout_s)
                    if not result.ok:
                        blame_failures = await self._categorize_failures(result)
                        if blame_failures is not None:
                            if blame_failures:
                                failures.append(blame_failures)
                        else:
                            failures.append(
                                "тесты не зелёные:\n"
                                + result.failure_summary(spec.output_chars, spec.test_timeout_s)
                            )
                if own and not failures:
                    await self._record_red(own)
                failures += await self._checks()
        finally:
            if self._on_phase is not None:
                self._on_phase(False)
        return failures

    async def _scoped_targets(self, own: list[str]) -> list[str] | None:
        digests = await self._sandbox.changed_digests()
        alive = [path for path, digest in digests.items() if digest]
        if any(_forces_full_run(path) for path in digests):
            return None
        excluded = set(own) | set(self._spec.skip_tests)
        targets = {path for path in alive if is_test_file(PurePosixPath(path).name)}
        modules = [_module_of(path) for path in digests if _is_source_module(path)]
        if modules:
            importers = await self._importing_tests(modules)
            if importers is None:
                return None
            targets |= importers
        return sorted(targets - excluded)

    async def _importing_tests(self, modules: list[str]) -> set[str] | None:
        patterns: list[str] = []
        for module in modules:
            parent, _, _ = module.rpartition(".")
            patterns += ["-e", module]
            if parent:
                patterns += ["-e", f"from {parent} import"]
        argv = ["grep", "-rlF", "--include=*.py", *patterns, TESTS_ROOT]
        result = await self._sandbox.exec(argv, self._spec.command_timeout_s)
        if result.exit_code == GREP_NO_MATCH_EXIT:
            return set()
        if not result.ok:
            return None
        return {
            line.strip()
            for line in result.output.splitlines()
            if is_test_file(PurePosixPath(line.strip()).name)
        }

    async def _categorize_failures(self, result: ExecResult) -> str | None:
        if result.timed_out or result.exit_code != PYTEST_FAILED_EXIT:
            return None
        ids = failed_test_ids(result.output)
        if not ids or len(ids) != reported_failures(result.output):
            return None

        touched = set(await self._sandbox.changed_paths())
        if any(test_id.split("::")[0] in touched for test_id in ids):
            return None

        spec = self._spec
        unknown = [test_id for test_id in ids if test_id not in self._base_red]
        if unknown:
            argv = without_xdist([*spec.test_argv, *unknown])
            base = await self._sandbox.exec_on_base(argv, spec.test_timeout_s)
            if base is None or base.timed_out:
                return None
            if base.exit_code == PYTEST_FAILED_EXIT:
                base_failed = set(failed_test_ids(base.output))
            else:
                base_failed = set()
            self._base_red |= base_failed & set(unknown)
        else:
            base_failed = self._base_red

        stranger = [test_id for test_id in ids if test_id in base_failed]
        candidates = [test_id for test_id in ids if test_id not in base_failed]

        mine: list[str] = []
        flaky: list[str] = []
        if len(candidates) > RERUN_MAX_IDS:
            mine = candidates
        else:
            for test_id in candidates:
                alone_argv = without_xdist([*spec.test_argv, test_id])
                alone = await self._sandbox.exec(alone_argv, spec.narrow_test_timeout_s)
                if alone.ok:
                    flaky.append(test_id)
                else:
                    mine.append(test_id)

        self._flaky = flaky
        if mine:
            self._excused = []
        else:
            self._excused = stranger
        if not mine:
            return ""

        lines = ["тесты не зелёные:"]
        if mine:
            lines.append("Сломано твоей правкой: " + ", ".join(mine))
        if stranger:
            lines.append("Красные и на базе, не твои — не трогай: " + ", ".join(stranger))
        if flaky:
            lines.append("Нестабильные: " + ", ".join(flaky))
        lines.append(result.failure_summary(spec.output_chars, spec.test_timeout_s))
        return "\n".join(lines)

    async def _skip_args(self) -> list[str]:
        existing = [
            path
            for path in self._spec.skip_tests
            if await self._sandbox.read_bytes(path) is not None
        ]
        return [f"--ignore={path}" for path in existing]

    async def verify_step(self) -> list[str]:
        spec = self._spec
        failures: list[str] = []
        paths = changed_test_files(await self._sandbox.changed_digests())
        if spec.expect_red and spec.test_argv and paths:
            failures += await self._uncollectable(paths)
            return failures + await self._checks()
        if spec.test_argv and paths:
            argv = without_xdist([*spec.test_argv, *paths])
            result = await self._sandbox.exec(argv, spec.narrow_test_timeout_s)
            if not result.ok:
                failures.append(
                    "изменённые тесты не зелёные:\n"
                    + result.failure_summary(spec.output_chars, spec.narrow_test_timeout_s)
                )
        return failures + await self._checks()

    @staticmethod
    def _path_in_scope(path: str, scope: str) -> bool:
        if scope in (".", "./"):
            return True
        scope_parts = PurePosixPath(scope).parts
        path_parts = PurePosixPath(path).parts
        if not scope_parts or len(path_parts) < len(scope_parts):
            return False
        return all(
            fnmatch.fnmatchcase(p, s)
            for p, s in zip(path_parts[: len(scope_parts)], scope_parts, strict=True)
        )

    async def _scoped_check_argv(self, argv: tuple[str, ...]) -> list[str] | None:
        if not argv or argv[0] not in SCOPED_CHECK_TOOLS:
            return list(argv)
        digests = await self._sandbox.changed_digests()
        py_files = [p for p, digest in digests.items() if digest and p.endswith(".py")]
        if not py_files:
            return None
        rest = list(argv[1:])
        subcmd_idx = next((i for i, a in enumerate(rest) if not a.startswith("-")), None)
        if subcmd_idx is None:
            return list(argv)
        subcmd = rest[subcmd_idx]
        check_paths = [a for a in rest[subcmd_idx + 1:] if not a.startswith("-")]
        if not check_paths:
            return list(argv)
        scoped = [
            p for p in py_files
            if any(self._path_in_scope(p, cp) for cp in check_paths)
        ]
        if not scoped:
            return None
        flags = [a for a in rest if a.startswith("-")]
        return [argv[0], subcmd] + flags + scoped

    async def _check_failure(self, scoped: list[str], result: ExecResult) -> str | None:
        default = f"страж {' '.join(scoped)} красный:\n" + result.summary(
            self._spec.output_chars, self._spec.command_timeout_s
        )
        if result.timed_out or len(scoped) < 3 or scoped[0] != "ty" or scoped[1] != "check":
            return default
        flags = [a for a in scoped[2:] if a.startswith("-")]
        files = [a for a in scoped[2:] if not a.startswith("-")]
        if not files:
            return default
        base_files = [path for path in files if await self._sandbox.base_bytes(path) is not None]
        if not base_files:
            return default
        base_res = await self._sandbox.exec_on_base(
            _ty_concise_argv(flags, base_files), self._spec.command_timeout_s
        )
        if base_res is None or base_res.timed_out or base_res.exit_code not in TY_DIAG_EXIT_CODES:
            return default
        base_diags = _parse_ty_concise(base_res.output)
        if base_res.exit_code != 0 and not base_diags:
            return default
        cur_res = await self._sandbox.exec(_ty_concise_argv(flags, files), self._spec.command_timeout_s)
        if cur_res.timed_out or cur_res.exit_code not in TY_DIAG_EXIT_CODES:
            return default
        if cur_res.exit_code == 0:
            return None
        cur_diags = _parse_ty_concise(cur_res.output)
        if not cur_diags:
            return default
        new_lines, excused = _diff_ty_diagnostics(cur_diags, base_diags)
        if not new_lines:
            return None
        details = clip_tail("\n".join(new_lines), self._spec.output_chars)
        note = f"новые: {len(new_lines)}" + (f", старых на базе пропущено: {excused}" if excused else "")
        return f"страж {' '.join(scoped)} красный ({note}):\n{details}"

    async def _hygiene_failure(self) -> str | None:
        hygiene = self._spec.hygiene
        if not hygiene.enabled:
            return None
        regexes = (hygiene.forbid_regex,) if hygiene.forbid_regex.strip() else ()
        patterns = load_forbid_patterns(
            public=hygiene.public,
            regexes=regexes,
            files=(),
            env_regex="",
        )
        digests = await self._sandbox.changed_digests()
        alive_paths = sorted(path for path, digest in digests.items() if digest)
        new_findings: list[Finding] = []
        excused = 0
        for path in alive_paths:
            if not should_check_path(
                path,
                has_patterns=bool(patterns),
                py_only=hygiene.py_only,
                exclude_parts=hygiene.exclude_parts,
            ):
                continue
            try:
                cur_raw = await self._sandbox.read_bytes(path)
            except SandboxPathError:
                continue
            if cur_raw is None:
                continue
            cur_findings, cur_stats = check_bytes(
                cur_raw,
                path,
                patterns=patterns,
                forbid_hint=hygiene.forbid_hint,
                max_why=hygiene.max_why,
                max_why_len=hygiene.max_why_len,
                py_only=hygiene.py_only,
                exclude_parts=hygiene.exclude_parts,
            )
            if not cur_findings:
                continue
            try:
                base_raw = await self._sandbox.base_bytes(path)
            except SandboxPathError:
                base_raw = None
            if base_raw is None:
                new_findings.extend(cur_findings)
                continue
            base_findings, base_stats = check_bytes(
                base_raw,
                path,
                patterns=patterns,
                forbid_hint=hygiene.forbid_hint,
                max_why=hygiene.max_why,
                max_why_len=hygiene.max_why_len,
                py_only=hygiene.py_only,
                exclude_parts=hygiene.exclude_parts,
            )
            delta, skipped = diff_findings(
                cur_findings,
                base_findings,
                current_stats=cur_stats,
                base_stats=base_stats,
            )
            new_findings.extend(delta)
            excused += skipped
        if not new_findings:
            return None
        details = clip_tail("\n".join(item.format() for item in new_findings), self._spec.output_chars)
        note = f"новые: {len(new_findings)}" + (
            f", старых на базе пропущено: {excused}" if excused else ""
        )
        return f"страж гигиены красный ({note}):\n{details}"

    async def _checks(self) -> list[str]:
        spec = self._spec
        failures: list[str] = []
        for argv in spec.checks:
            scoped = await self._scoped_check_argv(argv)
            if scoped is None:
                continue
            result = await self._sandbox.exec(scoped, spec.command_timeout_s)
            if not result.ok:
                failure = await self._check_failure(scoped, result)
                if failure is not None:
                    failures.append(failure)
        hygiene_failure = await self._hygiene_failure()
        if hygiene_failure is not None:
            failures.append(hygiene_failure)
        return failures
