"""任务、事件、快照与工具回执的持久化接口。

所有函数第一个参数是连接，不自行提交；需要写事务时由调用方使用
``with transaction(conn):`` 包住。只有 claim_task / heartbeat 这类执行权
入口不需要先持有 worker_id + lease_epoch，其余写接口都带栅栏校验。
"""

from datetime import datetime, timedelta, timezone
import json

from langchain_core.messages import BaseMessage, message_to_dict, messages_from_dict

from ..runtime.events import EventType, make_event
from ..runtime.state import (
    PauseReason,
    SessionStatus,
    TaskPhase,
    TaskStatus,
    can_auto_resume,
)


class LeaseLost(Exception):
    """当前 worker 已不再持有任务执行权。"""


_AUTO_RESUME_REASONS = tuple(
    reason.value for reason in PauseReason if can_auto_resume(reason)
)
_TOOL_RESULT_STATUSES = frozenset({"success", "error", "unknown"})
_MANUAL_DECISIONS = frozenset({"success", "error", "retry"})


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _after(seconds: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def _value(value):
    return value.value if hasattr(value, "value") else value


def _row(row) -> dict | None:
    return dict(row) if row is not None else None


def _rows(rows) -> list[dict]:
    return [dict(row) for row in rows]


def _json_text(value, default=None):
    if value is None:
        return default
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _serialize_messages(messages) -> str:
    if not messages:
        return "[]"
    items = [
        message_to_dict(message) if isinstance(message, BaseMessage) else message
        for message in messages
    ]
    return json.dumps(items, ensure_ascii=False)


def _task_refs(conn, task_id):
    row = conn.execute(
        "SELECT session_id, goal_id FROM tasks WHERE task_id = ?", (task_id,)
    ).fetchone()
    if row is None:
        return None, None
    return row["session_id"], row["goal_id"]


def _require_lease(conn, task_id, worker_id, lease_epoch, *, status=None) -> None:
    sql = (
        "UPDATE tasks SET updated_at = ? "
        "WHERE task_id = ? AND worker_id = ? AND lease_epoch = ?"
    )
    params = [_now(), task_id, worker_id, lease_epoch]
    if status is not None:
        sql += " AND status = ?"
        params.append(_value(status))
    cursor = conn.execute(sql, params)
    if cursor.rowcount != 1:
        raise LeaseLost(f"任务 {task_id} 的执行权已失效或当前状态不允许该写入")


def create_session(conn, session_id, title=None) -> dict:
    now = _now()
    conn.execute(
        "INSERT INTO sessions(session_id, title, status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (session_id, title, SessionStatus.active.value, now, now),
    )
    return get_session(conn, session_id)


def get_session(conn, session_id) -> dict | None:
    return _row(
        conn.execute("SELECT * FROM sessions WHERE session_id = ?", (session_id,)).fetchone()
    )


def create_turn(conn, task_id, session_id, prompt, workspace, turn_index=0) -> dict:
    now = _now()
    conn.execute(
        "INSERT INTO tasks(task_id, prompt, workspace, status, phase, session_id, "
        "turn_index, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            task_id,
            prompt,
            workspace,
            TaskStatus.pending.value,
            TaskPhase.await_model.value,
            session_id,
            turn_index,
            now,
            now,
        ),
    )
    return get_task(conn, task_id)


def get_task(conn, task_id) -> dict | None:
    return _row(
        conn.execute("SELECT * FROM tasks WHERE task_id = ?", (task_id,)).fetchone()
    )


def list_tasks(conn, session_id=None, status=None) -> list[dict]:
    clauses, params = [], []
    if session_id is not None:
        clauses.append("session_id = ?")
        params.append(session_id)
    if status is not None:
        clauses.append("status = ?")
        params.append(_value(status))
    sql = "SELECT * FROM tasks"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY created_at, task_id"
    return _rows(conn.execute(sql, params).fetchall())


def list_events(conn, *, task_id=None, session_id=None, goal_id=None) -> list[dict]:
    clauses, params = [], []
    if task_id is not None:
        clauses.append("task_id = ?")
        params.append(task_id)
    if session_id is not None:
        clauses.append("session_id = ?")
        params.append(session_id)
    if goal_id is not None:
        clauses.append("goal_id = ?")
        params.append(goal_id)
    sql = "SELECT * FROM events"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY event_id"
    return _rows(conn.execute(sql, params).fetchall())


