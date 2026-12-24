"""状态语义：层级、枚举、迁移规则与纯函数。

层级：Session（持久会话，必选）→ Turn（= tasks 表的一行）→ step（Turn 内
一次模型-工具循环）。Goal 是挂在 Session 上的可选持续目标，一个 Session
至多一个；普通任务不挂 Goal。

本模块只定义数据语义和纯函数：不读写数据库、不调度、不改变任何状态。
调用方在真正修改状态之前用 assert_transition / assert_goal_transition 校验，
用 is_terminal 判断终态，用 can_auto_resume 决定暂停原因是否允许自动继续。
"""

from enum import Enum


class TaskStatus(str, Enum):
    """Turn（tasks 一行）的执行状态。"""

    pending = "pending"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class TaskPhase(str, Enum):
    """执行阶段：Turn 当前停在模型、工具还是验证。"""

    await_model = "await_model"
    await_tools = "await_tools"
    await_verify = "await_verify"


class PauseReason(str, Enum):
    """暂停原因；can_auto_resume 用它判断是否允许自动继续。"""

    budget = "budget"
    interrupted = "interrupted"
    unknown_effect = "unknown_effect"
    approval_required = "approval_required"
    context_limit = "context_limit"
    stagnation = "stagnation"
    sandbox_unavailable = "sandbox_unavailable"
    lease_lost = "lease_lost"


class SessionStatus(str, Enum):
    """Session 的状态。"""

    active = "active"
    paused = "paused"
    closed = "closed"


class GoalStatus(str, Enum):
    """Goal 的状态；paused 是用户主动暂停，blocked 是系统遇阻等人工。"""

    active = "active"
    paused = "paused"
    achieved = "achieved"
    blocked = "blocked"
    abandoned = "abandoned"


# 合法迁移表：键是当前状态，值是允许到达的下一个状态。
TASK_TRANSITIONS: dict[TaskStatus, frozenset[TaskStatus]] = {
    TaskStatus.pending: frozenset({TaskStatus.running}),
    TaskStatus.running: frozenset({
        TaskStatus.paused,
        TaskStatus.completed,
        TaskStatus.failed,
        TaskStatus.cancelled,
    }),
    TaskStatus.paused: frozenset({TaskStatus.running, TaskStatus.cancelled}),
    TaskStatus.completed: frozenset(),
    TaskStatus.failed: frozenset(),
    TaskStatus.cancelled: frozenset(),
}

GOAL_TRANSITIONS: dict[GoalStatus, frozenset[GoalStatus]] = {
    GoalStatus.active: frozenset({
        GoalStatus.paused,
        GoalStatus.achieved,
        GoalStatus.blocked,
        GoalStatus.abandoned,
    }),
    GoalStatus.paused: frozenset({GoalStatus.active, GoalStatus.abandoned}),
    GoalStatus.blocked: frozenset({GoalStatus.active, GoalStatus.abandoned}),
    GoalStatus.achieved: frozenset(),
    GoalStatus.abandoned: frozenset(),
}

# 终态集合显式导出，调用方不要散落硬编码状态字符串。
TASK_TERMINAL: frozenset[TaskStatus] = frozenset({
    TaskStatus.completed,
    TaskStatus.failed,
    TaskStatus.cancelled,
})
GOAL_TERMINAL: frozenset[GoalStatus] = frozenset({
    GoalStatus.achieved,
    GoalStatus.abandoned,
})
TERMINAL: frozenset[TaskStatus | GoalStatus] = TASK_TERMINAL | GOAL_TERMINAL

# 这些暂停原因必须先由人处理，不能自动续跑。
_MANUAL_RESUME_REASONS = frozenset({
    PauseReason.unknown_effect,
    PauseReason.approval_required,
    PauseReason.sandbox_unavailable,
})


def _as_task_status(value) -> TaskStatus:
    if isinstance(value, TaskStatus):
        return value
    try:
        return TaskStatus(value)
    except ValueError as exc:
        raise ValueError(f"未知的 TaskStatus: {value!r}") from exc


def _as_goal_status(value) -> GoalStatus:
    if isinstance(value, GoalStatus):
        return value
    try:
        return GoalStatus(value)
    except ValueError as exc:
        raise ValueError(f"未知的 GoalStatus: {value!r}") from exc


def assert_transition(old, new) -> None:
    """断言 Turn/Task 状态迁移合法；非法时抛 ValueError。"""
    old_status = _as_task_status(old)
    new_status = _as_task_status(new)
    if new_status not in TASK_TRANSITIONS[old_status]:
        raise ValueError(f"非法任务状态迁移: {old_status.value} -> {new_status.value}")


def assert_goal_transition(old, new) -> None:
    """断言 Goal 状态迁移合法；非法时抛 ValueError。"""
    old_status = _as_goal_status(old)
    new_status = _as_goal_status(new)
    if new_status not in GOAL_TRANSITIONS[old_status]:
        raise ValueError(f"非法 Goal 状态迁移: {old_status.value} -> {new_status.value}")


def is_terminal(status) -> bool:
    """判断状态是否终态；Task 和 Goal 的终态集合不同。"""
    if isinstance(status, TaskStatus):
        return status in TASK_TERMINAL
    if isinstance(status, GoalStatus):
        return status in GOAL_TERMINAL
    return status in TERMINAL


def can_auto_resume(reason) -> bool:
    """暂停原因本身是否允许自动续跑；执行权等其它条件由调用方另行判断。"""
    pause_reason = reason if isinstance(reason, PauseReason) else PauseReason(reason)
    return pause_reason not in _MANUAL_RESUME_REASONS
