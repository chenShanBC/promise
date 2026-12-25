"""独立心跳线程：续租、接管与失败闭合。"""

import sqlite3
import time

import pytest
from langchain_core.messages import AIMessage

from promise_pi.runtime.engine import Engine
from promise_pi.runtime.lease import LeaseKeeper
from promise_pi.store import (
    claim_task,
    connect,
    create_session,
    create_turn,
    get_task,
    init_db,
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


def _claim(conn, worker_id="w1", lease_seconds=30):
    with transaction(conn):
        return claim_task(conn, "t1", worker_id, lease_seconds)


def test_heartbeat_renews_lease(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    before = get_task(conn, "t1")
    keeper = LeaseKeeper(
        "t1", "w1", epoch, 30, tmp_path / "promise.db", interval=0.05
    )
    keeper.start()
    try:
        time.sleep(0.25)
    finally:
        keeper.stop()

    after = get_task(conn, "t1")
    assert keeper.lost is False
    assert after["heartbeat_at"] > before["heartbeat_at"]
    assert after["lease_expires_at"] > before["lease_expires_at"]
    assert after["worker_id"] == "w1"
    assert after["lease_epoch"] == epoch


def test_heartbeats_continue_during_slow_tool(conn, tmp_path):
    _make_task(conn)
    db_path = tmp_path / "promise.db"

    class SlowTool:
        def __init__(self):
            self.claim_result = "not-called"

        def invoke(self, args):
            time.sleep(1.2)
            other = connect(db_path)
            try:
                with transaction(other):
                    self.claim_result = claim_task(other, "t1", "w9", 30)
            finally:
                other.close()
            return "slow done"

    class FakeModel:
        def __init__(self):
            self.replies = [
                AIMessage(
                    content="",
                    tool_calls=[{"name": "slow", "args": {}, "id": "c1"}],
                ),
                AIMessage(content="done"),
            ]

        def invoke(self, messages):
            return self.replies.pop(0)

    tool = SlowTool()
    engine = Engine(
        conn,
        FakeModel(),
        {"slow": tool},
        db_path=db_path,
        worker_id="w1",
        lease_seconds=1,
    )
    result = engine.run_to_completion("t1")

    assert tool.claim_result is None
    assert result.answer == "done"
    task = get_task(conn, "t1")
    assert task["worker_id"] == "w1"
    assert task["lease_epoch"] == 1


def test_old_epoch_marks_keeper_lost(conn, tmp_path):
    _make_task(conn)
    epoch = _claim(conn)
    keeper = LeaseKeeper(
        "t1", "w1", epoch, 30, tmp_path / "promise.db", interval=0.02
    )
    keeper.start()
    try:
        with transaction(conn):
            conn.execute(
                "UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
                ("2000-01-01T00:00:00+00:00", "t1"),
            )
        with transaction(conn):
            assert claim_task(conn, "t1", "w2", 30) == 2
        deadline = time.monotonic() + 2
        while not keeper.lost and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        keeper.stop()

    assert keeper.lost is True


def test_heartbeat_database_error_marks_lost(conn, tmp_path, monkeypatch):
    _make_task(conn)
    epoch = _claim(conn)

    def broken(*args, **kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr("promise_pi.runtime.lease.heartbeat", broken)
    keeper = LeaseKeeper(
        "t1", "w1", epoch, 30, tmp_path / "promise.db", interval=0.02
    )
    keeper.start()
    try:
        deadline = time.monotonic() + 2
        while not keeper.lost and time.monotonic() < deadline:
            time.sleep(0.02)
    finally:
        keeper.stop()

    assert keeper.lost is True
    assert "OperationalError" in keeper.last_error
