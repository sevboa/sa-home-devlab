from __future__ import annotations

import ast
import json
import logging
import sys
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from sa_home_devlab import protocol
from sa_home_devlab.agent import textmode
from sa_home_devlab.agent import tools_script as tools_script_module
from sa_home_devlab.agent.adapters import (
    CALL_ADAPTERS,
    AdapterChat,
    BracketTextCallAdapter,
    CallAdapter,
    TextCallAdapter,
    ToolCallAdapter,
    parse_bracket_calls,
    resolve_call_adapter,
)
from sa_home_devlab.agent.loop_state import AgentResult, AgentStatus
from sa_home_devlab.agent.model import ModelReply, ToolCall
from sa_home_devlab.agent.prompt import build_system
from sa_home_devlab.agent.script import worker_argv
from sa_home_devlab.agent.spec import AgentSpec
from sa_home_devlab.agent.textmode import FUNCTIONS_HEAD, NO_CODE_TEXT, OBSERVATION, reply_code
from sa_home_devlab.agent.tools_base import TOOL_EXECUTE
from sa_home_devlab.config import DevlabModelConfig, DevlabProfileConfig
from sa_home_devlab.executor import agent_job_setup
from sa_home_devlab.executor import agent_worker as agent_worker_module
from sa_home_devlab.executor.agent_job_setup import ModelUnavailable, effective_call_adapter
from sa_home_devlab.executor.agent_state import JobRun
from sa_home_devlab.executor.agent_worker import AgentSettings, AgentWorker
from sa_home_devlab.executor.routing import CatalogEntry, ModelPassport, resolve_passport
from sa_home_devlab.hub.store import HubStore
from sa_home_devlab.models.gateway import Gateway
from sa_home_devlab.wire import Job
from tests.unit.support.agent_fakes import ScriptedChatModel, StaticCatalog
from tests.unit.test_devlab_agent import GREEN_TEST, make_loop

TOOLS = [{"type": "function", "function": {"name": TOOL_EXECUTE, "description": "def read(): ..."}}]
TODAY = date(2026, 12, 24)


@pytest.fixture(autouse=True)
def current_python(monkeypatch):
    monkeypatch.setattr(
        tools_script_module,
        "worker_argv",
        lambda config: worker_argv(config, python=sys.executable),
    )


def _text_reply(body: str) -> ModelReply:
    return ModelReply(body, tokens_in=50, tokens_out=10)


class _KwargsRecordingChat:
    def __init__(self, reply: ModelReply) -> None:
        self._reply = reply
        self.calls: list[tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]] = []

    async def complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        **kwargs: Any,
    ) -> ModelReply:
        self.calls.append((messages, tools, kwargs))
        return self._reply


def _job(model: str = "model-a", profile: str = "coder") -> Job:
    return Job(
        id="j1",
        kind=protocol.JOB_KIND_AGENT,
        project="demo",
        client="c1",
        model=model,
        task="task",
        base_branch="main",
        priority=0,
        status=protocol.STATUS_RUNNING,
        executor="ex1",
        created="2026-12-24T00:00:00+00:00",
        started="2026-12-24T00:00:00+00:00",
        finished=None,
        tokens=0,
        cost_usd=0.0,
        params={protocol.PARAM_PROFILE: profile},
    )


