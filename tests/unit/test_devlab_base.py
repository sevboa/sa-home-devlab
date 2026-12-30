from __future__ import annotations

import asyncio

import pytest


def _task(title="t", text="сделать", paths=("src/a.py",), depends_on=(), profile=None):
    from sa_home_devlab import protocol

    if profile is None:
        profile = protocol.DEFAULT_PROFILE
    from sa_home_devlab.hub.epic_plan import PlanTask

    return PlanTask(title, text, "m", profile=profile, paths=tuple(paths), depends_on=tuple(depends_on))


def test_valid_plan_has_no_reasons():
    from sa_home_devlab.hub.epic_plan import check_plan

    plan = [
        _task("a", paths=["src/a.py", "tests/unit/test_a.py"]),
        _task("b", paths=["src/b.py", "tests/unit/test_b.py"], depends_on=[0]),
    ]
    assert check_plan(plan, ["tests/unit/test_old.py"]) == []


@pytest.mark.parametrize(
    ("plan_factory", "existing", "fragment"),
    [
        (lambda: [_task(text="x" * 1501)], [], "знаков"),
        (lambda: [_task(depends_on=[0])], [], "цикл"),
        (lambda: [_task(), _task(depends_on=[2]), _task(depends_on=[1])], [], "цикл"),
        (lambda: [_task(depends_on=[1]), _task()], [], "ссылка вперёд"),
        (lambda: [_task(depends_on=[5])], [], "нет в плане"),
        (lambda: [_task(depends_on=[-1])], [], "нет в плане"),
        (lambda: [_task(paths=[])], [], "paths пуст"),
        (lambda: [_task(paths=["../x.py"])], [], "абсолютный или с .."),
        (lambda: [_task(paths=["/etc/x.py"])], [], "абсолютный или с .."),
        (
            lambda: [_task(paths=["tests/unit/test_a.py"]), _task(paths=["tests/other/test_a.py"])],
            [],
            "тест-файл test_a.py",
        ),
        (
            lambda: [_task(paths=["tests/unit/test_a.py"]), _task(paths=["tests/unit/test_a.py"])],
            [],
            "тест-файл test_a.py",
        ),
        (
            lambda: [_task(paths=["tests/new/test_old.py"])],
            ["tests/unit/test_old.py"],
            "уже есть в базе",
        ),
    ],
)
def test_each_check_plan_reason(plan_factory, existing, fragment):
    from sa_home_devlab.hub.epic_plan import check_plan

    plan = plan_factory()
    reasons = check_plan(plan, existing)
    assert any(fragment in str(reason) for reason in reasons), reasons


def test_reasons_number_tasks_like_depends_on():
    from sa_home_devlab.hub.epic_plan import check_plan

    reasons = check_plan([_task("a"), _task("b", depends_on=[1])])
    expected = "задача 1 (b): цикл через задачу 1"
    assert any(expected in str(reason) for reason in reasons), reasons


def test_existing_test_path_may_be_edited():
    from sa_home_devlab.hub.epic_plan import check_plan

    assert check_plan([_task(paths=["tests/unit/test_old.py"])], ["tests/unit/test_old.py"]) == []


def test_same_file_listed_twice_in_one_task_is_fine():
    from sa_home_devlab.hub.epic_plan import check_plan

    assert check_plan([_task(paths=["tests/unit/test_a.py", "tests/unit/test_a.py"])]) == []


def test_all_reasons_are_listed_together():
    from sa_home_devlab.hub.epic_plan import check_plan

    plan = [_task(paths=[], depends_on=[3]), _task(text="x" * 2000)]
    assert len(check_plan(plan)) == 3


def test_plan_test_files_only_matches_tests_dir_and_pattern():
    from sa_home_devlab.hub.epic_plan import plan_test_files

    own = ["tests/unit/test_a.py", "plugins/demo/tests/test_c.py"]
    foreign = ["tests/unit/helper.py", "src/test_b.py", "tests/conftest.py", "ref/demo/tests/test_d.py"]
    assert plan_test_files([*own, *foreign]) == own


