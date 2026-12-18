from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from string import Template
from typing import Any

TEXTS_DIR = Path(__file__).parent / "resources"
TOOLS_LANGS = ("en", "ru")
DEFAULT_TOOLS_LANG = "en"


@cache
def load_catalog(lang: str) -> dict[str, Any]:
    if lang not in TOOLS_LANGS:
        raise ValueError(f"tools_lang: {lang!r}, expected one of {TOOLS_LANGS}")
    return tomllib.loads((TEXTS_DIR / f"tools.{lang}.toml").read_text(encoding="utf-8"))


@dataclass(frozen=True)
class ToolTexts:
    catalog: Mapping[str, Any]
    values: Mapping[str, object]

    def render(self, text: str) -> str:
        return Template(text).substitute(self.values, forbidden=self.catalog["task_parts"]["forbidden"])

    def tool(self, name: str) -> Mapping[str, Any]:
        return self.catalog["tools"][name]

    def param(self, tool: str, param: str) -> str:
        return self.first_text(self.tool(tool).get("params", {}), param, f"{tool}.{param}")

    def item(self, tool: str, param: str, field: str) -> str:
        own = self.tool(tool).get("items", {}).get(param, {})
        return self.first_text(own, field, f"{tool}.{param}[].{field}")

    def first_text(self, own: Mapping[str, str], key: str, where: str) -> str:
        for table in (own, self.catalog["task_parts"], self.catalog["common"]):
            if key in table:
                return self.render(table[key])
        raise KeyError(f"no text for {where}")

    def error(self, key: str, **values: object) -> str:
        return Template(self.catalog["errors"][key]).substitute(values)

    def resource(self, uri: str) -> Mapping[str, str]:
        return self.catalog["resources"][uri]

    def instructions(self) -> str:
        return self.render(self.catalog["instructions"])
