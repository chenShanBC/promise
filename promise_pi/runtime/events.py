"""事件类型与统一事件构造。

事件是只追加的历史记录：后续迭代只允许新增事件名，不允许改名或删除。
make_event 只构造字典，不写数据库、不打印、不发布。
"""

from datetime import datetime, timezone
from enum import Enum


class EventType(str, Enum):
    """运行过程中可记录的事件名；只允许新增，不允许改名或删除。"""

    goal_created = "goal_created"
    goal_evaluated = "goal_evaluated"
    goal_achieved = "goal_achieved"
    goal_blocked = "goal_blocked"
    goal_paused = "goal_paused"
    goal_resumed = "goal_resumed"
    goal_cancelled = "goal_cancelled"

    session_created = "session_created"

    turn_created = "turn_created"
    turn_started = "turn_started"
    turn_paused = "turn_paused"
    turn_resumed = "turn_resumed"
    turn_completed = "turn_completed"
    turn_failed = "turn_failed"
    turn_cancelled = "turn_cancelled"

    model_requested = "model_requested"
    model_replied = "model_replied"

    tool_started = "tool_started"
    tool_finished = "tool_finished"
    tool_blocked = "tool_blocked"

    verify_passed = "verify_passed"
    verify_failed = "verify_failed"
    verify_pending = "verify_pending"

    context_summarized = "context_summarized"
    plan_updated = "plan_updated"
    stagnation_detected = "stagnation_detected"
    lease_taken_over = "lease_taken_over"
    takeover_skipped = "takeover_skipped"
    worker_heartbeat = "worker_heartbeat"
    budget_exceeded = "budget_exceeded"


def make_event(type, **data) -> dict:
    """构造统一形状的事件字典：type、ts（UTC ISO8601）、data。"""
    event_type = type if isinstance(type, EventType) else EventType(type)
    return {
        "type": event_type.value,
        "ts": datetime.now(timezone.utc).isoformat(),
        "data": dict(data),
    }