def test_call_adapter_registry_resolve_and_format_hints():
    assert set(CALL_ADAPTERS) == {
        protocol.CALL_ADAPTER_TOOL,
        protocol.CALL_ADAPTER_TEXT,
        protocol.CALL_ADAPTER_TEXT_BRACKET,
    }
    for name in (
        protocol.CALL_ADAPTER_TOOL,
        protocol.CALL_ADAPTER_TEXT,
        protocol.CALL_ADAPTER_TEXT_BRACKET,
    ):
        adapter: CallAdapter = resolve_call_adapter(name)
        assert adapter is CALL_ADAPTERS[name]
        assert adapter.name == name
        hint_en = adapter.format_hint("en")
        hint_ru = adapter.format_hint("ru")
        assert hint_en.strip()
        assert hint_ru.strip()
        assert hint_en != hint_ru
        if name == protocol.CALL_ADAPTER_TOOL:
            assert "execute" in hint_en
            assert "execute" in hint_ru
        else:
            assert "Thought:" in hint_en
            assert "Thought:" in hint_ru
            assert "```python" in hint_en
            assert "```python" in hint_ru
            assert OBSERVATION in hint_en
            assert OBSERVATION in hint_ru

    with pytest.raises(ValueError, match="unknown"):
        resolve_call_adapter("unknown")


def test_text_hints_match_no_code_contract_and_drop_dead_protocol_symbols():
    hint_en = TextCallAdapter().format_hint("en")
    for text in (hint_en, NO_CODE_TEXT):
        assert "Thought:" in text
        assert "python" in text
        assert "one" in text

    bracket_adapter = BracketTextCallAdapter()
    for lang in ("en", "ru"):
        hint = bracket_adapter.format_hint(lang)
        assert "[TOOL_CALLS]" not in hint
        assert "[ARGS]" not in hint

    assert not hasattr(textmode, "PROTOCOL_TEXT")
    assert not hasattr(textmode, "TextProtocolChat")


async def test_tool_call_adapter_leaves_request_reply_and_omitted_extra_untouched():
    adapter = ToolCallAdapter()
    messages = [{"role": "system", "content": "rules"}, {"role": "user", "content": "go"}]
    extra = {"temperature": 0.25}
    prepared = adapter.prepare_request(messages, TOOLS, extra)
    assert prepared.messages is messages
    assert prepared.tools is TOOLS
    assert prepared.extra is extra

    reply = _text_reply("ok")
    assert adapter.parse_reply(reply, 2) is reply

    recorder = _KwargsRecordingChat(reply)
    chat = AdapterChat(recorder, adapter)
    result = await chat.complete(messages, TOOLS)
    assert result is reply
    assert recorder.calls == [(messages, TOOLS, {})]

    result_with_extra = await chat.complete(messages, TOOLS, extra=extra)
    assert result_with_extra is reply
    assert recorder.calls[1] == (messages, TOOLS, {"extra": extra})


