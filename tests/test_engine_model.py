"""Tick 状态机：模型阶段、失败语义与执行权结果。"""

import json
import sqlite3

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

import promise_pi.runtime.engine as engine_module
from promise_pi.runtime.engine import Engine
from promise_pi.runtime.events import EventType, make_event
from promise_pi.runtime.lock import TaskLock
from promise_pi.runtime.state import PauseReason, TaskPhase, TaskStatus
from promise_pi.store import (
    LeaseLost,
    claim_task,
    connect,
    create_initial_snapshot,
    create_session,
    create_turn,
    get_latest_snapshot,
    get_snapshot,
    get_task,
    init_db,
    list_events,
    list_tool_calls,
    transaction,
)


@pytest.fixture
def conn(tmp_path):
    path = tmp_path / "promise.db"
    init_db(path)
    connection = connect(path)
    try:
        yield connection
    finally:
        connection.close()


def _make_task(conn, task_id="t1", workspace="/workspace"):
    with transaction(conn):
        if conn.execute("SELECT 1 FROM sessions WHERE session_id = 's1'").fetchone() is None:
            create_session(conn, "s1")
        create_turn(conn, task_id, "s1", "fix tests", workspace)


def _engine(conn, tmp_path, model, tools_map=None, **kwargs):
    return Engine(
        conn,
        model,
        tools_map or {},
        db_path=tmp_path / "promise.db",
        worker_id="w1",
        lease_seconds=30,
        **kwargs,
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


def _event_types(conn, task_id="t1"):
    return [event["event_type"] for event in list_events(conn, task_id=task_id)]


def test_no_tool_answer_pauses_approval_required(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([AIMessage(content="done")])
    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.answer == "done"
    assert result.interrupted is False
    task = get_task(conn, "t1")
    assert task["status"] == TaskStatus.paused.value
    assert task["phase"] == TaskPhase.await_verify.value
    assert task["pause_reason"] == PauseReason.approval_required.value
    assert get_latest_snapshot(conn, "t1")["candidate_answer"] == "done"
    events = _event_types(conn)
    assert {"turn_started", "model_requested", "model_replied", "turn_paused", "verify_pending"} <= set(
        events
    )


def test_invalid_reply_fails_task(conn, tmp_path):
    _make_task(conn)
    model = FakeModel([AIMessage(content="cut", response_metadata={"finish_reason": "length"})])
    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.kind == "failed"
    assert result.reason == "invalid_reply"
    assert result.interrupted is False
    task = get_task(conn, "t1")
    assert task["status"] == TaskStatus.failed.value
    assert task["result"] == "模型回复不完整或工具调用格式无效"
    assert "model_replied" not in _event_types(conn)
    assert "turn_failed" in _event_types(conn)


def test_model_exception_pauses_interrupted(conn, tmp_path):
    _make_task(conn)
    result = _engine(conn, tmp_path, FakeModel([RuntimeError("boom")])).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "interrupted"
    assert result.interrupted is False
    assert "模型请求失败（RuntimeError）" in result.error
    task = get_task(conn, "t1")
    assert task["status"] == "paused"
    assert task["pause_reason"] == "interrupted"


def test_reaching_model_limit_pauses_after_executing_tool_batch(conn, tmp_path):
    _make_task(conn)
    invoked = []

    class FakeTool:
        def invoke(self, args):
            invoked.append(args)
            return "ok"

    model = FakeModel([
        AIMessage(content="", tool_calls=[{"name": "read", "args": {"path": "a"}, "id": "c1"}])
    ])
    result = _engine(
        conn, tmp_path, model, {"read": FakeTool()}, max_model_calls=1
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "budget"
    assert result.budget_kind == "model_calls"
    assert invoked == [{"path": "a"}]
    assert [call["status"] for call in list_tool_calls(conn, "t1")] == ["success"]
    task = get_task(conn, "t1")
    assert task["model_calls"] == 1
    assert task["step_count"] == 1
    assert "model_replied" in _event_types(conn)
    events = list_events(conn, task_id="t1")
    budget = [event for event in events if event["event_type"] == "budget_exceeded"]
    assert len(budget) == 1
    assert json.loads(budget[0]["data_json"])["kind"] == "model_calls"


def test_initial_snapshot_and_initial_history(conn, tmp_path):
    _make_task(conn)
    history = [SystemMessage(content="system")]
    model = FakeModel([AIMessage(content="done")])
    result = _engine(conn, tmp_path, model).run_to_completion(
        "t1", initial_history=history
    )

    assert result.kind == "paused"
    assert [message.content for message in model.calls[0]] == ["system", "fix tests"]
    assert history == [SystemMessage(content="system")]
    snapshot = get_latest_snapshot(conn, "t1")
    assert json.loads(snapshot["history_json"])[0]["data"]["content"] == "system"


def test_manual_snapshot_and_message_reconstruction(conn, tmp_path):
    _make_task(conn)
    with transaction(conn):
        epoch = claim_task(conn, "t1", "w1", 30)
    with transaction(conn):
        create_initial_snapshot(
            conn,
            "t1",
            "w1",
            epoch,
            history=[SystemMessage(content="system")],
            messages=[HumanMessage(content="task")],
        )

    engine = _engine(conn, tmp_path, FakeModel([]))
    assert [message.content for message in engine.get_messages("t1")] == ["task"]
    assert [message.content for message in engine.get_model_messages("t1")] == [
        "system",
        "task",
    ]


def test_commit_database_error_returns_failed_db_error(conn, tmp_path, monkeypatch):
    _make_task(conn)
    model = FakeModel([AIMessage(content="done")])

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(engine_module, "commit_model_reply", boom)
    result = _engine(conn, tmp_path, model).run_to_completion("t1")

    assert result.kind == "failed"
    assert result.reason == "db_error"
    assert "OperationalError" in result.error
    task = get_task(conn, "t1")
    assert task["status"] == "running"
    assert task["phase"] == TaskPhase.await_model.value
    assert task["model_calls"] == 1


def test_event_sink_exception_does_not_change_result(conn, tmp_path):
    _make_task(conn)

    def broken_sink(event):
        raise RuntimeError("display failed")

    result = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), event_sink=broken_sink
    ).run_to_completion("t1")
    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.answer == "done"


def test_keyboard_interrupt_pauses_task(conn, tmp_path):
    _make_task(conn)
    result = _engine(conn, tmp_path, FakeModel([KeyboardInterrupt()])).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "interrupted"
    assert result.interrupted is True
    task = get_task(conn, "t1")
    assert task["status"] == "paused"
    assert task["pause_reason"] == "interrupted"


def test_keyboard_interrupt_pause_lease_lost(conn, tmp_path, monkeypatch):
    _make_task(conn)

    def lost(*args, **kwargs):
        raise LeaseLost("stolen")

    monkeypatch.setattr(engine_module, "pause_task", lost)
    result = _engine(conn, tmp_path, FakeModel([KeyboardInterrupt()])).run_to_completion("t1")

    assert result.kind == "lease_lost"
    assert result.reason == "lease_lost"
    assert result.interrupted is True


def test_keyboard_interrupt_pause_database_error(conn, tmp_path, monkeypatch):
    _make_task(conn)

    def db_error(*args, **kwargs):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(engine_module, "pause_task", db_error)
    result = _engine(conn, tmp_path, FakeModel([KeyboardInterrupt()])).run_to_completion("t1")

    assert result.kind == "failed"
    assert result.reason == "db_error"
    assert result.interrupted is True


def test_interrupt_before_claim_commit_rolls_back_and_releases_lock(
    conn, tmp_path, monkeypatch
):
    _make_task(conn)

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(engine_module, "create_initial_snapshot", interrupt)
    engine = _engine(conn, tmp_path, FakeModel([AIMessage(content="done")]))
    with pytest.raises(KeyboardInterrupt):
        engine.run_to_completion("t1")

    task = get_task(conn, "t1")
    assert task["status"] == "pending"
    assert task["lease_epoch"] == 0
    assert get_snapshot(conn, "t1") is None
    lock = TaskLock(engine.lock_dir, "t1")
    assert lock.acquire() is True
    lock.release()


def test_lease_lost_during_commit_returns_lease_lost(conn, tmp_path, monkeypatch):
    _make_task(conn)

    def stolen(*args, **kwargs):
        raise LeaseLost("stolen")

    monkeypatch.setattr(engine_module, "commit_model_reply", stolen)
    result = _engine(conn, tmp_path, FakeModel([AIMessage(content="done")])).run_to_completion("t1")

    assert result.kind == "lease_lost"
    assert result.reason == "lease_lost"
    assert result.task["status"] == "running"


def test_interrupt_after_verify_pause_reports_actual_state(conn, tmp_path):
    _make_task(conn)

    def sink(event):
        if event["type"] == "verify_pending":
            raise KeyboardInterrupt()

    result = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), event_sink=sink
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.interrupted is True
    assert get_task(conn, "t1")["pause_reason"] == "approval_required"


def test_claim_database_error_returns_failed_db_error(conn, tmp_path, monkeypatch):
    _make_task(conn)

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(engine_module, "claim_task", boom)
    result = _engine(conn, tmp_path, FakeModel([])).run_to_completion("t1")

    assert result.kind == "failed"
    assert result.reason == "db_error"
    assert "OperationalError" in result.error
    assert get_task(conn, "t1")["status"] == "pending"


def test_claim_lease_lost_returns_lease_lost(conn, tmp_path, monkeypatch):
    _make_task(conn)

    def stolen(*args, **kwargs):
        raise LeaseLost("stolen")

    monkeypatch.setattr(engine_module, "claim_task", stolen)
    result = _engine(conn, tmp_path, FakeModel([])).run_to_completion("t1")

    assert result.kind == "lease_lost"
    assert result.reason == "lease_lost"
    assert result.task["status"] == "pending"
