from __future__ import annotations

from dataclasses import replace

from sa_home_devlab import protocol as S
from sa_home_devlab.hub.epic_reactions import (
    OUTCOME_FAILED,
    OUTCOME_STOPPED,
    RETRY_AFTER_FAILURE,
    AutoResumeFailed,
    EnsureEpicRunning,
    ReactionInput,
    ResumeAfterTestFix,
    SetEpicStatus,
    SpawnArchitect,
    StopLiveArchitect,
    UpdateTask,
    WaitOwner,
    decide,
)


def _input(**overrides: object) -> ReactionInput:
    base = ReactionInput(
        epic_id="ep1",
        epic_status=S.EPIC_RUNNING,
        epic_notes="notes",
        task_idx=2,
        task_title="Impl",
        task_outcome="",
        task_failures=0,
        task_architect_job_id=None,
        task_architect_answers=0,
        job_id="job7",
        job_status=S.STATUS_RUNNING,
        job_client="client1",
        architect=True,
    )
    return replace(base, **overrides)


def test_waiting_owner_already_seen_by_architect_returns_noop():
    snapshot = _input(
        job_status=S.STATUS_WAITING_OWNER,
        epic_status=S.EPIC_WAITING_OWNER,
        task_outcome=OUTCOME_FAILED,
        task_architect_job_id="arch1",
        question_text="why?",
        architect_saw_question=True,
    )
    assert decide(snapshot) == ()


def test_waiting_owner_spawns_architect_when_allowed():
    snapshot = _input(job_status=S.STATUS_WAITING_OWNER, question_text="need help")
    assert decide(snapshot) == (SpawnArchitect("need help"),)


def test_waiting_owner_crane_escalates_to_owner_even_with_architect():
    snapshot = _input(
        job_status=S.STATUS_WAITING_OWNER,
        question_text="crane?",
        is_crane=True,
    )
    assert decide(snapshot) == (WaitOwner("crane?"),)


def test_waiting_owner_without_architect_escalates_to_owner():
    snapshot = _input(
        job_status=S.STATUS_WAITING_OWNER,
        question_text="owner?",
        architect=False,
    )
    assert decide(snapshot) == (WaitOwner("owner?"),)


def test_waiting_owner_architect_limit_reached_does_not_spawn_or_wait():
    at_limit = _input(
        job_status=S.STATUS_WAITING_OWNER,
        question_text="q1",
        task_architect_answers=S.EPIC_MAX_ARCHITECT_ANSWERS,
    )
    no_notes = _input(
        job_status=S.STATUS_WAITING_OWNER,
        question_text="q2",
        epic_notes="",
    )
    assert decide(at_limit) == ()
    assert decide(no_notes) == ()


def test_running_stops_live_architect_and_clears_architect_job_id():
    snapshot = _input(job_status=S.STATUS_RUNNING, task_architect_job_id="arch9")
    assert decide(snapshot) == (
        StopLiveArchitect("client1", "arch9"),
        UpdateTask(architect_job_id=None),
    )


def test_queued_clears_previous_task_outcome():
    snapshot = _input(job_status=S.STATUS_QUEUED, task_outcome=OUTCOME_FAILED)
    assert decide(snapshot) == (UpdateTask(outcome="", set_marked=False),)


def test_active_job_resumes_waiting_epic_and_resets_failures():
    snapshot = _input(
        job_status=S.STATUS_RUNNING,
        epic_status=S.EPIC_WAITING_OWNER,
        task_failures=2,
    )
    assert decide(snapshot) == (
        UpdateTask(failures=0),
        SetEpicStatus(S.EPIC_RUNNING),
    )


def test_active_job_combines_stop_architect_clear_outcome_and_resume_epic():
    snapshot = _input(
        job_status=S.STATUS_RUNNING,
        epic_status=S.EPIC_WAITING_OWNER,
        task_architect_job_id="arch3",
        task_outcome=OUTCOME_STOPPED,
        task_failures=1,
    )
    assert decide(snapshot) == (
        StopLiveArchitect("client1", "arch3"),
        UpdateTask(architect_job_id=None),
        UpdateTask(outcome="", set_marked=False),
        UpdateTask(failures=0),
        SetEpicStatus(S.EPIC_RUNNING),
    )


def test_terminal_with_done_architect_resumes_after_test_fix():
    snapshot = _input(
        job_status=S.STATUS_STOPPED,
        task_architect_job_id="arch4",
        architect_job_done=True,
    )
    assert decide(snapshot) == (
        ResumeAfterTestFix(),
        UpdateTask(architect_job_id=None, failures=0),
        EnsureEpicRunning(),
    )