@pytest.mark.parametrize("adapter_cls", [TextCallAdapter, BracketTextCallAdapter])
async def test_text_adapters_send_empty_tools_and_observation_stop(adapter_cls):
    adapter = adapter_cls()
    messages = [
        {"role": "system", "content": "rules"},
        {"role": "user", "content": "task"},
        {
            "role": "assistant",
            "content": "Thought: inspect",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": TOOL_EXECUTE}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "ok"},
    ]
    prepared = adapter.prepare_request(messages, TOOLS)
    assert prepared.tools == []
    assert prepared.extra == {"stop": [OBSERVATION]}
    assert FUNCTIONS_HEAD in prepared.messages[0]["content"]
    assert "tool_calls" not in prepared.messages[2]
    assert prepared.messages[3] == {"role": "user", "content": f"{OBSERVATION}\nok"}

    prepared_extra = adapter.prepare_request(messages, TOOLS, {"temperature": 0.4})
    assert prepared_extra.extra == {"temperature": 0.4, "stop": [OBSERVATION]}

    inner = ScriptedChatModel(_text_reply("Thought: wait"))
    chat = AdapterChat(inner, adapter)
    await chat.complete(messages, TOOLS)
    assert inner.calls == [([], {"stop": [OBSERVATION]})]


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            'Thought: check report.\n'
            '[TOOL_CALLS]code_block_placeholder[ARGS]'
            '{"code": "print(\\"check\\")\\nprint(read(\\"src/app.py\\"))"}',
            'print("check")\nprint(read("src/app.py"))',
        ),
        (
            'Thought: audit complete.'
            '[TOOL_CALLS]code_block_placeholder[ARGS]'
            '{"code": "finish(\\"\\"\\"ВЕРДИКТ: доработать\\n\\n'
            '1. TESTS — missing boundary case\\"\\"\\")"}',
            'finish("""ВЕРДИКТ: доработать\n\n1. TESTS — missing boundary case""")',
        ),
        ('Thought: list files.[TOOL_CALLS]code_block_placeholder=""}', None),
        ('[TOOL_CALLS]code_block_placeholder[ARGS]{"code": "print(1', None),
        ('[ARGS]{"code": "print(1)"}', "print(1)"),
        (
            '[TOOL_CALLS]code_block_placeholder[ARGS]'
            '{"code": "data = {\\"a\\": {\\"b\\": 1}}\\nprint(f\\"{data[\'a\'][\'b\']}\\")"}',
            'data = {"a": {"b": 1}}\nprint(f"{data[\'a\'][\'b\']}")',
        ),
        (
            '[TOOL_CALLS]code_block_placeholder[ARGS]{"code": "x = 1"}\n'
            'then\n[TOOL_CALLS]code_block_placeholder[ARGS]{"code": "print(x)"}',
            "x = 1\nprint(x)",
        ),
        (
            '[TOOL_CALLS]read[ARGS]{"path": "src/a.py", "start": 1}',
            "print(read(path='src/a.py', start=1))",
        ),
        ('[TOOL_CALLS]code_block_placeholder[ARGS]{"code": "   "}', None),
        ('[TOOL_CALLS]def[ARGS]{"x": 1}', None),
        ('[TOOL_CALLS]read[ARGS]{"class": 1}', None),
        ('[TOOL_CALLS]read[ARGS]{"path": "a.py", "code": ""}', None),
    ],
)
def test_parse_bracket_calls_and_adapter_fixtures(raw, expected):
    parsed = parse_bracket_calls(raw)
    assert parsed == expected
    adapter = BracketTextCallAdapter()
    reply = adapter.parse_reply(_text_reply(raw), step=3)
    if expected is None:
        assert reply.tool_calls == ()
    else:
        assert len(reply.tool_calls) == 1
        call = reply.tool_calls[0]
        assert call.id == "text_3"
        assert call.name == TOOL_EXECUTE
        assert json.loads(call.arguments) == {"code": expected}


def test_parse_bracket_calls_nested_braces_are_valid_python():
    raw = (
        '[TOOL_CALLS]code_block_placeholder[ARGS]'
        '{"code": "cfg = {\\"nested\\": {\\"k\\": 2}}\\nprint(f\\"v={cfg[\'nested\'][\'k\']}\\")"}'
    )
    code = parse_bracket_calls(raw)
    assert code is not None
    ast.parse(code)


def test_bracket_adapter_preserves_existing_tool_calls():
    existing = ToolCall("orig", TOOL_EXECUTE, '{"code": "print(99)"}')
    reply = ModelReply('[ARGS]{"code": "print(1)"}', tool_calls=(existing,))
    assert BracketTextCallAdapter().parse_reply(reply, step=1) is reply


def test_bracket_priority_and_adapter_differences():
    mixed = (
        "Thought: both present\n"
        "```python\nprint('fenced')\n```\n"
        '[TOOL_CALLS]code_block_placeholder[ARGS]{"code": "print(\\"bracket\\")"}'
    )
    bracket_reply = BracketTextCallAdapter().parse_reply(_text_reply(mixed), step=1)
    assert json.loads(bracket_reply.tool_calls[0].arguments) == {"code": "print('fenced')\n"}

    bracket_only = '[TOOL_CALLS]code_block_placeholder[ARGS]{"code": "print(42)"}'
    assert TextCallAdapter().parse_reply(_text_reply(bracket_only), step=1).tool_calls == ()
    parsed_bracket = BracketTextCallAdapter().parse_reply(_text_reply(bracket_only), step=1)
    assert json.loads(parsed_bracket.tool_calls[0].arguments) == {"code": "print(42)"}

    xml_only = "<tool_call><function=read><parameter=path>src/a.py</parameter></function></tool_call>"
    parsed_xml = BracketTextCallAdapter().parse_reply(_text_reply(xml_only), step=2)
    assert json.loads(parsed_xml.tool_calls[0].arguments) == {"code": "print(read(path='src/a.py'))"}

    fenced_only = "Thought: run\n```python\nprint('ok')\n```"
    parsed_fenced = BracketTextCallAdapter().parse_reply(_text_reply(fenced_only), step=4)
    assert json.loads(parsed_fenced.tool_calls[0].arguments) == {"code": "print('ok')\n"}


