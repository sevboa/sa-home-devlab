from __future__ import annotations

from types import SimpleNamespace

import pytest

from sa_home_devlab import protocol
from sa_home_devlab.executor.agent_job_setup import read_rules
from sa_home_devlab.executor.routing import CatalogEntry, resolve_passport

RULE_FILES = {
    "AGENTS.md": "общие",
    "AGENTS.north.md": "для north",
    "zone/RULES.md": "зона",
    "zone/RULES.south.md": "зона для south",
}


class FilesOfBase:
    async def read_file(self, ref, name):
        text = RULE_FILES.get(name)
        return text.encode() if text else None


@pytest.mark.parametrize("from_specs_dir", [True, False])
@pytest.mark.parametrize(
    ("family", "texts"),
    [
        ("", ["общие", "зона"]),
        ("north", ["для north", "зона"]),
        ("south", ["общие", "зона для south"]),
        ("west", ["общие", "зона"]),
    ],
)
async def test_rule_file_of_the_model_family_replaces_the_common_one(
    tmp_path, family, texts, from_specs_dir
):
    for name, text in RULE_FILES.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
    project = SimpleNamespace(agent=SimpleNamespace(rules=["AGENTS.md", "zone/RULES.md", "absent.md"]))
    run = SimpleNamespace(mirror=FilesOfBase())
    specs_dir = tmp_path if from_specs_dir else None
    rules = await read_rules(run, project, "base/x", specs_dir, specs_dir, family)
    assert rules == list(zip(["AGENTS.md", "zone/RULES.md"], texts, strict=True))


@pytest.mark.parametrize(("sent", "family"), [({protocol.MODEL_FAMILY: "north"}, "north"), ({}, "")])
def test_family_from_the_catalog_reaches_the_passport(sent, family):
    entry = CatalogEntry.from_hub({protocol.MODEL_NAME: "m", protocol.MODEL_GATEWAY: "g", **sent})
    assert resolve_passport([entry]).family == family
