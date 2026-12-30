from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Protocol

from sa_home_devlab import protocol
from sa_home_devlab.hub.task_parts import LONG_TASK_COUNTED, goal_of
from sa_home_devlab.hub.tool_texts import Phrase

TESTS_DIR = "tests"
TEST_FILE_PATTERN = "test_*.py"


@dataclass(frozen=True)
class PlanTask:
    title: str
    task: str
    model: str
    profile: str = protocol.DEFAULT_PROFILE
    paths: tuple[str, ...] = ()
    depends_on: tuple[int, ...] = field(default_factory=tuple)


def plan_test_files(paths: Collection[str]) -> list[str]:
    result = []
    for path in paths:
        pure = PurePosixPath(path)
        if pure.parts[:1] == (TESTS_DIR,) and fnmatchcase(pure.name, TEST_FILE_PATTERN):
            result.append(path)
    return result


class Planned(Protocol):
    @property
    def profile(self) -> str: ...

    @property
    def paths(self) -> Sequence[str]: ...


def _transitive_deps(tasks: Sequence[Planned], index: int) -> set[int]:
    result: set[int] = set()
    stack = list(tasks[index].depends_on)
    while stack:
        dep = stack.pop()
        if dep not in result:
            result.add(dep)
            stack.extend(tasks[dep].depends_on)
    return result


def later_test_files(tasks: Sequence[Planned], index: int) -> list[str]:
    deps = _transitive_deps(tasks, index)
    own = {path for i in {index} | deps for path in tasks[i].paths}
    served = {
        dep
        for k in range(index)
        if tasks[k].profile != protocol.PROFILE_TESTER
        for dep in _transitive_deps(tasks, k)
    }
    skipped = [
        path
        for j, task in enumerate(tasks)
        if j > index
        or (task.profile == protocol.PROFILE_TESTER and j not in deps and j not in served)
        for path in plan_test_files(task.paths)
    ]
    return [path for path in dict.fromkeys(skipped) if path not in own]


def epic_test_files(tasks: Sequence[Planned]) -> list[str]:
    return list(dict.fromkeys(path for task in tasks for path in plan_test_files(task.paths)))


def tester_locked_files(tasks: Sequence[Planned], index: int) -> list[str]:
    if tasks[index].profile == protocol.PROFILE_TESTER:
        return []
    own = set(tasks[index].paths)
    earlier = [
        path
        for task in tasks[:index]
        if task.profile == protocol.PROFILE_TESTER
        for path in task.paths
    ]
    return [path for path in dict.fromkeys(earlier) if path not in own]


def open_returned_test(
    task_text: str, paths: Sequence[str], remark: str
) -> tuple[str, list[str]]:
    returned = remark.splitlines()[0].strip()
    is_test_file = fnmatchcase(PurePosixPath(returned).name, TEST_FILE_PATTERN)
    if not is_test_file or returned in paths:
        return task_text, list(paths)
    opened = protocol.ALLOWED_PATHS_MARK.sub(
        lambda mark: f"{mark.group(0)} `{returned}`,", task_text, count=1
    )
    return opened, [*paths, returned]


def parse_red_tests(summary: str) -> list[str]:
    lines = summary.splitlines()
    if protocol.RED_TESTS_MARKER not in lines:
        return []
    tail = lines[lines.index(protocol.RED_TESTS_MARKER) + 1 :]
    items = []
    for line in tail:
        if not line.startswith(protocol.RED_TESTS_ITEM):
            break
        items.append(line[len(protocol.RED_TESTS_ITEM) :].strip())
    return [item for item in items if item]


def red_tests_note(tests: Sequence[str]) -> str:
    if not tests:
        return ""
    body = "\n".join(protocol.RED_TESTS_ITEM + test for test in tests)
    return (
        "\n\n**Проверка:** тесты тестера, сейчас красные, после твоей правки проходят:\n"
        f"{body}\n"
        "Тест не меняй; если считаешь, что он расходится с поведением из задачи, спроси.\n"
    )