def append_event(
    conn, event, *, task_id=None, session_id=None, goal_id=None,
    summary=None, duration_ms=None, tokens=None,
) -> dict:
    if not isinstance(event, dict) or "type" not in event or "ts" not in event:
        raise ValueError("event 必须包含 type、ts、data")
    event_type = EventType(event["type"]).value
    data_json = _json_text(event.get("data", {}), "{}")
    created_at = event["ts"]

    seq = None
    if task_id is not None:
        task_session, task_goal = _task_refs(conn, task_id)
        if session_id is None:
            session_id = task_session
        if goal_id is None:
            goal_id = task_goal
        row = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 AS next FROM events WHERE task_id = ?",
            (task_id,),
        ).fetchone()
        seq = int(row["next"])

    cursor = conn.execute(
        "INSERT INTO events(session_id, task_id, goal_id, seq, event_type, summary, "
        "data_json, duration_ms, tokens, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id,
            task_id,
            goal_id,
            seq,
            event_type,
            summary,
            data_json,
            duration_ms,
            tokens,
            created_at,
        ),
    )
    return _row(
        conn.execute("SELECT * FROM events WHERE event_id = ?", (cursor.lastrowid,)).fetchone()
    )


def claim_task(conn, task_id, worker_id, lease_seconds) -> int | None:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds 必须大于 0")
    now = _now()
    expires = _after(lease_seconds)
    placeholders = ", ".join("?" for _ in _AUTO_RESUME_REASONS)
    cursor = conn.execute(
        f"""
        UPDATE tasks
        SET status = ?, pause_reason = NULL, worker_id = ?,
            lease_epoch = lease_epoch + 1, heartbeat_at = ?, lease_expires_at = ?,
            updated_at = ?
        WHERE task_id = ? AND (
            status = ?
            OR (status = ? AND pause_reason IN ({placeholders}))
            OR (status = ? AND lease_expires_at IS NOT NULL AND lease_expires_at < ?)
        )
        """,
        (
            TaskStatus.running.value,
            worker_id,
            now,
            expires,
            now,
            task_id,
            TaskStatus.pending.value,
            TaskStatus.paused.value,
            *_AUTO_RESUME_REASONS,
            TaskStatus.running.value,
            now,
        ),
    )
    if cursor.rowcount != 1:
        return None
    row = conn.execute(
        "SELECT lease_epoch FROM tasks WHERE task_id = ?", (task_id,)
    ).fetchone()
    return int(row["lease_epoch"])


def heartbeat(conn, task_id, worker_id, lease_epoch, lease_seconds) -> bool:
    if lease_seconds <= 0:
        raise ValueError("lease_seconds 必须大于 0")
    now = _now()
    cursor = conn.execute(
        "UPDATE tasks SET heartbeat_at = ?, lease_expires_at = ?, updated_at = ? "
        "WHERE task_id = ? AND worker_id = ? AND lease_epoch = ? AND status = ?",
        (now, _after(lease_seconds), now, task_id, worker_id, lease_epoch, TaskStatus.running.value),
    )
    return cursor.rowcount == 1


def list_expired_leases(conn, now=None) -> list[dict]:
    if now is None:
        now = _now()
    elif isinstance(now, datetime):
        now = now.isoformat()
    return _rows(
        conn.execute(
            "SELECT * FROM tasks WHERE status = ? AND lease_expires_at IS NOT NULL "
            "AND lease_expires_at < ? ORDER BY lease_expires_at",
            (TaskStatus.running.value, now),
        ).fetchall()
    )


def reserve_model_call(conn, task_id, worker_id, lease_epoch) -> int:
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    conn.execute(
        "UPDATE tasks SET model_calls = model_calls + 1, updated_at = ? WHERE task_id = ?",
        (_now(), task_id),
    )
    return int(
        conn.execute("SELECT model_calls FROM tasks WHERE task_id = ?", (task_id,)).fetchone()[
            "model_calls"
        ]
    )


