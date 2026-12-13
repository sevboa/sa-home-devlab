from __future__ import annotations

from datetime import UTC, datetime
from html import escape
from typing import Any

import pytest

from sa_home_devlab import protocol

NOW = datetime(2026, 12, 1, 12, 0, 0, tzinfo=UTC)
OWNER_CHAT_ID = 11111
PROJECT_NAME = "my-project"
JOB_ID = "job-42"
PROFILE = "executor"
MODEL = "gpt-4o"
TITLE = "Test task title"
STATUS_WAITING = protocol.STATUS_WAITING_OWNER
STATUS_DONE = protocol.STATUS_DONE
STATUS_FAILED = protocol.STATUS_FAILED
STATUS_RUNNING = protocol.STATUS_RUNNING
STATUS_QUEUED = protocol.STATUS_QUEUED


def _make_job(
    job_id: str = JOB_ID,
    status: str = STATUS_RUNNING,
    project: str = PROJECT_NAME,
    profile: str = PROFILE,
    title: str = TITLE,
    model: str = MODEL,
    **extra: Any,
) -> dict[str, Any]:
    job = {
        protocol.FIELD_ID: job_id,
        protocol.FIELD_KIND: protocol.JOB_KIND_AGENT,
        protocol.FIELD_STATUS: status,
        protocol.FIELD_TITLE: title,
        protocol.FIELD_MODEL: model,
        "project": project,
        protocol.FIELD_PARAMS: {
            protocol.PARAM_PURPOSE: protocol.PURPOSE_DEV,
            protocol.PARAM_PROFILE: profile,
        },
        "created": "2026-12-01T11:00:00+00:00",
        "started": "2026-12-01T11:30:00+00:00",
        protocol.PAYLOAD_TOKENS: 500,
        protocol.PAYLOAD_COST_USD: 0.05,
        **extra,
    }
    return job