@pytest.mark.parametrize(
    ("tasks_factory", "index", "expected"),
    [
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("t1", paths=["src/b.py", "tests/unit/test_b.py"], profile="tester"),
                _task("d2", paths=["src/c.py", "tests/unit/test_c.py"], depends_on=[0]),
            ],
            2,
            ["tests/unit/test_b.py"],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("t1", paths=["src/b.py", "tests/unit/test_b.py"], profile="tester"),
                _task("d2", paths=["src/c.py", "tests/unit/test_c.py"], depends_on=[0]),
            ],
            0,
            ["tests/unit/test_b.py", "tests/unit/test_c.py"],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("d0", paths=["src/b.py", "tests/unit/test_b.py"], depends_on=[0]),
                _task("t1", paths=["src/c.py", "tests/unit/test_c.py"], profile="tester"),
                _task("d1", paths=["src/d.py", "tests/unit/test_d.py"], depends_on=[2]),
            ],
            3,
            [],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("d0", paths=["src/b.py", "tests/unit/test_b.py"], depends_on=[0]),
                _task("t1", paths=["src/c.py", "tests/unit/test_c.py"], profile="tester"),
                _task("d1", paths=["src/d.py", "tests/unit/test_d.py"], depends_on=[2]),
            ],
            1,
            ["tests/unit/test_c.py", "tests/unit/test_d.py"],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("d0", paths=["src/b.py", "tests/unit/test_b.py"], depends_on=[0]),
                _task("d1", paths=["src/c.py", "tests/unit/test_c.py"], depends_on=[1]),
                _task("t2", paths=["src/d.py", "tests/unit/test_d.py"], profile="tester"),
                _task("d2", paths=["src/e.py", "tests/unit/test_e.py"], depends_on=[3]),
            ],
            2,
            ["tests/unit/test_d.py", "tests/unit/test_e.py"],
        ),
        (
            lambda: [
                _task("d0", paths=["src/a.py", "tests/unit/test_a.py"]),
                _task("t1", paths=["src/b.py", "tests/unit/test_b.py"], profile="tester"),
                _task("d2", paths=["src/c.py", "tests/unit/test_c.py"], depends_on=[0]),
            ],
            0,
            ["tests/unit/test_b.py", "tests/unit/test_c.py"],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("t1", paths=["src/b.py", "tests/unit/test_b.py"], profile="tester"),
                _task("d2", paths=["src/c.py", "tests/unit/test_c.py"], depends_on=[0, 1]),
            ],
            2,
            [],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("d0", paths=["src/b.py", "tests/unit/test_b.py"], depends_on=[0]),
                _task("d1", paths=["src/c.py", "tests/unit/test_c.py"], depends_on=[1]),
            ],
            2,
            [],
        ),
        (
            lambda: [
                _task("t0", paths=["src/a.py", "tests/unit/test_a.py"], profile="tester"),
                _task("d1", paths=["src/b.py", "tests/unit/test_a.py"], depends_on=[]),
            ],
            1,
            [],
        ),
        (
            lambda: [
                _task("d0", paths=["src/a.py", "tests/unit/test_a.py"]),
                _task("d1", paths=["src/b.py", "tests/unit/test_b.py"], depends_on=[0]),
            ],
            1,
            [],
        ),
    ],
)
def test_later_test_files(tasks_factory, index, expected):
    from sa_home_devlab.hub.epic_plan import later_test_files

    tasks = tasks_factory()
    assert later_test_files(tasks, index) == expected


def test_summarize_empty():
    from sa_home_devlab.reviews import summarize

    assert summarize([]) == []


@pytest.mark.parametrize(
    "records_factory,expected_factory",
    [
        (
            lambda: [
                {"model": "model-a", "verdict": "accepted", "issues": [], "tokens": 100},
                {
                    "model": "model-a",
                    "verdict": "accepted_with_fixes",
                    "issues": [{"tag": "loop", "note": "x"}],
                    "tokens": 200,
                },
                {
                    "model": "model-b",
                    "verdict": "accepted",
                    "issues": [{"tag": "missed_case", "note": "y"}],
                    "tokens": 300,
                },
            ],
            lambda: [
                ("model-a", 2, 1, 0.5, [("loop", 1)], 150),
                ("model-b", 1, 1, 1.0, [("missed_case", 1)], 300),
            ],
        ),
        (
            lambda: [
                {
                    "model": "model-a",
                    "verdict": "accepted",
                    "issues": [{"tag": "loop", "note": "x"}],
                    "tokens": 100,
                },
                {
                    "model": "model-a",
                    "verdict": "accepted",
                    "issues": [{"tag": "loop", "note": "x"}],
                    "tokens": 200,
                },
                {
                    "model": "model-a",
                    "verdict": "redone",
                    "issues": [{"tag": "missed_case", "note": "y"}],
                    "tokens": 300,
                },
            ],
            lambda: [
                ("model-a", 3, 2, 2 / 3, [("loop", 2), ("missed_case", 1)], 200),
            ],
        ),
        (
            lambda: [
                {
                    "model": "model-a",
                    "verdict": "accepted",
                    "issues": [{"tag": "a", "note": ""}, {"tag": "b", "note": ""}],
                    "tokens": 100,
                },
                {
                    "model": "model-a",
                    "verdict": "accepted",
                    "issues": [{"tag": "a", "note": ""}, {"tag": "c", "note": ""}],
                    "tokens": 200,
                },
            ],
            lambda: [
                ("model-a", 2, 2, 1.0, [("a", 2), ("b", 1), ("c", 1)], 150),
            ],
        ),
    ],
)
def test_summarize(records_factory, expected_factory):
    from sa_home_devlab.reviews import ModelSummary, summarize

    records = records_factory()
    expected_tuples = expected_factory()
    expected = [
        ModelSummary(model=m, jobs=j, accepted=a, accepted_share=s, top_tags=t, avg_tokens=av)
        for m, j, a, s, t, av in expected_tuples
    ]
    assert summarize(records) == expected


