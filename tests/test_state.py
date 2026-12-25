"""Offline tests for iteration 2 runtime state and event semantics."""

from datetime import datetime, timedelta

import pytest

from promise_pi.runtime import (
    GOAL_TERMINAL,
    GOAL_TRANSITIONS,
    TASK_TERMINAL,
    TASK_TRANSITIONS,
    EventType,
    GoalStatus,
    PauseReason,
    SessionStatus,
    TaskPhase,
    TaskStatus,
    assert_goal_transition,
    assert_transition,
    can_auto_resume,
    is_terminal,
    make_event,
)

ALL_TASK = list(TaskStatus)
ALL_GOAL = list(GoalStatus)
MANUAL_RESUME_REASONS = {
    PauseReason.unknown_effect,
    PauseReason.approval_required,
    PauseReason.sandbox_unavailable,
}
REQUIRED_EVENTS = {
    "goal_created", "goal_evaluated", "goal_achieved", "goal_blocked", "goal_paused",
    "goal_resumed", "goal_cancelled", "session_created", "turn_created", "turn_started",
    "turn_paused", "turn_resumed", "turn_completed", "turn_failed", "turn_cancelled",
    "model_requested", "model_replied", "tool_started", "tool_finished", "tool_blocked",
    "verify_passed", "verify_failed", "verify_pending", "context_summarized", "plan_updated",
    "stagnation_detected", "lease_taken_over", "takeover_skipped", "worker_heartbeat",
    "budget_exceeded",
}


def test_enum_members():
    assert [status.value for status in TaskStatus] == [
        "pending", "running", "paused", "completed", "failed", "cancelled",
    ]
    assert [phase.value for phase in TaskPhase] == ["await_model", "await_tools", "await_verify"]
    assert len(PauseReason) == 8
    assert [status.value for status in SessionStatus] == ["active", "paused", "closed"]
    assert [status.value for status in GoalStatus] == [
        "active", "paused", "achieved", "blocked", "abandoned",
    ]


def test_all_legal_task_transitions_pass():
    for old, targets in TASK_TRANSITIONS.items():
        for new in targets:
            assert_transition(old, new)
            assert_transition(old.value, new.value)


def test_illegal_task_transitions_raise():
    for old in ALL_TASK:
        for new in ALL_TASK:
            if new in TASK_TRANSITIONS[old]:
                continue
            with pytest.raises(ValueError):
                assert_transition(old, new)


def test_terminal_task_statuses_cannot_leave():
    for status in TASK_TERMINAL:
        for new in ALL_TASK:
            with pytest.raises(ValueError):
                assert_transition(status, new)


def test_terminal_sets_match_transition_tables():
    assert set(TASK_TERMINAL) == {
        status for status, targets in TASK_TRANSITIONS.items() if not targets
    }
    assert set(GOAL_TERMINAL) == {
        status for status, targets in GOAL_TRANSITIONS.items() if not targets
    }


def test_goal_transitions():
    for old, targets in GOAL_TRANSITIONS.items():
        for new in targets:
            assert_goal_transition(old, new)
    for old in ALL_GOAL:
        for new in ALL_GOAL:
            if new in GOAL_TRANSITIONS[old]:
                continue
            with pytest.raises(ValueError):
                assert_goal_transition(old, new)


def test_goal_allows_pause_cycle_and_blocked_recovery():
    assert_goal_transition(GoalStatus.active, GoalStatus.paused)
    assert_goal_transition(GoalStatus.paused, GoalStatus.active)
    assert_goal_transition(GoalStatus.blocked, GoalStatus.active)


def test_goal_terminal_statuses_cannot_leave():
    for status in GOAL_TERMINAL:
        for new in ALL_GOAL:
            with pytest.raises(ValueError):
                assert_goal_transition(status, new)


def test_is_terminal():
    for status in ALL_TASK:
        assert is_terminal(status) is (status in TASK_TERMINAL)
    for status in ALL_GOAL:
        assert is_terminal(status) is (status in GOAL_TERMINAL)
    assert is_terminal("completed") is True
    assert is_terminal("paused") is False


@pytest.mark.parametrize("reason", list(PauseReason))
def test_can_auto_resume(reason):
    assert can_auto_resume(reason) is (reason not in MANUAL_RESUME_REASONS)


def test_can_auto_resume_accepts_enum_and_string():
    assert can_auto_resume(PauseReason.unknown_effect) is False
    assert can_auto_resume("budget") is True


def test_event_names_are_unique_and_complete():
    names = [event.value for event in EventType]
    assert len(names) == len(EventType)
    assert len(names) == len(set(names))
    assert REQUIRED_EVENTS <= set(names)


def test_make_event_shape_and_utc_timestamp():
    event = make_event(EventType.turn_started, task_id="t1", turn_index=2)
    assert set(event) == {"type", "ts", "data"}
    assert event["type"] == "turn_started"
    assert event["data"] == {"task_id": "t1", "turn_index": 2}

    parsed = datetime.fromisoformat(event["ts"])
    assert parsed.tzinfo is not None
    assert parsed.utcoffset() == timedelta(0)


def test_make_event_accepts_string_type_and_empty_data():
    event = make_event("worker_heartbeat")
    assert event["type"] == "worker_heartbeat"
    assert event["data"] == {}


def test_make_event_rejects_unknown_type():
    with pytest.raises(ValueError):
        make_event("not_an_event")
