from __future__ import annotations

import logging
from dataclasses import replace
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from sa_home_devlab import protocol as S
from sa_home_devlab.agent.prompt import build_system, reminder_for
from sa_home_devlab.agent.prompt_texts import use_prompt_texts
from sa_home_devlab.agent.remote import REMOTE_R1
from sa_home_devlab.agent.sandbox import LocalSandbox
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.tools import ToolBox
from sa_home_devlab.config import DevlabModelConfig, DevlabProfileConfig
from sa_home_devlab.executor import agent_job_setup
from sa_home_devlab.executor.agent_job_setup import ModelUnavailable
from sa_home_devlab.executor.agent_state import JobRun
from sa_home_devlab.executor.agent_worker import AgentSettings, AgentWorker
from sa_home_devlab.executor.routing import CatalogEntry, ModelPassport, resolve_passport
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.models.gateway import Gateway
from sa_home_devlab.wire import Job
from tests.unit.support.agent_fakes import fake_prompt

TODAY = date(2026, 12, 21)
COMMANDS = ("ruff check",)
RULES = [("rules.md", "rule text")]

PROFILES = {
    "tester": dict(code_mode=True, prompt_lang="en", prompt_style="cb_v5", remote_style="r3"),
    "architect": dict(code_mode=True, prompt_lang="en", prompt_style="cb_v5", remote_style="r3"),
    "executor": dict(code_mode=True, prompt_lang="en", prompt_style="cb_v5", remote_style="r1"),
    "translator": dict(code_mode=True, prompt_lang="en", prompt_style="cb_v5", remote_style="r3"),
    "missing": None,
}

CODE_EN_R3_SYS = (
    "<code/en/r3-intro>\n\n## Setting\n<code/en/setting> 2026-12-21 `ruff check`\n\n"
    "Project rules (mandatory):\n\n=== rules.md ===\nrule text"
)
CODE_EN_R1_SYS = (
    "<code/en/r1-intro>\n\n## Setting\n<code/en/setting> 2026-12-21 `ruff check`\n\n"
    "Project rules (mandatory):\n\n=== rules.md ===\nrule text"
)
CODE_EN_CB5_SYS = (
    "<code/en/cb_v5-intro>\n\n## Setting\n<code/en/setting> 2026-12-21 `ruff check`\n\n"
    "Project rules (mandatory):\n\n=== rules.md ===\nrule text"
)
CUSTOM_SYS = (
    "<custom-intro>\n\n## Setting\n<code/en/setting> 2026-12-21 `ruff check`\n\n"
    "Project rules (mandatory):\n\n=== rules.md ===\nrule text"
)
PLAIN_SYS = "<plain/intro>\n\nПравила проекта (обязательны):\n\n=== rules.md ===\nrule text"
ALT_SYS = (
    "<glm/intro>\n\n## Обстановка\n<glm/setting> 2026-12-21 `ruff check`\n\n"
    "Правила проекта (обязательны):\n\n=== rules.md ===\nrule text"
)

GOLDEN_SNAPSHOTS = [
    ("tester", False, "std", "r3", "r3", CODE_EN_R3_SYS, "<code/en/r3-reminder>"),
    ("tester", False, "glm", "r1", "cb_v5", CODE_EN_CB5_SYS, "<code/en/cb_v5-reminder>"),
    ("tester", True, "std", "r3", "r3", CUSTOM_SYS, "<custom-reminder>"),
    ("tester", True, "glm", "r1", "cb_v5", CUSTOM_SYS, "<custom-reminder>"),
    ("architect", False, "std", "r3", "r3", CODE_EN_R3_SYS, "<code/en/r3-reminder>"),
    ("architect", False, "glm", "r1", "cb_v5", CODE_EN_CB5_SYS, "<code/en/cb_v5-reminder>"),
    ("architect", True, "std", "r3", "r3", CUSTOM_SYS, "<custom-reminder>"),
    ("architect", True, "glm", "r1", "cb_v5", CUSTOM_SYS, "<custom-reminder>"),
    ("executor", False, "std", "r1", "cb_v5", CODE_EN_R1_SYS, "<code/en/r1-reminder>"),
    ("executor", False, "glm", "r1", "cb_v5", CODE_EN_CB5_SYS, "<code/en/cb_v5-reminder>"),
    ("executor", True, "std", "r1", "cb_v5", CUSTOM_SYS, "<custom-reminder>"),
    ("executor", True, "glm", "r1", "cb_v5", CUSTOM_SYS, "<custom-reminder>"),
    ("translator", False, "std", "r3", "r3", CODE_EN_R3_SYS, "<code/en/r3-reminder>"),
    ("translator", False, "glm", "r1", "cb_v5", CODE_EN_CB5_SYS, "<code/en/cb_v5-reminder>"),
    ("translator", True, "std", "r3", "r3", CUSTOM_SYS, "<custom-reminder>"),
    ("translator", True, "glm", "r1", "cb_v5", CUSTOM_SYS, "<custom-reminder>"),
    ("missing", False, "std", "r3", "r3", PLAIN_SYS, "<plain/reminder>"),
    ("missing", False, "glm", "r3", "r3", ALT_SYS, "<glm/reminder>"),
    ("missing", True, "std", "r3", "r3", PLAIN_SYS, "<plain/reminder>"),
    ("missing", True, "glm", "r3", "r3", ALT_SYS, "<glm/reminder>"),
]