async def test_bracket_text_adapter_end_to_end_edit_and_finish(tmp_path):
    edit_payload = json.dumps(
        {"code": "edit('src/app.py', 'VALUE = 1', 'VALUE = 2')\nprint(read('src/app.py'))"}
    )
    finish_payload = json.dumps({"code": "finish('done')"})
    inner = ScriptedChatModel(
        _text_reply(f"Thought: edit\n[TOOL_CALLS]code_block_placeholder[ARGS]{edit_payload}"),
        _text_reply(f"Thought: finish\n[TOOL_CALLS]code_block_placeholder[ARGS]{finish_payload}"),
    )
    spec = AgentSpec(test_argv=GREEN_TEST, diff_prefixes=("src/",), code_mode=True)
    loop, _ = make_loop(
        tmp_path,
        AdapterChat(inner, BracketTextCallAdapter()),
        spec=spec,
        files={"src/app.py": "VALUE = 1\n"},
    )

    result = await loop.run("rules", "task")

    assert result.status is AgentStatus.FINISHED
    assert (tmp_path / "src/app.py").read_text() == "VALUE = 2\n"
    assert all(tools == [] and extra == {"stop": [OBSERVATION]} for tools, extra in inner.calls)
    assert inner.seen[-1][-1]["content"].startswith(f"{OBSERVATION}\nVALUE = 2")


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            'Thought: write\n```python\nwrite("a.md", "```text\\nhello\\n```")\n```',
            'write("a.md", "```text\\nhello\\n```")\n',
        ),
        (
            'Thought: list\n```python\nlines = ["```text", "hello", "```"]\nprint(len(lines))\n```',
            'lines = ["```text", "hello", "```"]\nprint(len(lines))\n',
        ),
        (
            "Thought: write note\n```python\ncontent = r'''intro\n```text\nhello\n```\nend'''\n"
            "write('a.md', content)\n```",
            "content = r'''intro\n```text\nhello\n```\nend'''\nwrite('a.md', content)\n",
        ),
        (
            "```python\nx = 1\n```\nThought: second\n```python\nprint(x)\n```",
            "x = 1\nprint(x)\n",
        ),
        (
            "Thought: open\n```python\nprint(7)\n",
            "print(7)\n",
        ),
        (
            "Thought: broken\n```python\ndef broken(:\n```",
            "def broken(:\n",
        ),
        (
            "```python\nx = 1\n```\n```python\nprint(x)\n```",
            "x = 1\nprint(x)\n",
        ),
        (
            "```python\na = 1\n```\n```python\nb = 2\n```\n```python\nc = 3\n```",
            "a = 1\nb = 2\nc = 3\n",
        ),
        (
            "```python\r\nprint(1)\r\n```\r\n",
            "print(1)\r\n",
        ),
        (
            "Thought: ex ```python\nx = 1\n```\nThought: real\n```python\nprint(2)",
            "print(2)",
        ),
    ],
)
def test_reply_code_handles_triple_backticks_and_fallbacks(content, expected):
    assert reply_code(content) == expected


