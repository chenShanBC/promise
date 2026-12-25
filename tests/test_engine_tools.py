"""Tick 状态机：工具批次、回执复用与 LeaseLost 停止点。"""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

import promise_pi.runtime.engine as engine_module
from promise_pi.runtime.engine import Engine
from promise_pi.store import (
    LeaseLost,
    claim_task,
    commit_model_reply,
    commit_tool_result,
    connect,
    create_initial_snapshot,
    create_session,
    create_turn,
    get_latest_snapshot,
    get_snapshot_messages,
    get_task,
    get_tool_call,
    init_db,
    list_events,
    list_tool_calls,
    mark_tool_started,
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


class RecordingTool:
    def __init__(self):
        self.calls = []

    def invoke(self, args):
        self.calls.append(dict(args))
        return f"read {args.get('path')}"


def _tool_call(call_id, path):
    return {"name": "read", "args": {"path": path}, "id": call_id}


def test_two_tool_calls_finish_step_and_final_answer(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        AIMessage(content="", tool_calls=[_tool_call("c1", "a")]),
        AIMessage(content="done"),
    ])
    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.answer == "done"
    assert tool.calls == [{"path": "a"}]
    task = get_task(conn, "t1")
    assert task["step_count"] == 1
    assert task["phase"] == "await_verify"
    snapshot = get_latest_snapshot(conn, "t1")
    messages = get_snapshot_messages(conn, "t1")
    assert any(isinstance(message, ToolMessage) for message in messages)
    assert messages[-1].content == "done"
    events = [event["event_type"] for event in list_events(conn, task_id="t1")]
    assert "tool_started" in events
    assert "tool_finished" in events
    assert "model_replied" in events


def test_tool_exception_becomes_error_receipt(conn, tmp_path):
    _make_task(conn)

    class BrokenTool:
        def invoke(self, args):
            raise ValueError("bad tool")

    model = FakeModel([
        AIMessage(content="", tool_calls=[_tool_call("c1", "a")]),
        AIMessage(content="recovered"),
    ])
    result = _engine(conn, tmp_path, model, {"read": BrokenTool()}).run_to_completion("t1")

    assert result.answer == "recovered"
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "error"
    assert "ValueError: bad tool" in call["receipt_json"]
    second_input = model.calls[1]
    assert isinstance(second_input[-1], ToolMessage)
    assert second_input[-1].status == "error"
    assert "ValueError: bad tool" in second_input[-1].content


def test_finished_tool_message_is_reused_across_workers(conn, tmp_path, monkeypatch):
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
            messages=[HumanMessage(content="fix tests")],
        )

    tool = RecordingTool()
    model = FakeModel([
        AIMessage(content="", tool_calls=[_tool_call("c1", "a"), _tool_call("c2", "b")])
    ])
    engine = Engine(
        conn,
        model,
        {"read": tool},
        db_path=tmp_path / "promise.db",
        worker_id="w1",
        lease_seconds=30,
    )

    class FakeLease:
        lost = False

    lease = FakeLease()
    engine._lease = lease
    real_commit = engine_module.commit_tool_result

    def commit_and_lose(*args, **kwargs):
        result = real_commit(*args, **kwargs)
        if args[3] == "c1":
            lease.lost = True
        return result

    monkeypatch.setattr(engine_module, "commit_tool_result", commit_and_lose)
    engine.tick("t1", epoch)
    engine.tick("t1", epoch)

    assert lease.lost is True
    assert tool.calls == [{"path": "a"}]
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "success"
    assert get_tool_call(conn, "t1", 0, "c2") is None
    assert get_task(conn, "t1")["phase"] == "await_tools"

    with transaction(conn):
        conn.execute(
            "UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
            ("2000-01-01T00:00:00+00:00", "t1"),
        )
    model2 = FakeModel([AIMessage(content="done")])
    result = Engine(
        conn,
        model2,
        {"read": tool},
        db_path=tmp_path / "promise.db",
        worker_id="w2",
        lease_seconds=30,
    ).run_to_completion("t1")

    assert result.answer == "done"
    assert tool.calls == [{"path": "a"}, {"path": "b"}]
    assert get_tool_call(conn, "t1", 0, "c2")["status"] == "success"


def test_lease_lost_during_tool_commit_stops_next_tool(conn, tmp_path, monkeypatch):
    _make_task(conn)
    with transaction(conn):
        epoch = claim_task(conn, "t1", "w1", 30)
    with transaction(conn):
        create_initial_snapshot(
            conn,
            "t1",
            "w1",
            epoch,
            history=[],
            messages=[HumanMessage(content="fix tests")],
        )

    tool = RecordingTool()
    model = FakeModel([
        AIMessage(content="", tool_calls=[_tool_call("c1", "a"), _tool_call("c2", "b")])
    ])
    engine = Engine(
        conn,
        model,
        {"read": tool},
        db_path=tmp_path / "promise.db",
        worker_id="w1",
        lease_seconds=30,
    )
    engine.tick("t1", epoch)

    def stolen(*args, **kwargs):
        raise LeaseLost("stolen")

    monkeypatch.setattr(engine_module, "commit_tool_result", stolen)
    with pytest.raises(LeaseLost):
        engine.tick("t1", epoch)

    assert tool.calls == [{"path": "a"}]
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "running"
    assert get_tool_call(conn, "t1", 0, "c2") is None


def test_get_messages_rebuilds_tool_messages_from_receipts(conn, tmp_path):
    _make_task(conn)
    with transaction(conn):
        epoch = claim_task(conn, "t1", "w1", 30)
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="task")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase="await_tools",
            history=[],
            messages=[
                HumanMessage(content="task"),
                AIMessage(content="", tool_calls=[_tool_call("c1", "a")]),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "read", "args": {"path": "a"}}
            ],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", 1234, "w1", epoch, tool_name="read", args={"path": "a"}
        )
        commit_tool_result(
            conn, "t1", 0, "c1", "w1", epoch, status="success", receipt="ok"
        )

    messages = _engine(conn, tmp_path, FakeModel([])).get_messages("t1")
    assert [type(message) for message in messages] == [HumanMessage, AIMessage, ToolMessage]
    assert messages[-1].content == "ok"
    assert messages[-1].tool_call_id == "c1"
