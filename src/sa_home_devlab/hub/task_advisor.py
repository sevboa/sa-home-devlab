from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.config import DevlabAdvisorConfig
from sa_home_devlab.hub import repos
from sa_home_devlab.hub.epic_plan import PlanTask
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_advices import Advice
from sa_home_devlab.hub.task_parts import sources_of
from sa_home_devlab.hub.tool_texts import Phrase

log = logging.getLogger(__name__)

ADVISOR_CLIENT = "task-advisor"
MAX_ADVICES = 3
SOURCE_CHARS_MAX = 40_000
SOURCE_PATH_RE = re.compile(r"[\w./-]+\.(?:md|json|toml|txt)\b")
QUOTE_NOISE_RE = re.compile(r"[\s`*]+")


@dataclass(frozen=True)
class AdviceRequest:
    client: str
    project: str
    base_branch: str
    title: str
    tasks: Sequence[PlanTask]


@dataclass(frozen=True)
class AdviceOutcome:
    advice_id: str = ""
    advices: list[Advice] = field(default_factory=list)
    checks: list[str] = field(default_factory=list)
    warning: Phrase | None = None

    def view(self) -> dict[str, Any]:
        return {
            protocol.FIELD_ADVICE_ID: self.advice_id,
            protocol.FIELD_ADVICES: [asdict(advice) for advice in self.advices],
            protocol.FIELD_ADVICE_CHECKS: self.checks,
        }


def _tasks_text(tasks: Sequence[PlanTask]) -> str:
    blocks = []
    for index, task in enumerate(tasks):
        head = f"# Task {index}: {task.title}\nprofile: {task.profile}"
        if task.paths:
            head += f"\npaths: {', '.join(task.paths)}"
        if task.depends_on:
            head += f"\ndepends on tasks: {', '.join(map(str, task.depends_on))}"
        blocks.append(f"{head}\n\n{task.task}")
    return "\n\n".join(blocks)


def _plain(text: str) -> str:
    return QUOTE_NOISE_RE.sub(" ", text).strip().lower()


def _read_prompt(prompt_file: str) -> str:
    return Path(prompt_file).expanduser().read_text(encoding="utf-8")


def parse_answer(answer: str, shown: str) -> tuple[list[Advice], list[str]]:
    data = json.loads(answer[answer.index("{") : answer.rindex("}") + 1])
    known = _plain(shown)
    advices = []
    for defect in data["defects"]:
        quote, why, fix = (str(defect.get(name) or "").strip() for name in ("quote", "why", "fix"))
        if why and _plain(quote) and _plain(quote) in known:
            advices.append(Advice(quote, why, fix))
    return advices[:MAX_ADVICES], [str(check) for check in data.get("verify") or []]


class TaskAdvisor:
    def __init__(self, config: DevlabAdvisorConfig, store: HubStore) -> None:
        self._config = config
        self._store = store

    async def _sources(self, request: AdviceRequest) -> str:
        paths = dict.fromkeys(
            path for task in request.tasks for path in SOURCE_PATH_RE.findall(sources_of(task.task))
        )
        blocks: list[str] = []
        left = SOURCE_CHARS_MAX
        for path in paths:
            try:
                text = await repos.show_file(
                    self._store.git_root, request.project, protocol.HEADS_REF_PREFIX + request.base_branch, path
                )
            except HubError:
                continue
            if len(text) <= left:
                blocks.append(f"# Source {path}\n\n{text}")
                left -= len(text)
        return "\n\n".join(blocks)

    async def _ask(self, request: AdviceRequest, prompt: str) -> tuple[str, str]:
        queue = self._store.queue
        job = await queue.submit_ask(
            ADVISOR_CLIENT,
            request.project,
            self._config.model,
            prompt,
            request_params=self._config.request_params,
        )
        job = await queue.events.wait_terminal(job.id, self._config.wait_s)
        if job.status not in protocol.TERMINAL_STATUSES:
            with contextlib.suppress(HubError):
                await queue.post_from_client(ADVISOR_CLIENT, job.id, protocol.MSG_STOP, {}, observe=False)
            return job.id, ""
        message = await queue.lookup.last_message(job.id, protocol.MSG_DONE)
        return job.id, str(message.payload.get(protocol.PAYLOAD_TEXT) or "") if message else ""

    async def advise(self, request: AdviceRequest) -> AdviceOutcome:
        if not self._config.model or request.project not in self._config.projects:
            return AdviceOutcome()
        ask_models = {
            entry[protocol.MODEL_NAME]
            for entry in await self._store.models()
            if entry.get(protocol.MODEL_KIND) != protocol.MODEL_KIND_EXTERNAL
        }
        if self._config.model not in ask_models:
            return AdviceOutcome(warning=Phrase("advice_absent"))
        try:
            instruction = await asyncio.to_thread(_read_prompt, self._config.prompt_file)
        except OSError as exc:
            log.warning("Промпт советчика постановки не читается: %s", exc)
            return AdviceOutcome(warning=Phrase("advice_absent"))
        shown = "\n\n".join(filter(None, (await self._sources(request), _tasks_text(request.tasks))))
        advice_id, answer = await self._ask(request, f"{instruction.rstrip()}\n\n{shown}")
        try:
            advices, checks = parse_answer(answer, shown)
        except (ValueError, KeyError, TypeError, AttributeError):
            return AdviceOutcome(warning=Phrase("advice_absent"))
        if advices:
            await self._store.advices.add(
                advice_id, request.client, request.project, request.title, advices
            )
        return AdviceOutcome(advice_id, advices, checks)
