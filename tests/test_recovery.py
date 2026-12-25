"""恢复窗口、未知副作用与人工解除。"""

import os
import subprocess
import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from promise_pi.runtime.engine import Engine
from promise_pi.runtime.lock import TaskLock
from promise_pi.runtime.state import PauseReason
from promise_pi.store import (
    claim_task,
    commit_model_reply,
    commit_tool_result,
    connect,
    create_initial_snapshot,
    create_session,
    create_turn,
    get_task,
    get_tool_call,
    init_db,
    list_events,
    mark_tool_started,
    pause_task,
    resolve_unknown,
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


def _make_task(conn, task_id="t1"):
    with transaction(conn):
        create_session(conn, "s1")
        create_turn(conn, task_id, "s1", "fix tests", "/workspace")


def _claim(conn, task_id="t1", worker_id="w1", lease_seconds=30):
    with transaction(conn):
        return claim_task(conn, task_id, worker_id, lease_seconds)


def _expire(conn, task_id="t1"):
    with transaction(conn):
        conn.execute(
            "UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
            ("2000-01-01T00:00:00+00:00", task_id),
        )


def _engine(conn, tmp_path, model, tools_map=None, worker_id="w2", **kwargs):
    return Engine(
        conn,
        model,
        tools_map or {},
        db_path=tmp_path / "promise.db",
        worker_id=worker_id,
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


class RecordingTool:
    def __init__(self):
        self.calls = []

    def invoke(self, args):
        self.calls.append(dict(args))
        return "tool result"


def _tool_call(call_id, name="read", args=None):
    return {"name": name, "args": args or {"path": "a"}, "id": call_id}


def _event_types(conn, task_id="t1"):
    return [event["event_type"] for event in list_events(conn, task_id=task_id)]


def _dead_pid():
    process = subprocess.Popen([sys.executable, "-c", "pass"])
    process.wait(timeout=20)
    return process.pid


def test_model_reply_persisted_then_takeover_executes_tools(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="fix tests")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="fix tests"),
                AIMessage(content="", tool_calls=[_tool_call("c1")]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "read", "args": {"path": "a"}}
            ],
        )
    _expire(conn)

    tool = RecordingTool()
    result = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), {"read": tool}
    ).run_to_completion("t1")

    assert result.answer == "done"
    assert tool.calls == [{"path": "a"}]
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "success"
    assert "lease_taken_over" in _event_types(conn)


def test_tool_receipt_persisted_is_reused(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="fix tests")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="fix tests"),
                AIMessage(content="", tool_calls=[_tool_call("c1")]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "read", "args": {"path": "a"}}
            ],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", 1234, "w1", epoch, tool_name="read", args={"path": "a"}
        )
        commit_tool_result(
            conn, "t1", 0, "c1", "w1", epoch, status="success", receipt="cached"
        )
    _expire(conn)

    tool = RecordingTool()
    result = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), {"read": tool}
    ).run_to_completion("t1")

    assert result.answer == "done"
    assert tool.calls == []
    assert get_tool_call(conn, "t1", 0, "c1")["receipt_json"] == "cached"
    assert "lease_taken_over" in _event_types(conn)


@pytest.mark.parametrize("tool_name", ["write", "edit", "shell"])
def test_running_write_tool_pauses_unknown_without_retry(conn, tmp_path, tool_name):
    _make_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="fix tests")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="fix tests"),
                AIMessage(content="", tool_calls=[_tool_call("c1", tool_name)]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": tool_name, "args": {}}
            ],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", os.getpid(), "w1", epoch, tool_name=tool_name, args={}
        )
    _expire(conn)

    tool = RecordingTool()
    result = _engine(
        conn, tmp_path, FakeModel([]), {tool_name: tool}
    ).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == PauseReason.unknown_effect.value
    assert tool.calls == []
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "unknown"
    assert call["receipt_json"] is None
    assert get_task(conn, "t1")["pause_reason"] == "unknown_effect"


def test_running_lease_not_expired_returns_not_claimable(conn, tmp_path):
    _make_task(conn)
    _claim(conn)
    result = _engine(conn, tmp_path, FakeModel([])).run_to_completion("t1")

    assert result.kind == "not_claimable"
    task = get_task(conn, "t1")
    assert task["worker_id"] == "w1"
    assert task["lease_epoch"] == 1
    assert "lease_taken_over" not in _event_types(conn)