def _label(index: int, task: PlanTask) -> Phrase:
    if task.title:
        return Phrase("task_label", index=index, title=task.title)
    return Phrase("task_label_untitled", index=index)


def _length_reasons(tasks: Sequence[PlanTask]) -> list[Phrase]:
    return [
        Phrase(
            "plan_task_too_long",
            label=_label(i, t),
            length=len(t.task),
            limit=protocol.TASK_LONG_CHARS,
            counted=LONG_TASK_COUNTED,
        )
        for i, t in enumerate(tasks)
        if len(t.task) > protocol.TASK_LONG_CHARS
    ]


def _path_reasons(tasks: Sequence[PlanTask]) -> list[Phrase]:
    reasons = []
    for i, t in enumerate(tasks):
        if not t.paths:
            reasons.append(Phrase("plan_paths_empty", label=_label(i, t)))
            continue
        for path in t.paths:
            pure = PurePosixPath(path)
            if not path.strip() or pure.is_absolute() or ".." in pure.parts:
                reasons.append(Phrase("plan_path_invalid", label=_label(i, t), path=path))
    return reasons


def _graph_reasons(tasks: Sequence[PlanTask]) -> list[Phrase]:
    reasons = []
    valid: dict[int, list[int]] = {}
    for i, t in enumerate(tasks):
        valid[i] = []
        for dep in t.depends_on:
            if not 0 <= dep < len(tasks):
                reasons.append(Phrase("plan_dependency_missing", label=_label(i, t), dependency=dep))
            else:
                valid[i].append(dep)
                if dep > i:
                    reasons.append(Phrase("plan_forward_reference", label=_label(i, t), dependency=dep))
    reasons.extend(Phrase("plan_cycle", label=_label(i, tasks[i]), index=i) for i in _in_cycle(valid))
    return reasons


def _in_cycle(graph: dict[int, list[int]]) -> list[int]:
    cyclic = []
    for start in list(graph.keys()):
        seen: set[int] = set()
        stack = list(graph[start])
        while stack:
            node = stack.pop()
            if node == start:
                cyclic.append(start)
                break
            if node not in seen:
                seen.add(node)
                stack.extend(graph.get(node, ()))
    return cyclic


def _test_reasons(tasks: Sequence[PlanTask], existing: Collection[str]) -> list[Phrase]:
    reasons = []
    owner: dict[str, tuple[int, str]] = {}
    existing_by_name: dict[str, set[str]] = {}
    for path in existing:
        existing_by_name.setdefault(PurePosixPath(path).name, set()).add(path)
    for i, t in enumerate(tasks):
        for path in dict.fromkeys(plan_test_files(t.paths)):
            name = PurePosixPath(path).name
            if name in owner and owner[name][0] != i:
                reasons.append(
                    Phrase(
                        "plan_test_file_twice",
                        name=name,
                        first_index=owner[name][0],
                        first_path=owner[name][1],
                        index=i,
                        path=path,
                    )
                )
            owner.setdefault(name, (i, path))
            clash = existing_by_name.get(name, set()) - {path}
            if clash and path not in existing:
                reasons.append(
                    Phrase(
                        "plan_test_file_exists",
                        label=_label(i, t),
                        name=name,
                        existing=", ".join(sorted(clash)),
                    )
                )
    return reasons


def neighbors_note(tasks: Sequence[PlanTask], index: int) -> str:
    if len(tasks) <= 1:
        return ""
    lines = ["**Остальные задачи эпика:**"]
    for i, t in enumerate(tasks):
        if i == index:
            continue
        lines.append(f"- задача {i} ({t.title or 'без названия'}): {goal_of(t.task)}")
    return "\n\n" + "\n".join(lines) + "\n"


def check_plan(tasks: Sequence[PlanTask], existing_tests: Collection[str] = ()) -> list[Phrase]:
    return [
        *_length_reasons(tasks),
        *_graph_reasons(tasks),
        *_path_reasons(tasks),
        *_test_reasons(tasks, existing_tests),
    ]