@pytest.mark.parametrize(
    ("code_mode", "lang", "prompt_style", "remote_style", "passport", "exp_remote", "exp_chat", "exp_intro", "exp_rem", "exp_setting"),
    [
        (True, "ru", "cb_v5", "r1", ("plain", False, False), "r1", "cb_v5", "<code/en/r1-intro>", "<code/en/r1-reminder>", "<code/en/setting>"),
        (True, "ru", "cb_v3", "r1", ("plain", False, False), "r1", "cb_v3", "<code/ru/r1-intro>", "<code/ru/r1-reminder>", "<code/ru/setting>"),
        (True, "ru", "cb_v5", "r2", ("plain", False, False), "r2", "r2", "<code/ru/r2-intro>", "<code/ru/r2-reminder>", "<code/ru/setting>"),
        (True, "ru", "cb_v5", "r3", ("plain", False, False), "r3", "r3", "<code/en/r3-intro>", "<code/en/r3-reminder>", "<code/ru/setting>"),
        (True, "ru", "cb_v5", "r3", ("glm", True, True), "r1", "cb_v5", "<code/en/cb_v5-intro>", "<code/en/cb_v5-reminder>", "<code/en/setting>"),
        (True, "ru", "cb_v3", "r3", ("glm", True, True), "r1", "cb_v3", "<code/ru/cb_v3-intro>", "<code/ru/cb_v3-reminder>", "<code/ru/setting>"),
        (False, "ru", "cb_v5", "r3", ("plain", False, False), "r3", "r3", "<plain/intro>", "<plain/reminder>", None),
        (False, "ru", "cb_v5", "r3", ("glm", True, True), "r1", "cb_v5", "<glm/intro>", "<glm/reminder>", "<glm/setting>"),
    ],
)
def test_style_resolution_table(
    code_mode,
    lang,
    prompt_style,
    remote_style,
    passport,
    exp_remote,
    exp_chat,
    exp_intro,
    exp_rem,
    exp_setting,
):
    prompt_set, include_setting, use_prompt_style = passport
    effective_remote = REMOTE_R1 if use_prompt_style else remote_style
    spec = AgentSpec(
        code_mode=code_mode,
        prompt_lang=lang,
        prompt_style=prompt_style,
        remote_style=effective_remote,
        prompt_set=prompt_set,
        include_setting=include_setting,
        use_prompt_style=use_prompt_style,
    )
    assert spec.remote_style == exp_remote
    assert spec.chat_style == exp_chat
    system = build_system(
        RULES,
        COMMANDS,
        today=TODAY,
        code_mode=spec.code_mode,
        lang=spec.prompt_lang,
        style=spec.chat_style,
        prompt_set=spec.prompt_set,
        include_setting=spec.include_setting,
        use_prompt_style=spec.use_prompt_style,
    )
    reminder = reminder_for(
        spec.code_mode,
        spec.prompt_lang,
        spec.chat_style,
        prompt_set=spec.prompt_set,
        use_prompt_style=spec.use_prompt_style,
    )
    assert system.startswith(exp_intro)
    assert reminder == exp_rem
    if exp_setting is None:
        assert "setting>" not in system
    else:
        assert exp_setting in system


