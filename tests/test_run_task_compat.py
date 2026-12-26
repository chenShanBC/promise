"""run_task 兼容包装：返回码、历史与数据库落盘。"""

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from promise_pi.agent import run_task
from promise_pi.runtime.engine import default_db_path
from promise_pi.store import (
    connect,
    get_latest_snapshot,
    list_tasks,
    list_tool_calls,
    request_cancel,
    transaction,
)


class FakeModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []

    def invoke(self, messages):
        self.calls.append(list(messages))
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply


def _db_tasks():
    conn = connect(default_db_path())
    try:
        return list_tasks(conn)
    finally:
        conn.close()


def test_no_tool_answer_returns_zero_and_persists_candidate(capsys):
    history = [SystemMessage(content="system")]
    model = FakeModel([AIMessage(content="fixture summarized")])

    assert run_task(model, {}, history, "Summarize the fixture", 1) == 0
    assert [message.content for message in history] == [
        "system",
        "Summarize the fixture",
        "fixture summarized",
    ]
    tasks = _db_tasks()
    assert len(tasks) == 1
    task = tasks[0]
    assert task["status"] == "paused"
    assert task["pause_reason"] == "approval_required"
    assert task["phase"] == "await_verify"
    conn = connect(default_db_path())
    try:
        assert get_latest_snapshot(conn, task["task_id"])["candidate_answer"] == "fixture summarized"
    finally:
        conn.close()
    assert "回答: fixture summarized" in capsys.readouterr().out


def test_two_tool_rounds_extend_history_without_duplicates(capsys):
    calls = []

    class FakeTool:
        def invoke(self, args):
            calls.append(args)
            return "file content"

    history = []
    model = FakeModel([
        AIMessage(
            content="",
            tool_calls=[{"name": "read", "args": {"path": "a.txt"}, "id": "c1"}],
        ),
        AIMessage(content="done"),
    ])

    assert run_task(model, {"read": FakeTool()}, history, "read a.txt", 2) == 0
    assert calls == [{"path": "a.txt"}]
    assert [type(message) for message in history] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
        AIMessage,
    ]
    assert history[-1].content == "done"
    tasks = _db_tasks()
    assert len(tasks) == 1
    task = tasks[0]
    assert task["status"] == "paused"
    assert task["pause_reason"] == "approval_required"
    conn = connect(default_db_path())
    try:
        assert [call["status"] for call in list_tool_calls(conn, task["task_id"])] == [
            "success"
        ]
    finally:
        conn.close()
    out = capsys.readouterr().out
    assert "[tool] read" in out
    assert "回答: done" in out


def test_model_failure_without_tools_keeps_history_unchanged(capsys):
    history = [SystemMessage(content="system")]
    model = FakeModel([RuntimeError("offline")])

    assert run_task(model, {}, history, "Summarize the fixture", 1) == 1
    assert history == [SystemMessage(content="system")]
    task = _db_tasks()[0]
    assert task["status"] == "paused"
    assert task["pause_reason"] == "interrupted"
    assert "模型请求失败（RuntimeError）" in capsys.readouterr().out


def test_model_failure_after_tool_keeps_completed_part(capsys):
    class FakeTool:
        def invoke(self, args):
            return "ok"

    history = []
    model = FakeModel([
        AIMessage(
            content="",
            tool_calls=[{"name": "read", "args": {"path": "a"}, "id": "c1"}],
        ),
        RuntimeError("offline"),
    ])

    assert run_task(model, {"read": FakeTool()}, history, "read a", 2) == 1
    assert [type(message) for message in history] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
    ]
    assert history[-1].content == "ok"
    task = _db_tasks()[0]
    assert task["pause_reason"] == "interrupted"
    assert capsys.readouterr().out.count("模型请求失败（RuntimeError）") == 1


def test_invalid_reply_returns_one_without_history(capsys):
    history = []
    model = FakeModel([AIMessage(content="cut", response_metadata={"finish_reason": "length"})])

    assert run_task(model, {}, history, "do it", 1) == 1
    assert history == []
    task = _db_tasks()[0]
    assert task["status"] == "failed"
    assert task["result"] == "模型回复不完整或工具调用格式无效"
    assert "模型回复不完整或工具调用格式无效" in capsys.readouterr().out


def test_last_tool_call_is_executed_then_pauses_for_budget(capsys):
    invoked = []

    class FakeTool:
        def invoke(self, args):
            invoked.append(args)
            return "ok"

    history = []
    model = FakeModel([
        AIMessage(
            content="",
            tool_calls=[{"name": "read", "args": {"path": "a"}, "id": "c1"}],
        )
    ])

    assert run_task(model, {"read": FakeTool()}, history, "read a", 1) == 1
    assert invoked == [{"path": "a"}]
    assert [type(message) for message in history] == [
        HumanMessage,
        AIMessage,
        ToolMessage,
    ]
    task = _db_tasks()[0]
    assert task["status"] == "paused"
    assert task["pause_reason"] == "budget"
    assert task["model_calls"] == 1
    assert task["step_count"] == 1
    assert "已达到模型调用上限" in capsys.readouterr().out


def test_keyboard_interrupt_pauses_and_reraises_with_task_id(capsys):
    history = []
    model = FakeModel([KeyboardInterrupt()])

    with pytest.raises(KeyboardInterrupt):
        run_task(model, {}, history, "do it", 1)

    task = _db_tasks()[0]
    assert task["status"] == "paused"
    assert task["pause_reason"] == "interrupted"
    out = capsys.readouterr().out
    assert task["task_id"] in out


def test_cancel_returns_one_and_prints_cancelled(capsys):
    class CancellingModel:
        def invoke(self, messages):
            conn = connect(default_db_path())
            try:
                task = list_tasks(conn)[0]
                with transaction(conn):
                    request_cancel(conn, task["task_id"])
            finally:
                conn.close()
            return AIMessage(content="done")

    history = []
    assert run_task(CancellingModel(), {}, history, "do it", 1) == 1
    assert history == []
    task = _db_tasks()[0]
    assert task["status"] == "cancelled"
    assert task["model_calls"] == 1
    assert "任务已取消" in capsys.readouterr().out