def test_lock_busy_writes_takeover_skipped(conn, tmp_path):
    _make_task(conn)
    _claim(conn)
    _expire(conn)
    lock_dir = tmp_path / "locks"
    lock = TaskLock(lock_dir, "t1")
    assert lock.acquire() is True
    try:
        result = _engine(
            conn, tmp_path, FakeModel([]), lock_dir=lock_dir
        ).run_to_completion("t1")
    finally:
        lock.release()

    assert result.kind == "lock_busy"
    events = list_events(conn, task_id="t1")
    skipped = [event for event in events if event["event_type"] == "takeover_skipped"]
    assert len(skipped) == 1
    assert '"lease_expired": true' in skipped[0]["data_json"]
    assert get_task(conn, "t1")["worker_id"] == "w1"
    assert get_task(conn, "t1")["lease_epoch"] == 1


def test_recover_on_startup_only_returns_candidates(conn, tmp_path):
    _make_task(conn)
    _claim(conn)
    _expire(conn)
    engine = _engine(conn, tmp_path, FakeModel([]))
    before = len(list_events(conn, task_id="t1"))

    assert engine.recover_on_startup() == ["t1"]
    task = get_task(conn, "t1")
    assert task["worker_id"] == "w1"
    assert task["lease_epoch"] == 1
    assert len(list_events(conn, task_id="t1")) == before

    lock_dir = tmp_path / "locks"
    lock = TaskLock(lock_dir, "t1")
    assert lock.acquire() is True
    try:
        assert engine.recover_on_startup() == []
    finally:
        lock.release()


def test_dead_pid_readonly_tool_is_retried(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    dead = _dead_pid()
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="fix tests")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="fix tests"),
                AIMessage(content="", tool_calls=[_tool_call("c1")]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "read", "args": {"path": "a"}}
            ],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", dead, "w1", epoch, tool_name="read", args={"path": "a"}
        )
    _expire(conn)

    tool = RecordingTool()
    result = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), {"read": tool}
    ).run_to_completion("t1")

    assert result.answer == "done"
    assert tool.calls == [{"path": "a"}]
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "success"


def test_dead_pid_write_tool_still_pauses_unknown(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    dead = _dead_pid()
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="fix tests")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="fix tests"),
                AIMessage(content="", tool_calls=[_tool_call("c1", "write")]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "write", "args": {}}
            ],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", dead, "w1", epoch, tool_name="write", args={}
        )
    _expire(conn)

    tool = RecordingTool()
    result = _engine(
        conn, tmp_path, FakeModel([]), {"write": tool}
    ).run_to_completion("t1")

    assert result.reason == "unknown_effect"
    assert tool.calls == []
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "unknown"


def test_unknown_effect_requires_resolve_before_resume(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="fix tests")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="fix tests"),
                AIMessage(content="", tool_calls=[_tool_call("c1", "write")]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "write", "args": {}}
            ],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", os.getpid(), "w1", epoch, tool_name="write", args={}
        )
        pause_task(conn, "t1", "w1", epoch, PauseReason.unknown_effect)

    assert _engine(conn, tmp_path, FakeModel([])).run_to_completion("t1").kind == "not_claimable"

    with transaction(conn):
        task = resolve_unknown(conn, "t1", "c1", "retry", batch=0)
    assert task["pause_reason"] == "interrupted"
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "pending"

    tool = RecordingTool()
    result = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), {"write": tool}
    ).run_to_completion("t1")

    assert result.answer == "done"
    assert tool.calls == [{}]
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "success"


def test_keyboard_interrupt_during_write_tool_becomes_unknown_on_resume(conn, tmp_path):
    _make_task(conn)

    class InterruptingTool:
        def __init__(self):
            self.calls = 0

        def invoke(self, args):
            self.calls += 1
            raise KeyboardInterrupt()

    tool = InterruptingTool()
    model = FakeModel([AIMessage(content="", tool_calls=[_tool_call("c1", "write")])])
    first = _engine(
        conn, tmp_path, model, {"write": tool}, worker_id="w1"
    ).run_to_completion("t1")

    assert first.kind == "paused"
    assert first.reason == "interrupted"
    assert first.interrupted is True
    assert get_task(conn, "t1")["pause_reason"] == "interrupted"
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "running"
    assert call["receipt_json"] is None
    assert tool.calls == 1

    second = _engine(
        conn, tmp_path, FakeModel([]), {"write": tool}, worker_id="w2"
    ).run_to_completion("t1")
    assert second.kind == "paused"
    assert second.reason == "unknown_effect"
    assert tool.calls == 1
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "unknown"
    assert call["receipt_json"] is None