@pytest.mark.parametrize(
    ("profile_name", "with_files", "model_kind", "exp_remote", "exp_chat", "exp_system", "exp_reminder"),
    GOLDEN_SNAPSHOTS,
)
def test_golden_prompt_snapshots_match_baseline(
    profile_name, with_files, model_kind, exp_remote, exp_chat, exp_system, exp_reminder
):
    passport = (
        ModelPassport(prompt_set="glm", include_setting=True, use_prompt_style=True)
        if model_kind == "glm"
        else ModelPassport()
    )
    prof = PROFILES[profile_name]
    spec = AgentSpec()
    if prof is not None:
        spec = replace(
            spec,
            code_mode=prof["code_mode"],
            prompt_lang=prof["prompt_lang"],
            prompt_style=prof["prompt_style"],
            remote_style=REMOTE_R1 if passport.use_prompt_style else prof["remote_style"],
        )
    spec = replace(
        spec,
        prompt_set=passport.prompt_set,
        include_setting=passport.include_setting,
        use_prompt_style=passport.use_prompt_style,
    )
    intro = "<custom-intro>" if (with_files and prof is not None) else None
    custom_rem = "<custom-reminder>" if (with_files and prof is not None) else None
    system = build_system(
        RULES,
        COMMANDS,
        today=TODAY,
        code_mode=spec.code_mode,
        lang=spec.prompt_lang,
        style=spec.chat_style,
        intro=intro,
        prompt_set=spec.prompt_set,
        include_setting=spec.include_setting,
        use_prompt_style=spec.use_prompt_style,
    )
    tools = ToolBox(LocalSandbox(Path(".")), spec).definitions if spec.code_mode else []
    has_exec = any(t.get("function", {}).get("name") == "execute" for t in tools)
    if custom_rem is not None and (has_exec or not tools):
        reminder = custom_rem
    else:
        lang = spec.prompt_lang if has_exec else "ru"
        reminder = reminder_for(
            has_exec,
            lang,
            spec.chat_style,
            prompt_set=spec.prompt_set,
            use_prompt_style=spec.use_prompt_style,
        )
    assert spec.remote_style == exp_remote
    assert spec.chat_style == exp_chat
    assert system == exp_system
    assert reminder == exp_reminder


def test_prompts_are_invariant_to_model_name():
    names = ("alpha", "glm-test", "custom-model-a")
    default_entries = [
        CatalogEntry(name=name, gateway="gw-a", url="http://gw") for name in names
    ]
    results = set()
    for entry in default_entries:
        system = build_system(
            RULES,
            COMMANDS,
            today=TODAY,
            code_mode=False,
            prompt_set=entry.prompt_set,
            include_setting=entry.include_setting,
            use_prompt_style=entry.use_prompt_style,
        )
        rem = reminder_for(
            False,
            prompt_set=entry.prompt_set,
            use_prompt_style=entry.use_prompt_style,
        )
        results.add((system, rem))
    assert len(results) == 1
    assert results == {(PLAIN_SYS, "<plain/reminder>")}

    custom = CatalogEntry(
        name="custom-model",
        gateway="gw-a",
        url="http://gw",
        prompt_set="glm",
        include_setting=True,
        use_prompt_style=True,
    )
    assert (
        build_system(
            RULES,
            COMMANDS,
            today=TODAY,
            code_mode=False,
            prompt_set=custom.prompt_set,
            include_setting=custom.include_setting,
            use_prompt_style=custom.use_prompt_style,
        )
        == ALT_SYS
    )
    assert (
        reminder_for(
            False,
            prompt_set=custom.prompt_set,
            use_prompt_style=custom.use_prompt_style,
        )
        == "<glm/reminder>"
    )
    assert (
        build_system(
            RULES,
            COMMANDS,
            today=TODAY,
            code_mode=True,
            lang="ru",
            style="cb_v3",
            prompt_set=custom.prompt_set,
            include_setting=custom.include_setting,
            use_prompt_style=custom.use_prompt_style,
        ).startswith("<code/ru/cb_v3-intro>")
    )


