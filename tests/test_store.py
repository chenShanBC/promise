"""Offline tests for iteration 3 SQLite persistence and lease fencing."""

import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from promise_pi.runtime import EventType, PauseReason, TaskPhase, TaskStatus, make_event
from promise_pi.store import (
    LeaseLost,
    append_event,
    cancel_paused_task,
    cancel_task,
    claim_task,
    commit_model_reply,
    commit_tool_result,
    commit_verification,
    connect,
    create_initial_snapshot,
    create_session,
    create_turn,
    fail_task,
    finish_step,
    get_latest_snapshot,
    get_session,
    get_snapshot_messages,
    get_task,
    get_tool_call,
    heartbeat,
    init_db,
    list_events,
    list_expired_leases,
    list_tasks,
    mark_tool_started,
    pause_task,
    request_cancel,
    reserve_model_call,
    resolve_unknown,
    resume_task,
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


def _new_task(conn, task_id="t1", session_id="s1"):
    with transaction(conn):
        if get_session(conn, session_id) is None:
            create_session(conn, session_id)
        create_turn(conn, task_id, session_id, "fix tests", "/workspace")


def _claim(conn, task_id="t1", worker_id="w1", lease_seconds=30):
    with transaction(conn):
        return claim_task(conn, task_id, worker_id, lease_seconds)


def _expire(conn, task_id="t1"):
    with transaction(conn):
        conn.execute(
            "UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
            ("2000-01-01T00:00:00+00:00", task_id),
        )


def _pause_with_unknown_effect(conn, task_id="t1", call_id="c1"):
    if get_task(conn, task_id) is None:
        _new_task(conn, task_id)
    epoch = _claim(conn, task_id)
    with transaction(conn):
        mark_tool_started(
            conn, task_id, 0, call_id, 1234, "w1", epoch,
            tool_name="write", args={"path": "a.txt"},
        )
        pause_task(conn, task_id, "w1", epoch, PauseReason.unknown_effect)
    return epoch


def test_connect_pragmas(conn):
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    assert conn.execute("PRAGMA synchronous").fetchone()[0] == 1


def test_schema_tables_and_version(conn):
    tables = {
        row["name"]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {
        "schema_version", "sessions", "tasks", "events", "task_snapshots", "tool_calls",
    } <= tables
    assert conn.execute("SELECT version FROM schema_version").fetchone()["version"] == 1


def test_init_db_is_idempotent(tmp_path):
    path = tmp_path / "idempotent.db"
    init_db(path)
    init_db(path)
    connection = connect(path)
    try:
        assert connection.execute("SELECT COUNT(*) FROM schema_version").fetchone()[0] == 1
    finally:
        connection.close()


def test_foreign_key_is_enforced(conn):
    with pytest.raises(sqlite3.IntegrityError):
        with transaction(conn):
            create_turn(conn, "t-bad", "no-session", "p", "/workspace")


def test_create_session_and_turn_defaults(conn):
    _new_task(conn)
    task = get_task(conn, "t1")
    assert task["status"] == TaskStatus.pending.value
    assert task["phase"] == TaskPhase.await_model.value
    assert task["session_id"] == "s1"
    assert get_session(conn, "s1")["status"] == "active"
    assert [task["task_id"] for task in list_tasks(conn, session_id="s1")] == ["t1"]
    assert [task["task_id"] for task in list_tasks(conn, status=TaskStatus.pending)] == ["t1"]


def test_transaction_rolls_back(conn):
    with pytest.raises(RuntimeError):
        with transaction(conn):
            create_session(conn, "s-rollback")
            raise RuntimeError("boom")
    assert get_session(conn, "s-rollback") is None


def test_append_event_assigns_seq_and_preserves_data(conn):
    _new_task(conn)
    first = make_event(EventType.turn_created, task_id="t1", note="a")
    second = make_event(EventType.turn_started, task_id="t1", note="b")
    with transaction(conn):
        append_event(conn, first, task_id="t1")
        append_event(conn, second, task_id="t1")

    events = list_events(conn, task_id="t1")
    assert [event["seq"] for event in events] == [1, 2]
    assert [event["event_type"] for event in events] == ["turn_created", "turn_started"]
    assert json.loads(events[0]["data_json"]) == {"task_id": "t1", "note": "a"}
    assert events[0]["created_at"] == first["ts"]
    assert events[0]["session_id"] == "s1"

    with transaction(conn):
        append_event(
            conn, make_event(EventType.session_created, session_id="s1"), session_id="s1"
        )
    session_created = [
        event for event in list_events(conn, session_id="s1")
        if event["event_type"] == "session_created"
    ]
    assert len(session_created) == 1
    assert session_created[0]["seq"] is None


def test_append_event_rejects_unknown_type(conn):
    with pytest.raises(ValueError):
        with transaction(conn):
            append_event(conn, {"type": "not_an_event", "ts": "2026-01-01T00:00:00+00:00", "data": {}})


def test_claim_task_and_heartbeat(conn):
    _new_task(conn)
    assert _claim(conn) == 1
    assert _claim(conn, worker_id="w2") is None
    with transaction(conn):
        assert heartbeat(conn, "t1", "w1", 1, 30) is True
        assert heartbeat(conn, "t1", "w2", 1, 30) is False
        assert heartbeat(conn, "t1", "w1", 2, 30) is False


def test_expired_lease_can_be_taken_over(conn):
    _new_task(conn)
    assert _claim(conn) == 1
    _expire(conn)
    assert [task["task_id"] for task in list_expired_leases(conn)] == ["t1"]
    assert _claim(conn, worker_id="w2") == 2
    task = get_task(conn, "t1")
    assert task["status"] == "running"
    assert task["worker_id"] == "w2"
    assert task["lease_epoch"] == 2


def test_stale_epoch_writes_are_rejected(conn):
    _new_task(conn)
    epoch1 = _claim(conn)
    with transaction(conn):
        mark_tool_started(
            conn, "t1", 0, "c1", 1234, "w1", epoch1,
            tool_name="write", args={"path": "a.txt"},
        )
    _expire(conn)
    assert _claim(conn, worker_id="w2") == 2

    with pytest.raises(LeaseLost):
        with transaction(conn):
            commit_tool_result(
                conn, "t1", 0, "c1", "w1", epoch1, status="success", receipt={"ok": True}
            )
    with pytest.raises(LeaseLost):
        with transaction(conn):
            pause_task(conn, "t1", "w1", epoch1, PauseReason.budget)

    task = get_task(conn, "t1")
    call = get_tool_call(conn, "t1", 0, "c1")
    assert task["worker_id"] == "w2"
    assert task["status"] == "running"
    assert call["status"] == "running"
    assert call["receipt_json"] is None


def test_reserve_model_call(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        assert reserve_model_call(conn, "t1", "w1", epoch) == 1
        assert reserve_model_call(conn, "t1", "w1", epoch) == 2
    with pytest.raises(LeaseLost):
        with transaction(conn):
            reserve_model_call(conn, "t1", "w2", epoch)


def test_commit_model_reply_writes_snapshot_event_and_task(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        snapshot = commit_model_reply(
            conn, "t1", "w1", epoch,
            phase=TaskPhase.await_tools,
            history=[HumanMessage(content="hi")],
            messages=[HumanMessage(content="hi"), AIMessage(content="hello")],
            pending_calls=[{"call_id": "c1", "tool_name": "list_dir", "args": {"path": "."}}],
            event=make_event(EventType.model_replied, task_id="t1"),
            tokens_in=10, tokens_out=5,
        )
    assert snapshot["version"] == 1
    assert snapshot["phase"] == "await_tools"
    assert json.loads(snapshot["pending_calls_json"])[0]["call_id"] == "c1"

    decoded = get_snapshot_messages(conn, "t1")
    assert [message.content for message in decoded] == ["hi", "hello"]
    history = get_snapshot_messages(conn, "t1", history=True)
    assert [message.content for message in history] == ["hi"]

    task = get_task(conn, "t1")
    assert task["phase"] == "await_tools"
    assert task["tokens_in"] == 10
    assert task["tokens_out"] == 5
    events = [
        event for event in list_events(conn, task_id="t1")
        if event["event_type"] == "model_replied"
    ]
    assert len(events) == 1
    assert events[0]["seq"] == 1
    assert events[0]["session_id"] == "s1"


def test_commit_model_reply_rolls_back_atomically(conn):
    _new_task(conn)
    epoch = _claim(conn)
    before_events = len(list_events(conn, task_id="t1"))
    with pytest.raises(RuntimeError):
        with transaction(conn):
            commit_model_reply(
                conn, "t1", "w1", epoch,
                phase=TaskPhase.await_tools, history=[], messages=[],
                event=make_event(EventType.model_replied, task_id="t1"),
            )
            raise RuntimeError("boom")
    assert get_latest_snapshot(conn, "t1") is None
    assert len(list_events(conn, task_id="t1")) == before_events
    assert get_task(conn, "t1")["phase"] == "await_model"


def test_commit_tool_result_updates_receipt_cursor_and_event(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        mark_tool_started(
            conn, "t1", 0, "c1", 4321, "w1", epoch,
            tool_name="read", args={"path": "a.txt"},
        )
        commit_model_reply(
            conn, "t1", "w1", epoch,
            phase=TaskPhase.await_tools, history=[], messages=[],
            pending_calls=[{"call_id": "c1"}],
        )
    with transaction(conn):
        call = commit_tool_result(
            conn, "t1", 0, "c1", "w1", epoch,
            status="success", receipt={"content": "ok"},
            cursor={"batch": 0, "call_id": "c1"},
            event=make_event(EventType.tool_finished, task_id="t1"),
        )
    assert call["status"] == "success"
    assert json.loads(call["receipt_json"]) == {"content": "ok"}
    assert json.loads(get_latest_snapshot(conn, "t1")["cursor"]) == {
        "batch": 0, "call_id": "c1",
    }
    events = [
        event for event in list_events(conn, task_id="t1")
        if event["event_type"] == "tool_finished"
    ]
    assert len(events) == 1


def test_commit_tool_result_rolls_back_receipt_and_event(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        mark_tool_started(
            conn, "t1", 0, "c1", 4321, "w1", epoch,
            tool_name="read", args={"path": "a.txt"},
        )
    before_events = len(list_events(conn, task_id="t1"))
    with pytest.raises(RuntimeError):
        with transaction(conn):
            commit_tool_result(
                conn, "t1", 0, "c1", "w1", epoch,
                status="success", receipt={"content": "ok"},
                event=make_event(EventType.tool_finished, task_id="t1"),
            )
            raise RuntimeError("boom")
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "running"
    assert call["receipt_json"] is None
    assert len(list_events(conn, task_id="t1")) == before_events


def test_pause_and_resume_task(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        task = pause_task(
            conn, "t1", "w1", epoch, PauseReason.budget,
            event=make_event(EventType.turn_paused, task_id="t1"),
        )
    assert task["status"] == "paused"
    assert task["pause_reason"] == "budget"

    with pytest.raises(LeaseLost):
        with transaction(conn):
            pause_task(conn, "t1", "w1", epoch, PauseReason.budget)

    with transaction(conn):
        task = resume_task(
            conn, "t1", "w1", epoch,
            event=make_event(EventType.turn_resumed, task_id="t1"),
        )
    assert task["status"] == "running"
    assert task["pause_reason"] is None


def test_request_cancel_without_lease(conn):
    _new_task(conn)
    with transaction(conn):
        assert request_cancel(conn, "t1") is True
    assert get_task(conn, "t1")["cancel_requested"] == 1


def test_cancel_task_fences_status_and_records_event(conn):
    _new_task(conn)
    epoch = _claim(conn)
    event = make_event("turn_cancelled", task_id="t1", reason="cancelled")
    with transaction(conn):
        task = cancel_task(conn, "t1", "w1", epoch, event=event)
    assert task["status"] == TaskStatus.cancelled.value
    assert task["pause_reason"] is None
    assert task["cancel_requested"] == 1
    assert [item["event_type"] for item in list_events(conn, task_id="t1")] == [
        "turn_cancelled"
    ]

    with pytest.raises(LeaseLost):
        with transaction(conn):
            cancel_task(conn, "t1", "w1", epoch)


def test_cancel_paused_task_is_user_action(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        pause_task(conn, "t1", "w1", epoch, PauseReason.budget)
        task = cancel_paused_task(conn, "t1")
    assert task["status"] == TaskStatus.cancelled.value
    assert task["pause_reason"] is None
    assert task["cancel_requested"] == 1

    with pytest.raises(ValueError):
        with transaction(conn):
            cancel_paused_task(conn, "t1")


def test_commit_model_reply_writes_absolute_usage(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase=TaskPhase.await_model,
            history=[],
            messages=[],
            tokens_in=10,
            tokens_out=5,
            cost_cents=3,
        )
    with transaction(conn):
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase=TaskPhase.await_model,
            history=[],
            messages=[],
            tokens_in=3,
            tokens_out=2,
            cost_cents=1,
        )
    task = get_task(conn, "t1")
    assert (task["tokens_in"], task["tokens_out"], task["cost_cents"]) == (3, 2, 1)


def test_resolve_unknown_retry_then_resume(conn):
    _pause_with_unknown_effect(conn)
    assert _claim(conn, worker_id="w2") is None
    with transaction(conn):
        task = resolve_unknown(conn, "t1", "c1", "retry", batch=0)
    assert task["status"] == "paused"
    assert task["pause_reason"] == "interrupted"
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == "pending"
    assert call["receipt_json"] is None
    assert call["exec_pid"] is None
    assert _claim(conn, worker_id="w2") == 2


@pytest.mark.parametrize("decision", ["success", "error"])
def test_resolve_unknown_writes_manual_receipt(conn, decision):
    _pause_with_unknown_effect(conn)
    with transaction(conn):
        task = resolve_unknown(conn, "t1", "c1", decision, batch=0)
    assert task["status"] == "paused"
    assert task["pause_reason"] == "interrupted"
    call = get_tool_call(conn, "t1", 0, "c1")
    assert call["status"] == decision
    assert json.loads(call["receipt_json"])["resolved_by"] == "manual"


def test_resolve_unknown_requires_unknown_effect(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        pause_task(conn, "t1", "w1", epoch, PauseReason.budget)
    with pytest.raises(ValueError):
        with transaction(conn):
            resolve_unknown(conn, "t1", "c1", "retry", batch=0)


def test_list_expired_leases_with_explicit_time(conn):
    _new_task(conn)
    _claim(conn, lease_seconds=30)
    future = datetime.now(timezone.utc) + timedelta(seconds=60)
    assert [task["task_id"] for task in list_expired_leases(conn, future)] == ["t1"]


@pytest.mark.parametrize(
    ("passed", "event_type"), [(True, "verify_passed"), (False, "verify_failed")]
)
def test_commit_verification_records_event(conn, passed, event_type):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        task = commit_verification(conn, "t1", "w1", epoch, passed=passed, output="ok")
    assert task["result"] == "ok"
    events = [
        event for event in list_events(conn, task_id="t1")
        if event["event_type"] == event_type
    ]
    assert len(events) == 1


def test_fenced_writes_reject_paused_task(conn):
    epoch = _pause_with_unknown_effect(conn)
    with pytest.raises(LeaseLost):
        with transaction(conn):
            reserve_model_call(conn, "t1", "w1", epoch)
    with pytest.raises(LeaseLost):
        with transaction(conn):
            commit_model_reply(
                conn, "t1", "w1", epoch,
                phase=TaskPhase.await_model, history=[], messages=[],
            )
    with pytest.raises(LeaseLost):
        with transaction(conn):
            commit_tool_result(
                conn, "t1", 0, "c1", "w1", epoch,
                status="success", receipt={"ok": True},
            )
    assert get_task(conn, "t1")["status"] == "paused"
    assert get_tool_call(conn, "t1", 0, "c1")["status"] == "running"


def test_resume_task_requires_paused_status(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with pytest.raises(LeaseLost):
        with transaction(conn):
            resume_task(conn, "t1", "w1", epoch)
    assert get_task(conn, "t1")["status"] == "running"


def test_claim_task_is_atomic_across_connections(tmp_path):
    path = tmp_path / "concurrent.db"
    init_db(path)
    setup = connect(path)
    try:
        with transaction(setup):
            create_session(setup, "s1")
            for index in range(10):
                create_turn(setup, f"t{index}", "s1", "p", "/workspace")
    finally:
        setup.close()

    for index in range(10):
        barrier = threading.Barrier(2)
        results = []
        errors = []

        def worker(name, round_index, barrier, results, errors):
            connection = connect(path)
            try:
                barrier.wait()
                with transaction(connection):
                    results.append(claim_task(connection, f"t{round_index}", name, 30))
            except Exception as exc:
                errors.append(exc)
            finally:
                connection.close()

        threads = [
            threading.Thread(
                target=worker, args=(f"w{number}", index, barrier, results, errors)
            )
            for number in (1, 2)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        assert not errors
        assert all(not thread.is_alive() for thread in threads)
        assert [value for value in results if value is not None] == [1]


def test_create_initial_snapshot_is_idempotent(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        snapshot = create_initial_snapshot(
            conn,
            "t1",
            "w1",
            epoch,
            history=[HumanMessage(content="system")],
            messages=[HumanMessage(content="fix tests")],
        )
    assert snapshot["version"] == 1
    assert snapshot["phase"] == TaskPhase.await_model.value
    assert snapshot["pending_calls_json"] == "[]"
    assert snapshot["cursor"] is None
    assert snapshot["candidate_answer"] is None
    assert [message.content for message in get_snapshot_messages(conn, "t1")] == [
        "fix tests"
    ]

    with transaction(conn):
        again = create_initial_snapshot(
            conn,
            "t1",
            "w1",
            epoch,
            history=[],
            messages=[HumanMessage(content="different")],
        )
    assert again["version"] == 1
    assert [message.content for message in get_snapshot_messages(conn, "t1")] == [
        "fix tests"
    ]


def test_finish_step_updates_task_and_snapshot(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        create_initial_snapshot(
            conn, "t1", "w1", epoch, history=[], messages=[HumanMessage(content="task")]
        )
        commit_model_reply(
            conn,
            "t1",
            "w1",
            epoch,
            phase=TaskPhase.await_tools,
            history=[],
            messages=[
                HumanMessage(content="task"),
                AIMessage(content="", tool_calls=[{"name": "read", "args": {}, "id": "c1"}]),
            ],
            pending_calls=[{"batch": 0, "call_id": "c1", "tool_name": "read", "args": {}}],
        )
        mark_tool_started(
            conn, "t1", 0, "c1", 1234, "w1", epoch, tool_name="read", args={}
        )
        commit_tool_result(
            conn, "t1", 0, "c1", "w1", epoch, status="success", receipt="ok",
            cursor={"batch": 0, "call_id": "c1"},
        )
        task = finish_step(
            conn,
            "t1",
            "w1",
            epoch,
            messages=[
                HumanMessage(content="task"),
                AIMessage(content="", tool_calls=[{"name": "read", "args": {}, "id": "c1"}]),
                ToolMessage(content="ok", name="read", tool_call_id="c1", status="success"),
            ],
        )
    assert task["step_count"] == 1
    assert task["phase"] == TaskPhase.await_model.value
    snapshot = get_latest_snapshot(conn, "t1")
    assert snapshot["phase"] == TaskPhase.await_model.value
    assert snapshot["pending_calls_json"] == "[]"
    assert snapshot["cursor"] is None
    assert [message.content for message in get_snapshot_messages(conn, "t1")] == [
        "task",
        "",
        "ok",
    ]


def test_fail_task_records_error(conn):
    _new_task(conn)
    epoch = _claim(conn)
    with transaction(conn):
        task = fail_task(conn, "t1", "w1", epoch, error="invalid")
    assert task["status"] == TaskStatus.failed.value
    assert task["pause_reason"] is None
    assert task["result"] == "invalid"
    with pytest.raises(LeaseLost):
        with transaction(conn):
            fail_task(conn, "t1", "w1", epoch, error="again")
