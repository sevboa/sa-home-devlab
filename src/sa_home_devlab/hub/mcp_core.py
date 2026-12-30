from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sa_home_devlab import protocol
from sa_home_devlab.hub.errors import HubError
from sa_home_devlab.hub.queue_jobs import BRANCH_TAIL_RE
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.hub.task_advisor import TaskAdvisor
from sa_home_devlab.hub.tool_texts import DEFAULT_TOOLS_LANG, Phrase, ToolTexts

JSON_TYPES: dict[str, type] = {"string": str, "integer": int, "boolean": bool, "array": list, "object": dict}
ARRAY_OF_STRINGS = {"type": "string"}


@dataclass(frozen=True)
class Context:
    store: HubStore
    client: str
    session: str = ""
    tools: tuple[str, ...] = ()
    content_dir: Path | None = None
    role: str = protocol.ROLE_CLIENT
    all_jobs: bool = False
    upstreams: dict[str, str] = field(default_factory=dict)
    tools_lang: str = DEFAULT_TOOLS_LANG
    advisor: TaskAdvisor | None = None

    def job_owner(self) -> str | None:
        return None if self.all_jobs else self.client


@dataclass(frozen=True)
class Param:
    name: str
    type: str
    required: bool = False
    items: dict[str, Any] | None = None


Handler = Callable[..., Awaitable[Any]]


@dataclass(frozen=True)
class Tool:
    name: str
    params: tuple[Param, ...]
    handler: Handler
    retired: dict[str, Phrase] = field(default_factory=dict)

    def description(self, texts: ToolTexts) -> str:
        return texts.render(texts.tool(self.name)["description"])

    def schema(self, texts: ToolTexts) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        for param in self.params:
            spec: dict[str, Any] = {
                "type": param.type,
                "description": texts.param(self.name, param.name),
            }
            if param.type == "array":
                spec["items"] = self.items_schema(param, texts)
            properties[param.name] = spec
        return {
            "type": "object",
            "properties": properties,
            "required": [p.name for p in self.params if p.required],
        }

    def items_schema(self, param: Param, texts: ToolTexts) -> dict[str, Any]:
        items: dict[str, Any] = dict(param.items or ARRAY_OF_STRINGS)
        if items["type"] != "object":
            return items
        items["properties"] = {
            name: {**spec, "description": texts.item(self.name, param.name, name)}
            if spec["type"] != "array"
            else spec
            for name, spec in items["properties"].items()
        }
        return items

    def check(self, arguments: dict[str, Any]) -> dict[str, Any]:
        known = {param.name: param for param in self.params}
        for name in arguments:
            if name in self.retired:
                raise HubError("retired_param", tool=self.name, hint=self.retired[name])
            if name not in known:
                raise HubError("unknown_param", tool=self.name, param=name, known=", ".join(known))
        for param in self.params:
            if param.required and param.name not in arguments:
                raise HubError("missing_param", tool=self.name, param=param.name)
        for name, value in arguments.items():
            param = known[name]
            expected = JSON_TYPES[param.type]
            bad = not isinstance(value, expected) or (param.type != "boolean" and isinstance(value, bool))
            if param.type == "array":
                item_type = JSON_TYPES[(param.items or ARRAY_OF_STRINGS)["type"]]
                bad = not isinstance(value, list) or not all(isinstance(v, item_type) for v in value)
            if bad:
                raise HubError("param_type", tool=self.name, param=name, type=param.type)
        return arguments


def check_ref_name(ref: str, what: str) -> None:
    if ref.startswith("-") or not BRANCH_TAIL_RE.fullmatch(ref):
        raise HubError("ref_name_invalid", field=what, ref=ref)
