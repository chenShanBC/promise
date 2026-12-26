"""执行一条任务，并保留多轮对话历史。

迭代 4 起，真正的循环在 runtime.engine 中；这里保留旧的 run_task 签名与
返回码语义，作为 CLI 和旧调用方的兼容包装。
"""

from pathlib import Path
import sqlite3
import uuid

from langchain_core.messages import AIMessage, ToolMessage

from .redaction import SecretRedactor
from .runtime.engine import Engine, default_db_path
from .runtime.events import EventType, make_event
from .store import (
    append_event,
    connect,
    create_session,
    create_turn,
    get_task,
    init_db,
    transaction,
)


def _terminal_sink(event) -> None:
    """把已提交的工具事件打印到终端，不打印模型正文或工具回执。"""
    data = event.get("data", {})
    if event.get("type") == EventType.tool_started.value:
        print(f"[tool] {data.get('tool_name')}", flush=True)
    elif event.get("type") == EventType.tool_finished.value:
        print(f"[tool] {data.get('tool_name')}: {data.get('status')}", flush=True)


def _print_result(result) -> None:
    if result.kind == "completed" or (
        result.kind == "paused" and result.reason == "approval_required"
    ):
        if result.answer is not None:
            print(f"\n回答: {result.answer}")
        return
    if result.kind == "failed":
        if result.reason == "invalid_reply":
            print("模型回复不完整或工具调用格式无效")
        elif result.error:
            print(result.error)
        else:
            print(f"任务失败：{result.reason}")
        return
    if result.kind == "cancelled":
        print("任务已取消")
        return
    if result.kind == "paused":
        if result.reason == "budget":
            if result.budget_kind == "model_calls":
                print("已达到模型调用上限")
            else:
                print(f"已达到预算上限（{result.budget_kind}）")
        elif result.reason == "stagnation":
            print(f"检测到停滞（{result.stagnation_kind or 'stagnation'}）")
        elif result.error:
            print(result.error)
        elif result.reason == "interrupted":
            print("任务已中断")
        return
    if result.error:
        print(result.error)


def run_task(
    model,
    tools_map,
    history,
    task,
    max_model_calls,
    *,
    redactor=None,
    workspace=None,
    max_steps=None,
    max_tokens=None,
    max_cost_cents=None,
    max_runtime=None,
):
    redactor = redactor or SecretRedactor()
    workspace_path = Path(workspace if workspace is not None else Path.cwd()).resolve()
    db_path = default_db_path()
    init_db(db_path)
    conn = connect(db_path)
    task_id = str(uuid.uuid4())
    session_id = str(uuid.uuid4())
    try:
        with transaction(conn):
            create_session(conn, session_id)
            append_event(
                conn,
                make_event(EventType.session_created, session_id=session_id),
                session_id=session_id,
            )
            create_turn(
                conn,
                task_id,
                session_id,
                redactor.text(task),
                str(workspace_path),
            )
            append_event(
                conn,
                make_event(
                    EventType.turn_created,
                    task_id=task_id,
                    turn_index=0,
                ),
                task_id=task_id,
            )

        print(f"任务 ID: {task_id}", flush=True)
        engine = Engine(
            conn,
            model,
            tools_map,
            db_path=db_path,
            worker_id=str(uuid.uuid4()),
            redactor=redactor,
            max_model_calls=max_model_calls,
            max_steps=max_steps,
            max_tokens=max_tokens,
            max_cost_cents=max_cost_cents,
            max_runtime=max_runtime,
            event_sink=_terminal_sink,
        )
        result = engine.run_to_completion(task_id, initial_history=history)
        try:
            messages = engine.get_messages(task_id)
        except sqlite3.Error:
            messages = []
        if any(isinstance(message, (AIMessage, ToolMessage)) for message in messages):
            history.extend(messages)

        if result.interrupted:
            status = result.task["status"] if result.task else "unknown"
            reason = result.task["pause_reason"] if result.task else None
            detail = f"（{reason}）" if reason else ""
            print(f"任务 {task_id} 状态: {status}{detail}")
            raise KeyboardInterrupt

        final_task = result.task or get_task(conn, task_id)
        if final_task is not None:
            print(
                f"任务 {task_id} 状态: {final_task['status']} "
                f"model_calls={final_task['model_calls']} "
                f"tokens_in={final_task['tokens_in']} "
                f"tokens_out={final_task['tokens_out']}"
            )
        _print_result(result)
        if result.kind == "completed":
            return 0
        if (
            result.kind == "paused"
            and result.reason == "approval_required"
            and result.answer is not None
        ):
            return 0
        return 1
    finally:
        conn.close()