def test_model_config_and_catalog_roundtrip():
    assert DevlabModelConfig().prompt_set == "plain"
    assert DevlabModelConfig().include_setting is False
    assert DevlabModelConfig().use_prompt_style is False
    assert DevlabModelConfig(prompt_set="alt_set-1").prompt_set == "alt_set-1"
    for bad in ("", "../etc", "BadName", "a/b"):
        with pytest.raises(ValidationError):
            DevlabModelConfig(prompt_set=bad)

    old_entry = CatalogEntry.from_hub({S.MODEL_NAME: "m1", S.MODEL_GATEWAY: "gw-a"})
    assert (old_entry.prompt_set, old_entry.include_setting, old_entry.use_prompt_style) == (
        "plain",
        False,
        False,
    )
    new_entry = CatalogEntry.from_hub(
        {
            S.MODEL_NAME: "m2",
            S.MODEL_GATEWAY: "gw-a",
            S.MODEL_PROMPT_SET: "glm",
            S.MODEL_INCLUDE_SETTING: True,
            S.MODEL_USE_PROMPT_STYLE: True,
        }
    )
    assert (new_entry.prompt_set, new_entry.include_setting, new_entry.use_prompt_style) == (
        "glm",
        True,
        True,
    )


async def test_gateway_heartbeat_emits_non_default_passport():
    custom_spec = DevlabModelConfig(
        kind="openai",
        base_url="http://model",
        prompt_set="glm",
        include_setting=True,
        use_prompt_style=True,
    )
    default_spec = DevlabModelConfig(kind="openai", base_url="http://model")
    gateway = Gateway(
        backends={
            "alt": SimpleNamespace(spec=custom_spec, loaded=lambda: None),
            "std": SimpleNamespace(spec=default_spec, loaded=lambda: None),
        },
        ledger=SimpleNamespace(),
        hub=SimpleNamespace(),
        windows={},
        url="http://gw",
    )
    body = await gateway.heartbeat_body()
    by_name = {entry[S.MODEL_NAME]: entry for entry in body[S.FIELD_MODELS]}
    assert by_name["alt"][S.MODEL_PROMPT_SET] == "glm"
    assert by_name["alt"][S.MODEL_INCLUDE_SETTING] is True
    assert by_name["alt"][S.MODEL_USE_PROMPT_STYLE] is True
    assert S.MODEL_PROMPT_SET not in by_name["std"]
    assert S.MODEL_INCLUDE_SETTING not in by_name["std"]
    assert S.MODEL_USE_PROMPT_STYLE not in by_name["std"]


class _StaticCatalog:
    def __init__(self, entries: list[CatalogEntry]) -> None:
        self._entries = entries

    async def names(self, kind: str = "any") -> list[str]:
        return [entry.name for entry in self._entries]

    async def entries(self, model: str, fresh: bool = False) -> list[CatalogEntry]:
        return list(self._entries)


def _job(model: str = "m-custom") -> Job:
    return Job(
        id="j1",
        kind=S.JOB_KIND_AGENT,
        project="demo",
        client="c1",
        model=model,
        task="task",
        base_branch="main",
        priority=0,
        status=S.STATUS_RUNNING,
        executor="ex1",
        created="2026-12-21T00:00:00+00:00",
        started="2026-12-21T00:00:00+00:00",
        finished=None,
        tokens=0,
        cost_usd=0.0,
        params={},
    )


@pytest.mark.parametrize(
    ("include_setting", "missing_key"),
    [(False, "noset/intro"), (True, "noset/setting")],
)
async def test_missing_prompt_set_fails_before_sandbox(
    tmp_path, include_setting, missing_key, monkeypatch
):
    def reader(key: str) -> str:
        if key.endswith(f"{missing_key}.md"):
            raise FileNotFoundError(key)
        return fake_prompt(key)

    use_prompt_texts(reader)
    sandbox_called = False

    def bad_sandbox(_req):
        nonlocal sandbox_called
        sandbox_called = True
        raise AssertionError("sandbox must not be created")

    fake_repo = SimpleNamespace(
        base="main",
        open=AsyncMock(),
    )
    fake_mirror = SimpleNamespace(read_file=AsyncMock(return_value=b""))
    settings = AgentSettings(
        hub_url="http://hub",
        token="tok",
        work_dir=tmp_path,
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
    )
    catalog = _StaticCatalog(
        [
            CatalogEntry(
                name="m-custom",
                gateway="gw-a",
                url="http://gw",
                remote=False,
                prompt_set="noset",
                include_setting=include_setting,
            )
        ]
    )
    worker = AgentWorker(
        SimpleNamespace(),
        lambda *args: None,
        bad_sandbox,
        settings,
        catalog,
    )
    monkeypatch.setattr(agent_job_setup, "make_repo", lambda _run, _push_interval_s: fake_repo)
    run = JobRun(_job(), tmp_path, fake_mirror)
    try:
        with pytest.raises(ModelUnavailable, match="noset"):
            await worker._execute(run)
        assert not sandbox_called
    finally:
        use_prompt_texts(fake_prompt)