def test_config_call_adapter_and_profile_defaults():
    assert DevlabModelConfig().call_adapter == protocol.CALL_ADAPTER_TOOL
    for adapter in protocol.CALL_ADAPTERS:
        assert DevlabModelConfig(call_adapter=adapter).call_adapter == adapter
        assert DevlabProfileConfig(call_adapter=adapter).call_adapter == adapter
    with pytest.raises(ValidationError):
        DevlabModelConfig(call_adapter="invalid")
    with pytest.raises(ValidationError):
        DevlabProfileConfig(call_adapter="invalid")

    profile = DevlabProfileConfig()
    assert profile.call_adapter is None
    assert profile.protocol is None
    assert profile.allow_ask_owner is True


async def test_gateway_heartbeat_emits_only_non_default_call_adapter():
    backends = {
        "m-tool": SimpleNamespace(
            spec=DevlabModelConfig(kind="openai", base_url="http://model", call_adapter="tool"),
            loaded=lambda: None,
        ),
        "m-text": SimpleNamespace(
            spec=DevlabModelConfig(kind="openai", base_url="http://model", call_adapter="text"),
            loaded=lambda: None,
        ),
        "m-bracket": SimpleNamespace(
            spec=DevlabModelConfig(
                kind="openai", base_url="http://model", call_adapter="text_bracket"
            ),
            loaded=lambda: None,
        ),
    }
    gateway = Gateway(
        backends=backends,
        ledger=SimpleNamespace(),
        hub=SimpleNamespace(),
        windows={},
        url="http://gw",
    )
    body = await gateway.heartbeat_body()
    by_name = {entry[protocol.MODEL_NAME]: entry for entry in body[protocol.FIELD_MODELS]}
    assert protocol.MODEL_CALL_ADAPTER not in by_name["m-tool"]
    assert by_name["m-text"][protocol.MODEL_CALL_ADAPTER] == "text"
    assert by_name["m-bracket"][protocol.MODEL_CALL_ADAPTER] == "text_bracket"


async def test_hub_models_warns_on_divergent_call_adapter_and_picks_first_gateway(tmp_path, caplog):
    store = HubStore(tmp_path)
    await store.open()
    try:
        token_a = await store.issue_token("gw-a", protocol.ROLE_GATEWAY)
        token_b = await store.issue_token("gw-b", protocol.ROLE_GATEWAY)
        pa = await store.authenticate(token_a)
        pb = await store.authenticate(token_b)
        assert pa is not None and pb is not None
        await store.heartbeat(
            pa,
            {
                protocol.FIELD_URL: "http://a",
                protocol.FIELD_MODELS: [{protocol.MODEL_NAME: "shared"}],
            },
        )
        await store.heartbeat(
            pb,
            {
                protocol.FIELD_URL: "http://b",
                protocol.FIELD_MODELS: [
                    {
                        protocol.MODEL_NAME: "shared",
                        protocol.MODEL_CALL_ADAPTER: protocol.CALL_ADAPTER_TEXT_BRACKET,
                    }
                ],
            },
        )
        with caplog.at_level(logging.WARNING):
            raw = await store.models(with_urls=True)
        assert any(
            "shared" in rec.message and "gw-a" in rec.message and "gw-b" in rec.message
            for rec in caplog.records
        )
        entries = [CatalogEntry.from_hub(item) for item in raw]
        expected = ModelPassport(call_adapter=protocol.CALL_ADAPTER_TOOL)
        assert resolve_passport(entries) == expected
        assert resolve_passport(list(reversed(entries))) == expected
    finally:
        await store.close()


def test_catalog_entry_from_hub_call_adapter():
    legacy = CatalogEntry.from_hub({protocol.MODEL_NAME: "m1", protocol.MODEL_GATEWAY: "gw-a"})
    assert legacy.call_adapter == protocol.CALL_ADAPTER_TOOL

    text_entry = CatalogEntry.from_hub(
        {
            protocol.MODEL_NAME: "m2",
            protocol.MODEL_GATEWAY: "gw-a",
            protocol.MODEL_CALL_ADAPTER: "text",
        }
    )
    assert text_entry.call_adapter == "text"

    bracket_entry = CatalogEntry.from_hub(
        {
            protocol.MODEL_NAME: "m3",
            protocol.MODEL_GATEWAY: "gw-a",
            protocol.MODEL_CALL_ADAPTER: "text_bracket",
        }
    )
    assert bracket_entry.call_adapter == "text_bracket"