def test_terminal_with_pending_architect_is_noop():
    snapshot = _input(
        job_status=S.STATUS_FAILED,
        task_architect_job_id="arch4",
        architect_job_done=False,
    )
    assert decide(snapshot) == ()


def test_terminal_after_architect_with_active_tester_resumes_after_test_fix():
    snapshot = _input(
        job_status=S.STATUS_STOPPED,
        task_outcome="",
        task_architect_job_id=None,
        task_architect_answers=1,
        tester_active=True,
    )
    assert decide(snapshot) == (
        ResumeAfterTestFix(),
        UpdateTask(failures=0),
        EnsureEpicRunning(),
    )


def test_stopped_first_time_updates_outcome_and_spawns_architect_when_allowed():
    snapshot = _input(job_status=S.STATUS_STOPPED, task_outcome="")
    assert decide(snapshot) == (
        UpdateTask(outcome=OUTCOME_STOPPED, failures=0, set_marked=True),
        SpawnArchitect(
            "Эпик ep1, задача 2 (Impl), задание job7: остановлено."
            " Верни в очередь (devlab_resume) или правь план."
        ),
    )


def test_stopped_without_architect_or_limit_exhausted_waits_owner():
    expected = WaitOwner(
        "Эпик ep1, задача 2 (Impl), задание job7: остановлено."
        " Верни в очередь (devlab_resume) или правь план."
    )
    no_arch = _input(job_status=S.STATUS_STOPPED, task_outcome=OUTCOME_STOPPED, architect=False)
    exhausted = _input(
        job_status=S.STATUS_STOPPED,
        task_outcome=OUTCOME_STOPPED,
        task_architect_answers=S.EPIC_MAX_ARCHITECT_ANSWERS,
    )
    assert decide(no_arch) == (expected,)
    assert decide(exhausted) == (expected,)


def test_stopped_already_marked_does_not_rewrite_outcome():
    snapshot = _input(job_status=S.STATUS_STOPPED, task_outcome=OUTCOME_STOPPED)
    actions = decide(snapshot)
    assert not any(isinstance(action, UpdateTask) for action in actions)
    assert len(actions) == 1 and isinstance(actions[0], SpawnArchitect)


def test_failed_below_limit_increments_failures_and_auto_resumes():
    snapshot = _input(job_status=S.STATUS_FAILED, task_outcome="", task_failures=0)
    assert decide(snapshot) == (
        UpdateTask(outcome=OUTCOME_FAILED, failures=1, set_marked=True),
        AutoResumeFailed(RETRY_AFTER_FAILURE),
        UpdateTask(outcome="", set_marked=False),
    )


def test_failed_at_limit_spawns_architect_when_allowed():
    snapshot = _input(
        job_status=S.STATUS_FAILED,
        task_outcome="",
        task_failures=S.EPIC_MAX_TASK_FAILURES - 1,
    )
    assert decide(snapshot) == (
        UpdateTask(outcome=OUTCOME_FAILED, failures=S.EPIC_MAX_TASK_FAILURES, set_marked=True),
        SpawnArchitect(
            f"Эпик ep1, задача 2 (Impl), задание job7: провал {S.EPIC_MAX_TASK_FAILURES} раз подряд."
            " Остальные задачи не стартуют: смени модель или поправь задачу и верни задание"
            " (devlab_resume)."
        ),
    )


def test_failed_at_limit_without_architect_waits_owner():
    snapshot = _input(
        job_status=S.STATUS_FAILED,
        task_outcome=OUTCOME_FAILED,
        task_failures=S.EPIC_MAX_TASK_FAILURES,
        architect=False,
    )
    assert decide(snapshot) == (
        WaitOwner(
            f"Эпик ep1, задача 2 (Impl), задание job7: провал {S.EPIC_MAX_TASK_FAILURES} раз подряд."
            " Остальные задачи не стартуют: смени модель или поправь задачу и верни задание"
            " (devlab_resume)."
        ),
    )


def test_failed_already_marked_does_not_double_increment_failures():
    snapshot = _input(
        job_status=S.STATUS_FAILED,
        task_outcome=OUTCOME_FAILED,
        task_failures=S.EPIC_MAX_TASK_FAILURES,
    )
    actions = decide(snapshot)
    assert not any(isinstance(action, UpdateTask) for action in actions)
    assert len(actions) == 1 and isinstance(actions[0], SpawnArchitect)
