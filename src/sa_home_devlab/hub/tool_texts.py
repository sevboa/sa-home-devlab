from __future__ import annotations

import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from string import Template
from typing import Any

TEXTS_DIR = Path(__file__).parent / "resources"
TOOLS_LANGS = ("en", "ru")
DEFAULT_TOOLS_LANG = "en"
LOG_LANG = "ru"


@cache
def load_catalog(lang: str) -> dict[str, Any]:
    if lang not in TOOLS_LANGS:
        raise ValueError(f"tools_lang: {lang!r}, expected one of {TOOLS_LANGS}")
    return tomllib.loads((TEXTS_DIR / f"tools.{lang}.toml").read_text(encoding="utf-8"))


class Phrase:
    def __init__(self, key: str, **values: object) -> None:
        self.key = key
        self.values = values

    def render(self, catalog: Mapping[str, Any]) -> str:
        template = catalog["errors"].get(self.key)
        if template is None:
            return self.key
        rendered = {name: render_value(catalog, value) for name, value in self.values.items()}
        return Template(template).substitute(rendered)

    def __str__(self) -> str:
        return self.render(load_catalog(LOG_LANG))


class Phrases:
    def __init__(self, items: Sequence[Phrase], separator: str) -> None:
        self.items = items
        self.separator = separator


def render_value(catalog: Mapping[str, Any], value: object) -> object:
    if isinstance(value, Phrase):
        return value.render(catalog)
    if isinstance(value, Phrases):
        return value.separator.join(item.render(catalog) for item in value.items)
    return value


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

    def phrase(self, phrase: Phrase) -> str:
        return phrase.render(self.catalog)

    def error(self, key: str, **values: object) -> str:
        return self.phrase(Phrase(key, **values))

    def resource(self, uri: str) -> Mapping[str, str]:
        return self.catalog["resources"][uri]

    def instructions(self) -> str:
        return self.render(self.catalog["instructions"])