def commit_model_reply(
    conn, task_id, worker_id, lease_epoch, *,
    phase, history, messages, pending_calls=None,
    candidate_answer=None, summary_json=None, event=None,
    tokens_in=None, tokens_out=None, cost_cents=None,
) -> dict:
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    phase_value = None if phase is None else TaskPhase(phase).value
    version = int(
        conn.execute(
            "SELECT COALESCE(MAX(version), 0) + 1 AS next FROM task_snapshots WHERE task_id = ?",
            (task_id,),
        ).fetchone()["next"]
    )
    now = _now()
    conn.execute(
        "INSERT INTO task_snapshots(task_id, version, phase, history_json, messages_json, "
        "pending_calls_json, candidate_answer, summary_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            task_id,
            version,
            phase_value,
            _serialize_messages(history),
            _serialize_messages(messages),
            _json_text(pending_calls, "[]"),
            candidate_answer,
            _json_text(summary_json),
            now,
        ),
    )
    sets, params = ["phase = ?", "updated_at = ?"], [phase_value, now]
    for column, value in (
        ("tokens_in", tokens_in),
        ("tokens_out", tokens_out),
        ("cost_cents", cost_cents),
    ):
        if value is not None:
            sets.append(f"{column} = ?")
            params.append(value)
    params.append(task_id)
    conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE task_id = ?", params)
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_snapshot(conn, task_id, version)


def get_snapshot(conn, task_id, version=None) -> dict | None:
    if version is None:
        row = conn.execute(
            "SELECT * FROM task_snapshots WHERE task_id = ? ORDER BY version DESC LIMIT 1",
            (task_id,),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM task_snapshots WHERE task_id = ? AND version = ?",
            (task_id, version),
        ).fetchone()
    return _row(row)


def get_latest_snapshot(conn, task_id) -> dict | None:
    return get_snapshot(conn, task_id)


def get_snapshot_messages(conn, task_id, version=None, *, history=False) -> list[BaseMessage]:
    snapshot = get_snapshot(conn, task_id, version)
    if snapshot is None:
        return []
    raw = snapshot["history_json" if history else "messages_json"]
    if not raw:
        return []
    return messages_from_dict(json.loads(raw))


def mark_tool_started(
    conn, task_id, batch, call_id, exec_pid, worker_id, lease_epoch, *,
    tool_name, args, pre_state=None,
) -> dict:
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    existing = get_tool_call(conn, task_id, batch, call_id)
    if existing is not None and existing["status"] in {"success", "error"}:
        raise ValueError("该工具调用已有结果，不能重新开始")
    conn.execute(
        "INSERT INTO tool_calls(task_id, batch, call_id, tool_name, args_json, pre_state, "
        "exec_pid, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(task_id, batch, call_id) DO UPDATE SET "
        "tool_name = excluded.tool_name, args_json = excluded.args_json, "
        "pre_state = excluded.pre_state, exec_pid = excluded.exec_pid, "
        "status = excluded.status, receipt_json = NULL, duration_ms = NULL",
        (
            task_id,
            batch,
            call_id,
            tool_name,
            _json_text(args, "{}"),
            pre_state,
            exec_pid,
            "running",
        ),
    )
    return get_tool_call(conn, task_id, batch, call_id)


def get_tool_call(conn, task_id, batch, call_id) -> dict | None:
    return _row(
        conn.execute(
            "SELECT * FROM tool_calls WHERE task_id = ? AND batch = ? AND call_id = ?",
            (task_id, batch, call_id),
        ).fetchone()
    )


def list_tool_calls(conn, task_id, *, batch=None, status=None) -> list[dict]:
    clauses, params = ["task_id = ?"], [task_id]
    if batch is not None:
        clauses.append("batch = ?")
        params.append(batch)
    if status is not None:
        clauses.append("status = ?")
        params.append(_value(status))
    return _rows(
        conn.execute(
            f"SELECT * FROM tool_calls WHERE {' AND '.join(clauses)} ORDER BY batch, call_id",
            params,
        ).fetchall()
    )