async def test_conflicting_gateway_passports_warn_and_pick_first_gateway(tmp_path, caplog):
    store = HubStore(tmp_path)
    await store.open()
    try:
        token_a = await store.issue_token("gw-a", S.ROLE_GATEWAY)
        token_b = await store.issue_token("gw-b", S.ROLE_GATEWAY)
        pa = await store.authenticate(token_a)
        pb = await store.authenticate(token_b)
        assert pa is not None and pb is not None
        await store.heartbeat(
            pa,
            {
                S.FIELD_URL: "http://a",
                S.FIELD_MODELS: [
                    {
                        S.MODEL_NAME: "shared",
                        S.MODEL_PROMPT_SET: "plain",
                        S.MODEL_INCLUDE_SETTING: False,
                        S.MODEL_USE_PROMPT_STYLE: False,
                    }
                ],
            },
        )
        await store.heartbeat(
            pb,
            {
                S.FIELD_URL: "http://b",
                S.FIELD_MODELS: [
                    {
                        S.MODEL_NAME: "shared",
                        S.MODEL_PROMPT_SET: "glm",
                        S.MODEL_INCLUDE_SETTING: True,
                        S.MODEL_USE_PROMPT_STYLE: True,
                    }
                ],
            },
        )
        with caplog.at_level(logging.WARNING):
            raw = await store.models(with_urls=True)
        assert any("shared" in rec.message and "gw-a" in rec.message and "gw-b" in rec.message for rec in caplog.records)
        entries = [CatalogEntry.from_hub(item) for item in raw]
        expected = ModelPassport(prompt_set="plain", include_setting=False, use_prompt_style=False)
        assert resolve_passport(entries) == expected
        assert resolve_passport(list(reversed(entries))) == expected
    finally:
        await store.close()


async def test_missing_prompt_set_allowed_in_code_mode(tmp_path, monkeypatch):
    class _ReachedSandbox(RuntimeError):
        pass

    def reader(key: str) -> str:
        if key.endswith("noset/intro.md"):
            raise FileNotFoundError(key)
        return fake_prompt(key)

    use_prompt_texts(reader)
    sandbox_called = False

    def spy_sandbox(_req):
        nonlocal sandbox_called
        sandbox_called = True
        raise _ReachedSandbox()

    fake_repo = SimpleNamespace(base="main", open=AsyncMock(), workdir=tmp_path)
    fake_mirror = SimpleNamespace(read_file=AsyncMock(return_value=b""))
    settings = AgentSettings(
        hub_url="http://hub",
        token="tok",
        work_dir=tmp_path,
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
        profiles={"coder": DevlabProfileConfig(code_mode=True)},
    )
    catalog = _StaticCatalog(
        [
            CatalogEntry(
                name="m-custom",
                gateway="gw-a",
                url="http://gw",
                remote=False,
                prompt_set="noset",
                include_setting=True,
            )
        ]
    )
    worker = AgentWorker(
        SimpleNamespace(),
        lambda *args: None,
        spy_sandbox,
        settings,
        catalog,
    )
    monkeypatch.setattr(agent_job_setup, "make_repo", lambda _run, _push_interval_s: fake_repo)
    worker._warn_closed_tracked = AsyncMock()
    monkeypatch.setattr(agent_job_setup, "baseline", AsyncMock(return_value="base-sha"))
    job = replace(_job(), params={S.PARAM_PROFILE: "coder"})
    run = JobRun(job, tmp_path, fake_mirror)
    try:
        with pytest.raises(_ReachedSandbox):
            await worker._execute(run)
        assert sandbox_called
    finally:
        use_prompt_texts(fake_prompt)
