"""iteration 5: minimal deterministic stagnation detection."""

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from langchain_core.messages import AIMessage

import promise_pi.runtime.engine as engine_module
from promise_pi.runtime.engine import Engine
from promise_pi.runtime.stagnation import (
    ToolStep,
    call_signature,
    check_stagnation,
    error_signature,
)
from promise_pi.store import (
    connect,
    create_session,
    create_turn,
    get_task,
    get_tool_call,
    init_db,
    list_events,
    request_cancel,
    transaction,
)


@pytest.fixture(autouse=True)
def _clear_stagnation_env(monkeypatch):
    for name in (
        "PROMISE_STAGNATION_REPEAT",
        "PROMISE_MAX_MODEL_CALLS",
        "PROMISE_MAX_STEPS",
        "PROMISE_MAX_TOKENS",
        "PROMISE_MAX_COST_CENTS",
        "PROMISE_MAX_RUNTIME",
        "PROMISE_COST_INPUT_CENTS_PER_1K",
        "PROMISE_COST_OUTPUT_CENTS_PER_1K",
    ):
        monkeypatch.delenv(name, raising=False)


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
    def __init__(self, action=None, error=None):
        self.calls = []
        self.action = action
        self.error = error

    def invoke(self, args):
        self.calls.append(dict(args))
        if self.action is not None:
            self.action(args)
        if self.error is not None:
            raise self.error
        return "ok"


def _call(call_id, path="a"):
    return {"name": "read", "args": {"path": path}, "id": call_id}


def _events(conn):
    return list_events(conn, task_id="t1")


def _event_types(conn):
    return [event["event_type"] for event in _events(conn)]


def test_repeat_call_pauses_after_three_same_calls(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        AIMessage(content="", tool_calls=[_call("c1"), _call("c2"), _call("c3")])
    ])

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "stagnation"
    assert result.stagnation_kind == "repeat_call"
    assert len(tool.calls) == 3
    task = get_task(conn, "t1")
    assert task["pause_reason"] == "stagnation"
    detected = [
        event for event in _events(conn) if event["event_type"] == "stagnation_detected"
    ]
    assert len(detected) == 1
    data = json.loads(detected[0]["data_json"])
    assert data["kind"] == "repeat_call"
    assert data["count"] == 3
    assert data["signature"] == call_signature("read", {"path": "a"})


def test_repeat_error_has_priority(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool(error=ValueError("boom"))
    model = FakeModel([
        AIMessage(content="", tool_calls=[_call("c1"), _call("c2"), _call("c3")])
    ])

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "stagnation"
    assert result.stagnation_kind == "repeat_error"
    assert get_task(conn, "t1")["pause_reason"] == "stagnation"


def test_different_read_paths_are_not_stagnation(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        AIMessage(
            content="",
            tool_calls=[_call("c1", "a"), _call("c2", "b"), _call("c3", "c")],
        ),
        AIMessage(content="done"),
    ])

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "paused"
    assert result.reason == "approval_required"
    assert result.answer == "done"
    assert len(tool.calls) == 3


def test_stagnation_stops_rest_of_batch_and_resume_continues(conn, tmp_path):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        AIMessage(
            content="",
            tool_calls=[
                _call("c1", "a"),
                _call("c2", "a"),
                _call("c3", "a"),
                _call("c4", "b"),
            ],
        )
    ])

    first = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert first.kind == "paused"
    assert first.reason == "stagnation"
    assert len(tool.calls) == 3
    assert get_tool_call(conn, "t1", 0, "c4") is None

    second = _engine(
        conn, tmp_path, FakeModel([AIMessage(content="done")]), {"read": tool}
    ).run_to_completion("t1")

    assert second.kind == "paused"
    assert second.reason == "approval_required"
    assert second.answer == "done"
    assert second.stagnation_kind is None
    assert len(tool.calls) == 4
    assert tool.calls[-1] == {"path": "b"}


def test_stagnation_repeat_is_configurable(conn, tmp_path, monkeypatch):
    _make_task(conn)
    monkeypatch.setenv("PROMISE_STAGNATION_REPEAT", "2")
    tool = RecordingTool()
    model = FakeModel([AIMessage(content="", tool_calls=[_call("c1"), _call("c2")])])

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.reason == "stagnation"
    assert result.stagnation_kind == "repeat_call"
    assert len(tool.calls) == 2


def test_cancellation_wins_over_stagnation(conn, tmp_path):
    _make_task(conn)
    db_path = tmp_path / "promise.db"
    count = [0]

    def cancel_on_third(_args):
        count[0] += 1
        if count[0] == 3:
            other = connect(db_path)
            try:
                with transaction(other):
                    request_cancel(other, "t1")
            finally:
                other.close()

    tool = RecordingTool(action=cancel_on_third)
    model = FakeModel([
        AIMessage(content="", tool_calls=[_call("c1"), _call("c2"), _call("c3")])
    ])

    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "cancelled"
    assert get_task(conn, "t1")["status"] == "cancelled"
    event_types = _event_types(conn)
    assert "turn_cancelled" in event_types
    assert "stagnation_detected" not in event_types


def test_stagnation_pause_and_receipt_roll_back_together(conn, tmp_path, monkeypatch):
    _make_task(conn)
    tool = RecordingTool()
    model = FakeModel([
        AIMessage(content="", tool_calls=[_call("c1"), _call("c2"), _call("c3")])
    ])

    def boom(*args, **kwargs):
        raise sqlite3.OperationalError("locked")

    monkeypatch.setattr(engine_module, "pause_task", boom)
    result = _engine(conn, tmp_path, model, {"read": tool}).run_to_completion("t1")

    assert result.kind == "failed"
    assert result.reason == "db_error"
    third = get_tool_call(conn, "t1", 0, "c3")
    assert third["status"] == "running"
    assert third["receipt_json"] is None
    finished = [event for event in _events(conn) if event["event_type"] == "tool_finished"]
    assert len(finished) == 2


def test_signatures_are_stable_and_error_reflects_exit_code():
    reordered = call_signature("read", {"z": 1, "path": "a"})
    normal = call_signature("read", {"path": "a", "z": 1})
    assert normal == reordered
    assert len(error_signature("shell", "Exit code: 1\nboom")) == 64
    assert error_signature("shell", "Exit code: 1\nboom", 1) != error_signature(
        "shell", "Exit code: 1\nboom"
    )
    hit = check_stagnation(
        [
            ToolStep("read", {"path": "a"}, "success", "ok"),
            ToolStep("read", {"path": "a"}, "success", "ok"),
        ],
        repeat=2,
    )
    assert hit is not None and hit.kind == "repeat_call" and hit.count == 2


def test_signatures_are_stable_across_python_hash_seeds():
    code = (
        "from promise_pi.runtime.stagnation import call_signature, error_signature\n"
        "print(call_signature('read', {'path': 'a', 'n': 1}))\n"
        "print(error_signature('shell', 'Exit code: 1\\nboom'))\n"
    )
    root = Path(__file__).resolve().parents[1]
    seeds = []
    for seed in ("1", "2"):
        env = dict(os.environ)
        env["PYTHONHASHSEED"] = seed
        completed = subprocess.run(
            [sys.executable, "-c", code],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        )
        seeds.append(completed.stdout)
    assert seeds[0] == seeds[1]
    assert len(seeds[0].splitlines()) == 2