def test_format_summary_empty():
    from sa_home_devlab.reviews import format_summary

    assert format_summary([]) == "журнал пуст"


def test_format_summary():
    from sa_home_devlab.reviews import ModelSummary, format_summary

    rows = [
        ModelSummary(
            model="model-a", jobs=2, accepted=1, accepted_share=0.5, top_tags=[("loop", 1)], avg_tokens=150
        ),
        ModelSummary(
            model="model-b",
            jobs=1,
            accepted=1,
            accepted_share=1.0,
            top_tags=[("missed_case", 1)],
            avg_tokens=300,
        ),
    ]
    out = format_summary(rows)
    lines = out.splitlines()
    assert lines[0] == "модель, заданий, без правок %, частые метки, токенов/задание"
    assert lines[1] == "model-a, 2, 50%, loop (1), 150"
    assert lines[2] == "model-b, 1, 100%, missed_case (1), 300"


class TestProtocolConstants:
    def test_service_name(self):
        from sa_home_devlab import protocol

        assert protocol.SERVICE_NAME == "devlab_hub"

    def test_actions_include_claim_post_poll(self):
        from sa_home_devlab import protocol

        assert protocol.ACTION_CLAIM == "claim"
        assert protocol.ACTION_POST == "post"
        assert protocol.ACTION_POLL == "poll"

    def test_roles(self):
        from sa_home_devlab import protocol

        assert protocol.ROLE_CLIENT == "client"
        assert protocol.ROLE_EXECUTOR == "executor"
        assert protocol.ROLE_GATEWAY == "gateway"
        assert protocol.ROLE_CLIENT in protocol.ROLES
        assert protocol.ROLE_EXECUTOR in protocol.ROLES
        assert protocol.ROLE_GATEWAY in protocol.ROLES

    def test_statuses_and_transitions(self):
        from sa_home_devlab import protocol

        assert protocol.STATUS_QUEUED == "queued"
        assert protocol.STATUS_RUNNING == "running"
        assert protocol.STATUS_DONE == "done"
        assert protocol.STATUS_FAILED == "failed"
        assert protocol.STATUS_STOPPED == "stopped"
        assert protocol.STATUS_WAITING_OWNER == "waiting_owner"
        assert protocol.STATUS_RUNNING in protocol.ACTIVE_STATUSES
        assert protocol.STATUS_DONE in protocol.TERMINAL_STATUSES
        assert protocol.STATUS_RUNNING in protocol.TRANSITIONS[protocol.STATUS_QUEUED]
        assert protocol.STATUS_DONE in protocol.TRANSITIONS[protocol.STATUS_FAILED]

    def test_job_kinds(self):
        from sa_home_devlab import protocol

        assert protocol.JOB_KIND_AGENT == "agent"
        assert protocol.JOB_KIND_TEST == "test"
        assert protocol.JOB_KIND_AGENT in protocol.JOB_KINDS
        assert protocol.JOB_KIND_TEST in protocol.JOB_KINDS

    def test_branch_prefixes(self):
        from sa_home_devlab import protocol

        assert protocol.BASE_BRANCH_PREFIX == "base/"
        assert protocol.WIP_BRANCH_PREFIX == "wip/"
        assert protocol.AGENT_BRANCH_PREFIX == "agent/"
        assert protocol.EPIC_BRANCH_PREFIX == "epic/"
        assert protocol.ARCHIVE_BRANCH_PREFIX == "archive/"
        assert protocol.TEST_BRANCH_PREFIX == "test/"

    def test_executor_messages(self):
        from sa_home_devlab import protocol

        assert protocol.MSG_STARTED == "started"
        assert protocol.MSG_DONE == "done"
        assert protocol.MSG_FAILED == "failed"
        assert protocol.MSG_STOPPED == "stopped"
        assert protocol.MSG_STARTED in protocol.EXECUTOR_MESSAGES
        assert protocol.MSG_DONE in protocol.EXECUTOR_MESSAGES

    def test_client_messages(self):
        from sa_home_devlab import protocol

        assert protocol.MSG_ANSWER == "answer"
        assert protocol.MSG_RESUME == "resume"
        assert protocol.MSG_STOP == "stop"
        assert protocol.MSG_ANSWER in protocol.CLIENT_MESSAGES
        assert protocol.MSG_RESUME in protocol.CLIENT_MESSAGES

    def test_message_target_status(self):
        from sa_home_devlab import protocol

        assert protocol.MESSAGE_TARGET_STATUS[protocol.MSG_DONE] == protocol.STATUS_DONE
        assert protocol.MESSAGE_TARGET_STATUS[protocol.MSG_FAILED] == protocol.STATUS_FAILED
        assert protocol.MESSAGE_TARGET_STATUS[protocol.MSG_STARTED] is None

    def test_profiles(self):
        from sa_home_devlab import protocol

        assert protocol.DEFAULT_PROFILE == "executor"
        assert protocol.PROFILE_TESTER == "tester"
        assert protocol.PROFILE_ARCHITECT_ANSWER == "architect-answer"

    def test_task_parts(self):
        from sa_home_devlab import protocol

        assert protocol.TASK_GOAL == "goal"
        assert protocol.TASK_EXAMPLE == "example"
        assert protocol.TASK_SOURCES == "sources"
        assert protocol.TASK_BOUNDS == "bounds"
        assert protocol.TASK_GOAL in protocol.TASK_PARTS
        assert protocol.TASK_BOUNDS in protocol.TASK_PARTS
        assert protocol.TASK_GOAL in protocol.TASK_REQUIRED_PARTS
        assert protocol.TASK_BOUNDS in protocol.TASK_REQUIRED_PARTS

    def test_review_verdicts(self):
        from sa_home_devlab import protocol

        assert protocol.REVIEW_ACCEPTED == "accepted"
        assert protocol.REVIEW_ACCEPTED_WITH_FIXES == "accepted_with_fixes"
        assert protocol.REVIEW_REDONE == "redone"
        assert protocol.REVIEW_ABANDONED == "abandoned"
        assert protocol.REVIEW_ACCEPTED in protocol.REVIEW_VERDICTS
        assert protocol.REVIEW_REDONE in protocol.REVIEW_VERDICTS

    def test_issue_tags(self):
        from sa_home_devlab import protocol

        assert protocol.ISSUE_LOOP == "loop"
        assert protocol.ISSUE_MISSED_CASE == "missed_case"
        assert protocol.ISSUE_LOOP in protocol.REVIEW_ISSUE_TAGS
        assert protocol.ISSUE_MISSED_CASE in protocol.REVIEW_ISSUE_TAGS

    def test_task_long_chars(self):
        from sa_home_devlab import protocol

        assert protocol.TASK_LONG_CHARS == 1500

    def test_log_files(self):
        from sa_home_devlab import protocol

        assert protocol.LOG_FILE_OUTPUT == "output.log"
        assert protocol.LOG_FILE_JUNIT == "junit.xml"
        assert protocol.LOG_FILE_STEPS == "steps.jsonl"
        assert protocol.LOG_FILE_OUTPUT in protocol.LOG_FILES
        assert protocol.LOG_FILE_STEPS in protocol.LOG_FILES

    def test_purposes(self):
        from sa_home_devlab import protocol

        assert protocol.PURPOSE_FIX == "fix"
        assert protocol.PURPOSE_DEV == "dev"
        assert protocol.PURPOSE_BENCH == "bench"
        assert protocol.PURPOSE_FIX in protocol.PURPOSES

    def test_mcp_constants(self):
        from sa_home_devlab import protocol

        assert protocol.MCP_SERVER_NAME == "devlab-hub"
        assert protocol.MCP_JSONRPC == "2.0"
        assert protocol.MCP_METHOD_INITIALIZE == "initialize"
        assert protocol.MCP_METHOD_TOOLS_CALL == "tools/call"