def _make_message(
    seq: int = 1,
    kind: str = protocol.MSG_QUESTION,
    job_id: str = JOB_ID,
    status: str = STATUS_WAITING,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if payload is None:
        payload = {protocol.PAYLOAD_TEXT: "Question text"}
    return {
        protocol.FIELD_SEQ: seq,
        protocol.FIELD_JOB_ID: job_id,
        protocol.FIELD_KIND: kind,
        protocol.FIELD_PAYLOAD: payload,
        protocol.FIELD_JOB: _make_job(job_id=job_id, status=status),
    }


class TestJobsView:

    def test_page_html_empty_shows_no_jobs_message(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        html = mod.page_html([], 0, 0, 20, NOW)
        assert "Активных заданий нет" in html

    def test_page_html_groups_by_status(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        jobs = [
            _make_job(job_id="j1", status=STATUS_RUNNING),
            _make_job(job_id="j2", status=STATUS_WAITING),
            _make_job(job_id="j3", status=STATUS_QUEUED),
        ]
        html = mod.page_html(jobs, 0, 3, 20, NOW)
        assert "🟢 Идут" in html
        assert "❓ Ждут ответа" in html
        assert "⏳ Очередь" in html

    def test_page_html_links_job_id_to_card_and_shows_profile(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        job = _make_job(job_id="test-job-123", profile="docs")
        html = mod.page_html([job], 0, 1, 20, NOW)
        assert 'data="dj:c:test-job-123:0"&gt;test-job-123&lt;/tg-button&gt;'.replace("&gt;", ">").replace("&lt;", "<") in html
        assert "docs" in html

    def test_page_html_shows_total_count(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        jobs = [_make_job(job_id=f"j{i}") for i in range(5)]
        html = mod.page_html(jobs, 0, 5, 20, NOW)
        assert "5 активных" in html

    def test_page_html_sections_in_correct_order(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        jobs = [
            _make_job(job_id="j1", status=STATUS_QUEUED),
            _make_job(job_id="j2", status=STATUS_RUNNING),
            _make_job(job_id="j3", status=STATUS_WAITING),
        ]
        html = mod.page_html(jobs, 0, 3, 20, NOW)
        running_pos = html.index("🟢 Идут")
        waiting_pos = html.index("❓ Ждут ответа")
        queued_pos = html.index("⏳ Очередь")
        assert running_pos < waiting_pos < queued_pos

    def test_page_html_escapes_html_in_title(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        job = _make_job(title="<b>bold</b> & <i>italic</i>")
        html = mod.page_html([job], 0, 1, 20, NOW)
        assert "<b>bold</b>" not in html
        assert escape("<b>bold</b>") in html

    def test_render_page_returns_message_and_keyboard(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        jobs = [_make_job(job_id=f"j{i}") for i in range(3)]
        result = mod.render_page(jobs, 0, 3, NOW)
        assert len(result) == 3
        msg, _keyboard, size = result
        assert msg.html is not None
        assert size == 20

    def test_render_card_shows_job_details(self):
        mod = pytest.importorskip("sa_home_devlab.bot.jobs_view")
        job = _make_job(job_id="card-job", project="card-project", profile="reviewer")
        msg, _keyboard = mod.render_card(job, 0, NOW)
        assert "card-job" in msg.html
        assert "card-project" in msg.html
        assert "reviewer" in msg.html


class TestDevlabNotifier:

    def test_notifier_module_exists(self):
        pytest.importorskip("sa_home_devlab.bot.notify")

    def test_wants_notice_for_question_when_waiting_owner(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(kind=protocol.MSG_QUESTION, status=STATUS_WAITING)
        assert mod.wants_notice(msg) is True

    def test_wants_notice_for_done(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(kind=protocol.MSG_DONE, status=STATUS_DONE)
        assert mod.wants_notice(msg) is True

    def test_wants_notice_for_failed(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(kind=protocol.MSG_FAILED, status=STATUS_FAILED)
        assert mod.wants_notice(msg) is True

    def test_wants_notice_skips_question_when_not_waiting(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(kind=protocol.MSG_QUESTION, status=STATUS_RUNNING)
        assert mod.wants_notice(msg) is False

    def test_wants_notice_skips_test_jobs(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(kind=protocol.MSG_DONE, status=STATUS_DONE)
        msg[protocol.FIELD_JOB][protocol.FIELD_KIND] = protocol.JOB_KIND_TEST
        assert mod.wants_notice(msg) is False

    def test_compose_text_includes_lead_and_facts(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(
            kind=protocol.MSG_QUESTION,
            status=STATUS_WAITING,
            payload={protocol.PAYLOAD_TEXT: "What key?"},
        )
        text = mod.compose_text(msg, 1000)
        assert "my-project" in text
        assert "job-42" in text
        assert "gpt-4o" in text
        assert "500" in text

    def test_compose_text_escapes_html(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        msg = _make_message(
            kind=protocol.MSG_QUESTION,
            status=STATUS_WAITING,
            payload={protocol.PAYLOAD_TEXT: "<script>alert(1)</script>"},
        )
        text = mod.compose_text(msg, 1000)
        assert "<script>" not in text
        assert escape("<script>") in text

    def test_compose_text_clips_long_body(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        long_text = "x" * 5000
        msg = _make_message(
            kind=protocol.MSG_QUESTION,
            status=STATUS_WAITING,
            payload={protocol.PAYLOAD_TEXT: long_text},
        )
        text = mod.compose_text(msg, 500)
        assert len(text) < 2000

    def test_dedup_key_format(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        seq = 42
        expected = f"devlab:{seq}"
        assert mod.DEDUP_KEY.format(seq=seq) == expected

    def test_cursor_key_constant(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        assert mod.CURSOR_KEY == "devlab_inbox_cursor"

    def test_notified_kinds_includes_question_done_failed(self):
        mod = pytest.importorskip("sa_home_devlab.bot.notify")
        assert protocol.MSG_QUESTION in mod.NOTIFIED_KINDS
        assert protocol.MSG_DONE in mod.NOTIFIED_KINDS
        assert protocol.MSG_FAILED in mod.NOTIFIED_KINDS