@pytest.mark.parametrize(
    ("profile", "passport_adapter", "expected"),
    [
        (None, "text_bracket", "tool"),
        (DevlabProfileConfig(code_mode=False, call_adapter="text_bracket"), "text", "tool"),
        (DevlabProfileConfig(code_mode=True), "text_bracket", "text_bracket"),
        (
            DevlabProfileConfig(code_mode=True, call_adapter="text", protocol="tool"),
            "text_bracket",
            "text",
        ),
        (DevlabProfileConfig(code_mode=True, call_adapter="tool"), "text_bracket", "tool"),
        (DevlabProfileConfig(code_mode=True, protocol="text"), "text_bracket", "text_bracket"),
        (DevlabProfileConfig(code_mode=True, protocol="tool"), "text_bracket", "text_bracket"),
        (DevlabProfileConfig(code_mode=True, protocol="text"), "tool", "text"),
    ],
)
def test_effective_call_adapter_precedence(profile, passport_adapter, expected):
    passport = ModelPassport(call_adapter=passport_adapter)
    assert effective_call_adapter(profile, passport) == expected


def test_bracket_adapter_parses_bracket_call_after_inline_fence_prose():
    content = 'Thought: calling ls. ```python and call [TOOL_CALLS]ls[ARGS]{"prefix": "src/"}\n```'
    reply = BracketTextCallAdapter().parse_reply(ModelReply(content), 0)
    assert len(reply.tool_calls) == 1
    call = reply.tool_calls[0]
    assert call.id == "text_0"
    assert call.name == TOOL_EXECUTE
    assert json.loads(call.arguments) == {"code": "print(ls(prefix='src/'))"}


def test_build_system_inserts_call_format_only_in_code_mode():
    hint_en = BracketTextCallAdapter().format_hint("en")
    hint_ru = BracketTextCallAdapter().format_hint("ru")
    plain_system = build_system(
        [("rules.md", "rule")],
        ("ruff check",),
        today=TODAY,
        code_mode=False,
        lang="en",
        call_format=hint_en,
    )
    assert hint_en not in plain_system

    code_en = build_system(
        [("rules.md", "rule")],
        ("ruff check",),
        today=TODAY,
        code_mode=True,
        lang="en",
        call_format=hint_en,
    )
    assert hint_en in code_en

    code_ru = build_system(
        [("rules.md", "rule")],
        ("ruff check",),
        today=TODAY,
        code_mode=True,
        lang="ru",
        style="cb_v3",
        call_format=hint_ru,
    )
    assert hint_ru in code_ru