class TestRefpolicy:
    def test_operation_create(self):
        from sa_home_devlab.hub.refpolicy import operation

        assert operation("0" * 40, "abc123") == "create"

    def test_operation_delete(self):
        from sa_home_devlab.hub.refpolicy import operation

        assert operation("abc123", "0" * 40) == "delete"

    def test_operation_update(self):
        from sa_home_devlab.hub.refpolicy import operation

        assert operation("abc123", "def456") == "update"

    def test_check_ref_executor_wip_create(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref(protocol.ROLE_EXECUTOR, "refs/heads/wip/task-1", "0" * 40, "abc123")
        assert result is None

    def test_check_ref_executor_agent_create(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref(protocol.ROLE_EXECUTOR, "refs/heads/agent/task-1", "0" * 40, "abc123")
        assert result is None

    def test_check_ref_executor_delete_test_branch(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref(protocol.ROLE_EXECUTOR, "refs/heads/test/branch", "abc123", "0" * 40)
        assert result is None

    def test_check_ref_executor_cannot_create_base(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref(protocol.ROLE_EXECUTOR, "refs/heads/base/main", "0" * 40, "abc123")
        assert result is not None
        assert "не может" in result

    def test_check_ref_client_create_base(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref(protocol.ROLE_CLIENT, "refs/heads/base/main", "0" * 40, "abc123")
        assert result is None

    def test_check_ref_unknown_role(self):
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref("unknown", "refs/heads/wip/x", "0" * 40, "abc123")
        assert result is not None
        assert "не может пушить" in result

    def test_check_ref_non_heads_ref(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_ref

        result = check_ref(protocol.ROLE_EXECUTOR, "refs/tags/v1", "0" * 40, "abc123")
        assert result is not None
        assert "только ветки" in result

    def test_check_updates_valid(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_updates

        lines = ["0000000000000000000000000000000000000000 abc123 refs/heads/wip/task-1"]
        errors = check_updates(protocol.ROLE_EXECUTOR, lines)
        assert errors == []

    def test_check_updates_invalid(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_updates

        lines = ["abc123 def456 refs/heads/base/main"]
        errors = check_updates(protocol.ROLE_EXECUTOR, lines)
        assert len(errors) == 1
        assert "не может" in errors[0]

    def test_check_updates_malformed_line(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import check_updates

        lines = ["bad line"]
        errors = check_updates(protocol.ROLE_EXECUTOR, lines)
        assert len(errors) == 1
        assert "непонятная строка" in errors[0]

    def test_rules_for_executor(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import rules_for

        rules = rules_for(protocol.ROLE_EXECUTOR, "")
        assert rules is not None
        assert protocol.WIP_BRANCH_PREFIX in rules

    def test_rules_for_client_with_user(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.refpolicy import rules_for

        rules = rules_for(protocol.ROLE_CLIENT, "alice")
        assert rules is not None
        assert f"{protocol.TEST_BRANCH_PREFIX}alice/" in rules

    def test_rules_for_unknown_role(self):
        from sa_home_devlab.hub.refpolicy import rules_for

        assert rules_for("unknown", "") is None


class TestJoblogs:
    def test_job_dir(self, tmp_path):
        from sa_home_devlab.hub.joblogs import job_dir

        result = job_dir(tmp_path, "job-123")
        assert result == tmp_path / "job-123"

    def test_check_name_valid(self):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.joblogs import check_name

        assert check_name(protocol.LOG_FILE_OUTPUT) == protocol.LOG_FILE_OUTPUT
        assert check_name(protocol.LOG_FILE_JUNIT) == protocol.LOG_FILE_JUNIT
        assert check_name(protocol.LOG_FILE_STEPS) == protocol.LOG_FILE_STEPS

    def test_check_name_invalid(self):
        from sa_home_devlab.hub.errors import HubError
        from sa_home_devlab.hub.joblogs import check_name

        with pytest.raises(HubError):
            check_name("invalid.txt")

    def test_save_and_read_tail(self, tmp_path):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.joblogs import read_tail, save

        async def chunks():
            yield b"hello "
            yield b"world"

        size = asyncio.run(save(tmp_path, "job-1", protocol.LOG_FILE_OUTPUT, chunks()))
        assert size == 11
        result = read_tail(tmp_path, "job-1", protocol.LOG_FILE_OUTPUT, 20)
        assert result is not None
        text, total_size = result
        assert text == "hello world"
        assert total_size == 11

    def test_read_tail_missing_file(self, tmp_path):
        from sa_home_devlab import protocol
        from sa_home_devlab.hub.joblogs import read_tail

        result = read_tail(tmp_path, "nonexistent", protocol.LOG_FILE_OUTPUT, 100)
        assert result is None

    def test_remove(self, tmp_path):
        from sa_home_devlab.hub.joblogs import job_dir, remove

        job_path = job_dir(tmp_path, "job-to-remove")
        job_path.mkdir(parents=True)
        (job_path / "file.txt").write_text("data")
        remove(tmp_path, "job-to-remove")
        assert not job_path.exists()


class TestErrors:
    def test_hub_error_is_exception(self):
        from sa_home_devlab.hub.errors import HubError

        assert issubclass(HubError, Exception)

    def test_hub_error_message(self):
        from sa_home_devlab.hub.errors import HubError

        error = HubError("test message")
        assert str(error) == "test message"

    def test_hub_error_can_be_raised_and_caught(self):
        from sa_home_devlab.hub.errors import HubError

        with pytest.raises(HubError, match="specific error"):
            raise HubError("specific error")


class TestTaskTemplate:
    def test_architect_header(self):
        from sa_home_devlab.task_template import ARCHITECT_HEADER

        assert ARCHITECT_HEADER == "## Требования к задаче разработчика (шаблон task.md)"

    def test_architect_section_contains_header(self):
        from sa_home_devlab.task_template import ARCHITECT_HEADER, architect_section

        section = architect_section()
        assert ARCHITECT_HEADER in section

    def test_architect_section_contains_requirements(self):
        from sa_home_devlab.hub.task_parts import requirements_text
        from sa_home_devlab.task_template import architect_section

        section = architect_section()
        req_text = requirements_text()
        assert req_text in section


class TestUsage:
    def test_reasoning_tokens_with_value(self):
        from sa_home_devlab.usage import reasoning_tokens

        usage = {"completion_tokens_details": {"reasoning_tokens": 42}}
        assert reasoning_tokens(usage) == 42

    def test_reasoning_tokens_without_details(self):
        from sa_home_devlab.usage import reasoning_tokens

        usage = {}
        assert reasoning_tokens(usage) is None

    def test_reasoning_tokens_with_zero(self):
        from sa_home_devlab.usage import reasoning_tokens

        usage = {"completion_tokens_details": {"reasoning_tokens": 0}}
        assert reasoning_tokens(usage) is None

    def test_reasoning_tokens_with_negative(self):
        from sa_home_devlab.usage import reasoning_tokens

        usage = {"completion_tokens_details": {"reasoning_tokens": -5}}
        assert reasoning_tokens(usage) is None

    def test_reasoning_tokens_with_bool(self):
        from sa_home_devlab.usage import reasoning_tokens

        usage = {"completion_tokens_details": {"reasoning_tokens": True}}
        assert reasoning_tokens(usage) is None

    def test_reasoning_tokens_with_none(self):
        from sa_home_devlab.usage import reasoning_tokens

        assert reasoning_tokens(None) is None

    def test_usage_cost_with_value(self):
        from sa_home_devlab.usage import usage_cost

        usage = {"cost": 0.05}
        assert usage_cost(usage) == 0.05

    def test_usage_cost_with_int(self):
        from sa_home_devlab.usage import usage_cost

        usage = {"cost": 1}
        assert usage_cost(usage) == 1.0

    def test_usage_cost_without_cost(self):
        from sa_home_devlab.usage import usage_cost

        usage = {}
        assert usage_cost(usage) is None

    def test_usage_cost_with_bool(self):
        from sa_home_devlab.usage import usage_cost

        usage = {"cost": True}
        assert usage_cost(usage) is None

    def test_usage_cost_with_none(self):
        from sa_home_devlab.usage import usage_cost

        assert usage_cost(None) is None


def test_entry_point_names_devlab_plugin():
    import importlib
    import tomllib
    from pathlib import Path

    from sa_home_node.plugins import Plugin

    pyproject = tomllib.loads((Path(__file__).parents[2] / "pyproject.toml").read_text())
    module_name, attribute = pyproject["project"]["entry-points"]["sa_home_node.plugins"]["devlab"].split(":")
    plugin = getattr(importlib.import_module(module_name), attribute)

    assert isinstance(plugin, Plugin)
    assert plugin.name == "devlab"
    assert {name for name, _ in plugin.sections} == {"devlab_hub", "devlab_models", "devlab_notify"}
