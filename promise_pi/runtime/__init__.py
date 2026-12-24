"""Runtime 状态与事件的轻量导出。"""

from .events import EventType, make_event
from .state import (
    GOAL_TERMINAL,
    GOAL_TRANSITIONS,
    TASK_TERMINAL,
    TASK_TRANSITIONS,
    TERMINAL,
    GoalStatus,
    PauseReason,
    SessionStatus,
    TaskPhase,
    TaskStatus,
    assert_goal_transition,
    assert_transition,
    can_auto_resume,
    is_terminal,
)

__all__ = [
    "EventType",
    "GOAL_TERMINAL",
    "GOAL_TRANSITIONS",
    "GoalStatus",
    "PauseReason",
    "SessionStatus",
    "TASK_TERMINAL",
    "TASK_TRANSITIONS",
    "TERMINAL",
    "TaskPhase",
    "TaskStatus",
    "assert_goal_transition",
    "assert_transition",
    "can_auto_resume",
    "is_terminal",
    "make_event",
]