def commit_tool_result(
    conn, task_id, batch, call_id, worker_id, lease_epoch, *,
    status, receipt, cursor=None, duration_ms=None, event=None,
) -> dict:
    if status not in _TOOL_RESULT_STATUSES:
        raise ValueError("status 必须是 success、error 或 unknown")
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    cursor_row = conn.execute(
        "UPDATE tool_calls SET status = ?, receipt_json = ?, duration_ms = ? "
        "WHERE task_id = ? AND batch = ? AND call_id = ?",
        (
            status,
            _json_text(receipt),
            duration_ms,
            task_id,
            batch,
            call_id,
        ),
    )
    if cursor_row.rowcount != 1:
        raise ValueError("工具调用不存在")
    if cursor is not None:
        snapshot = get_snapshot(conn, task_id)
        if snapshot is None:
            raise ValueError("尚无快照，无法更新游标")
        conn.execute(
            "UPDATE task_snapshots SET cursor = ? WHERE task_id = ? AND version = ?",
            (_json_text(cursor), task_id, snapshot["version"]),
        )
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_tool_call(conn, task_id, batch, call_id)


def commit_verification(
    conn, task_id, worker_id, lease_epoch, *, passed, output=None, event=None,
) -> dict:
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    if output is not None:
        conn.execute(
            "UPDATE tasks SET result = ?, updated_at = ? WHERE task_id = ?",
            (output, _now(), task_id),
        )
    if event is None:
        event = make_event(
            EventType.verify_passed if passed else EventType.verify_failed,
            task_id=task_id,
            output=output,
        )
    append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)


def pause_task(conn, task_id, worker_id, lease_epoch, reason, *, event=None) -> dict:
    pause_reason = PauseReason(reason).value
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    cursor = conn.execute(
        "UPDATE tasks SET status = ?, pause_reason = ?, updated_at = ? "
        "WHERE task_id = ? AND status = ?",
        (
            TaskStatus.paused.value,
            pause_reason,
            _now(),
            task_id,
            TaskStatus.running.value,
        ),
    )
    if cursor.rowcount != 1:
        raise ValueError("任务不在 running 状态，不能暂停")
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)


def resume_task(conn, task_id, worker_id, lease_epoch, *, event=None) -> dict:
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.paused)
    cursor = conn.execute(
        "UPDATE tasks SET status = ?, pause_reason = NULL, updated_at = ? "
        "WHERE task_id = ? AND status = ?",
        (TaskStatus.running.value, _now(), task_id, TaskStatus.paused.value),
    )
    if cursor.rowcount != 1:
        raise ValueError("任务不在 paused 状态，不能恢复")
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)


def request_cancel(conn, task_id) -> bool:
    cursor = conn.execute(
        "UPDATE tasks SET cancel_requested = 1, updated_at = ? WHERE task_id = ?",
        (_now(), task_id),
    )
    return cursor.rowcount == 1


def cancel_task(conn, task_id, worker_id, lease_epoch, *, event=None) -> dict:
    """执行者在安全边界把 running 任务落为 cancelled。"""
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    cursor = conn.execute(
        "UPDATE tasks SET status = ?, pause_reason = NULL, cancel_requested = 1, "
        "updated_at = ? WHERE task_id = ? AND status = ?",
        (
            TaskStatus.cancelled.value,
            _now(),
            task_id,
            TaskStatus.running.value,
        ),
    )
    if cursor.rowcount != 1:
        raise ValueError("任务不在 running 状态，不能取消")
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)


def cancel_paused_task(conn, task_id, *, event=None) -> dict:
    """用户动作：直接取消 paused 任务，不校验 worker/lease。"""
    task = get_task(conn, task_id)
    if task is None or task["status"] != TaskStatus.paused.value:
        raise ValueError("只有 paused 任务可以由用户直接取消")
    cursor = conn.execute(
        "UPDATE tasks SET status = ?, pause_reason = NULL, cancel_requested = 1, "
        "updated_at = ? WHERE task_id = ? AND status = ?",
        (
            TaskStatus.cancelled.value,
            _now(),
            task_id,
            TaskStatus.paused.value,
        ),
    )
    if cursor.rowcount != 1:
        raise ValueError("任务不在 paused 状态，不能取消")
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)