@pytest.mark.parametrize(
    ("code_mode", "catalog_adapter", "profile_adapter", "profile_protocol", "lang", "expected"),
    [
        (True, "text_bracket", None, None, "en", "text_bracket"),
        (True, "text_bracket", "tool", "text", "ru", "tool"),
        (True, "text_bracket", None, "text", "en", "text_bracket"),
        (False, "text_bracket", None, None, "ru", "tool"),
    ],
)
async def test_agent_worker_execute_selects_adapter_and_format_hint(
    tmp_path,
    monkeypatch,
    code_mode,
    catalog_adapter,
    profile_adapter,
    profile_protocol,
    lang,
    expected,
):
    captured: dict[str, Any] = {}

    class _SpyLoop:
        def __init__(self, chat, *args, **kwargs):
            captured["chat"] = chat

        async def run(self, system, task, **kwargs):
            captured["system"] = system
            return AgentResult(AgentStatus.FINISHED, summary="ok")

    monkeypatch.setattr(agent_worker_module, "AgentLoop", _SpyLoop)
    fake_sandbox = SimpleNamespace(
        start=AsyncMock(),
        aclose=AsyncMock(),
        changed_paths=AsyncMock(return_value=[]),
        list_files=AsyncMock(return_value=[]),
    )
    fake_repo = SimpleNamespace(
        base="main",
        open=AsyncMock(),
        aclose=AsyncMock(),
        workdir=tmp_path,
        milestones=AsyncMock(return_value=[]),
        on_change=lambda *_args: None,
    )
    fake_mirror = SimpleNamespace(read_file=AsyncMock(return_value=b""))
    profile = DevlabProfileConfig(
        code_mode=code_mode,
        call_adapter=profile_adapter,
        protocol=profile_protocol,
        prompt_lang=lang,
    )
    settings = AgentSettings(
        hub_url="http://hub",
        token="tok",
        work_dir=tmp_path,
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
        profiles={"coder": profile},
    )
    catalog = StaticCatalog(
        CatalogEntry(
            name="model-a",
            gateway="gw-a",
            url="http://gw",
            remote=False,
            call_adapter=catalog_adapter,
        )
    )
    worker = AgentWorker(
        SimpleNamespace(),
        lambda *args: ScriptedChatModel(),
        lambda _req: fake_sandbox,
        settings,
        catalog,
    )
    monkeypatch.setattr(agent_job_setup, "make_repo", lambda _run, _push_interval_s: fake_repo)
    worker._warn_closed_tracked = AsyncMock()
    monkeypatch.setattr(agent_job_setup, "baseline", AsyncMock(return_value={}))
    monkeypatch.setattr(agent_job_setup, "read_rules", AsyncMock(return_value=[]))

    run = JobRun(_job(), tmp_path, fake_mirror)
    result = await worker._execute(run)

    assert result.status is AgentStatus.FINISHED
    inner = captured["chat"]._inner
    system = captured["system"]
    if code_mode:
        expected_adapter = resolve_call_adapter(expected)
        assert isinstance(inner, AdapterChat)
        assert inner._adapter is expected_adapter
        assert expected_adapter.format_hint(lang) in system
    else:
        assert not isinstance(inner, AdapterChat)
        for adapter in CALL_ADAPTERS.values():
            assert adapter.format_hint("en") not in system
            assert adapter.format_hint("ru") not in system


async def test_agent_worker_unknown_call_adapter_fails_before_sandbox(tmp_path, monkeypatch):
    sandbox_called = False

    def bad_sandbox(_req):
        nonlocal sandbox_called
        sandbox_called = True
        raise AssertionError("sandbox must not be created")

    fake_repo = SimpleNamespace(base="main", open=AsyncMock(), aclose=AsyncMock())
    fake_mirror = SimpleNamespace(read_file=AsyncMock(return_value=b""))
    settings = AgentSettings(
        hub_url="http://hub",
        token="tok",
        work_dir=tmp_path,
        poll_interval_s=0.01,
        heartbeat_interval_s=0.01,
        profiles={"coder": DevlabProfileConfig(code_mode=True)},
    )
    catalog = StaticCatalog(
        CatalogEntry(
            name="model-a",
            gateway="gw-a",
            url="http://gw",
            remote=False,
            call_adapter="bogus",
        )
    )
    worker = AgentWorker(
        SimpleNamespace(),
        lambda *args: None,
        bad_sandbox,
        settings,
        catalog,
    )
    monkeypatch.setattr(agent_job_setup, "make_repo", lambda _run, _push_interval_s: fake_repo)
    run = JobRun(replace(_job(), params={protocol.PARAM_PROFILE: "coder"}), tmp_path, fake_mirror)
    with pytest.raises(ModelUnavailable, match="bogus"):
        await worker._execute(run)
    assert not sandbox_called