def resolve_unknown(conn, task_id, call_id, decision, *, batch=None) -> dict:
    if decision not in _MANUAL_DECISIONS:
        raise ValueError("decision 必须是 success、error 或 retry")
    task = get_task(conn, task_id)
    if task is None:
        raise ValueError("任务不存在")
    if (
        task["status"] != TaskStatus.paused.value
        or task["pause_reason"] != PauseReason.unknown_effect.value
    ):
        raise ValueError("只有 paused(unknown_effect) 的任务可以人工核对")

    if batch is None:
        rows = conn.execute(
            "SELECT * FROM tool_calls WHERE task_id = ? AND call_id = ? ORDER BY batch DESC",
            (task_id, call_id),
        ).fetchall()
        if len(rows) != 1:
            raise ValueError("call_id 不唯一或不存在，请指定 batch")
        call = rows[0]
    else:
        call = conn.execute(
            "SELECT * FROM tool_calls WHERE task_id = ? AND batch = ? AND call_id = ?",
            (task_id, batch, call_id),
        ).fetchone()
        if call is None:
            raise ValueError("工具调用不存在")
    if call["status"] not in {"running", "unknown"}:
        raise ValueError("只有 running 或 unknown 的工具调用可以人工核对")
    if call["receipt_json"] is not None:
        raise ValueError("该工具调用已有回执")

    if decision == "retry":
        conn.execute(
            "UPDATE tool_calls SET status = ?, receipt_json = NULL, exec_pid = NULL, "
            "duration_ms = NULL WHERE task_id = ? AND batch = ? AND call_id = ?",
            ("pending", task_id, call["batch"], call_id),
        )
    else:
        receipt = json.dumps(
            {"resolved_by": "manual", "decision": decision}, ensure_ascii=False
        )
        conn.execute(
            "UPDATE tool_calls SET status = ?, receipt_json = ? "
            "WHERE task_id = ? AND batch = ? AND call_id = ?",
            (decision, receipt, task_id, call["batch"], call_id),
        )
    conn.execute(
        "UPDATE tasks SET pause_reason = ?, updated_at = ? WHERE task_id = ?",
        (PauseReason.interrupted.value, _now(), task_id),
    )
    return get_task(conn, task_id)


def create_initial_snapshot(
    conn, task_id, worker_id, lease_epoch, *, history, messages, event=None
) -> dict:
    """创建任务的第一份快照；已有快照时原样返回，不重复初始化。"""
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    latest = get_snapshot(conn, task_id)
    if latest is not None:
        return latest
    conn.execute(
        "INSERT INTO task_snapshots(task_id, version, phase, history_json, messages_json, "
        "pending_calls_json, cursor, candidate_answer, summary_json, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, NULL, ?)",
        (
            task_id,
            1,
            TaskPhase.await_model.value,
            _serialize_messages(history),
            _serialize_messages(messages),
            "[]",
            _now(),
        ),
    )
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_snapshot(conn, task_id, 1)


def finish_step(
    conn, task_id, worker_id, lease_epoch, *, messages=None, event=None
) -> dict:
    """结束一个工具批次：step_count + 1、回到 await_model、保存完整消息。"""
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    now = _now()
    conn.execute(
        "UPDATE tasks SET step_count = step_count + 1, phase = ?, updated_at = ? "
        "WHERE task_id = ?",
        (TaskPhase.await_model.value, now, task_id),
    )
    snapshot = get_snapshot(conn, task_id)
    if snapshot is not None:
        sets = ["phase = ?", "pending_calls_json = ?", "cursor = NULL"]
        params = [TaskPhase.await_model.value, "[]"]
        if messages is not None:
            sets.append("messages_json = ?")
            params.append(_serialize_messages(messages))
        params.extend([task_id, snapshot["version"]])
        conn.execute(
            f"UPDATE task_snapshots SET {', '.join(sets)} "
            "WHERE task_id = ? AND version = ?",
            params,
        )
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)


def fail_task(
    conn, task_id, worker_id, lease_epoch, *, error=None, event=None
) -> dict:
    """把当前任务置为 failed；只允许 running 状态。"""
    _require_lease(conn, task_id, worker_id, lease_epoch, status=TaskStatus.running)
    sets = ["status = ?", "pause_reason = NULL", "updated_at = ?"]
    params = [TaskStatus.failed.value, _now()]
    if error is not None:
        sets.append("result = ?")
        params.append(error)
    params.append(task_id)
    conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE task_id = ?", params)
    if event is not None:
        append_event(conn, event, task_id=task_id)
    return get_task(conn, task_id)
