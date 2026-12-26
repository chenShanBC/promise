"""CLI 的 --resume / --resolve / --list 行为。"""

from datetime import datetime, timedelta, timezone
import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from promise_pi import cli
from promise_pi.runtime.engine import default_db_path
from promise_pi.runtime.events import EventType, make_event
from promise_pi.runtime.lock import TaskLock
from promise_pi.runtime.state import PauseReason
from promise_pi.store import (
    append_event,
    claim_task,
    commit_model_reply,
    connect,
    create_initial_snapshot,
    create_session,
    create_turn,
    get_task,
    get_tool_call,
    init_db,
    mark_tool_started,
    pause_task,
    transaction,
)


@pytest.fixture(autouse=True)
def _isolate_cli(monkeypatch):
    monkeypatch.setattr(cli, "load_dotenv", lambda *args, **kwargs: None)
    for key in ("LLM_API_KEY", "LLM_MODEL", "LLM_BASE_URL"):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def conn(tmp_path):
    init_db(default_db_path())
    connection = connect(default_db_path())
    try:
        yield connection
    finally:
        connection.close()


def _eof(_prompt):
    raise EOFError


def _new_task(conn, task_id, workspace):
    with transaction(conn):
        create_session(conn, f"session-{task_id}")
        create_turn(conn, task_id, f"session-{task_id}", "do it", str(workspace))


def _snapshot_task(conn, tmp_path, task_id, pause_reason=None):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    _new_task(conn, task_id, workspace)
    with transaction(conn):
        epoch = claim_task(conn, task_id, "w1", 30)
    with transaction(conn):
        create_initial_snapshot(
            conn,
            task_id,
            "w1",
            epoch,
            history=[SystemMessage(content="system")],
            messages=[HumanMessage(content="do it")],
        )
    if pause_reason:
        with transaction(conn):
            pause_task(conn, task_id, "w1", epoch, pause_reason)
    return workspace


def _unknown_effect_task(conn, tmp_path, task_id):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    _new_task(conn, task_id, workspace)
    with transaction(conn):
        epoch = claim_task(conn, task_id, "w1", 30)
    with transaction(conn):
        create_initial_snapshot(
            conn,
            task_id,
            "w1",
            epoch,
            history=[SystemMessage(content="system")],
            messages=[HumanMessage(content="do it")],
        )
        commit_model_reply(
            conn,
            task_id,
            "w1",
            epoch,
            phase="await_tools",
            history=[SystemMessage(content="system")],
            messages=[
                HumanMessage(content="do it"),
                AIMessage(
                    content="",
                    tool_calls=[{"name": "write", "args": {}, "id": "c1"}],
                ),
            ],
            pending_calls=[
                {"batch": 0, "call_id": "c1", "tool_name": "write", "args": {}}
            ],
        )
        mark_tool_started(
            conn, task_id, 0, "c1", 1234, "w1", epoch, tool_name="write", args={}
        )
        pause_task(conn, task_id, "w1", epoch, PauseReason.unknown_effect)
    return workspace


def _install_model(monkeypatch, replies):
    created = []

    class FakeModel:
        def __init__(self, **kwargs):
            self.replies = list(replies)
            self.messages = []
            created.append(self)

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            self.messages.append(list(messages))
            reply = self.replies.pop(0)
            if isinstance(reply, BaseException):
                raise reply
            return reply

    monkeypatch.setattr(cli, "ChatOpenAI", FakeModel)
    monkeypatch.setenv("LLM_API_KEY", "offline-test")
    monkeypatch.setenv("LLM_MODEL", "offline-test")
    return created


def test_list_does_not_require_llm(conn, tmp_path, capsys, monkeypatch):
    _new_task(conn, "task-list", tmp_path / "workspace")
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--list"])

    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "task_id" in out
    assert "task-list" in out
    assert "pending" in out


def test_resolve_with_batch_does_not_require_llm(conn, tmp_path, capsys, monkeypatch):
    _unknown_effect_task(conn, tmp_path, "task-resolve")
    capsys.readouterr()
    monkeypatch.setattr(
        sys, "argv", ["promise_pi", "--resolve", "task-resolve", "c1", "retry", "--batch", "0"]
    )

    assert cli.main() == 0
    task = get_task(conn, "task-resolve")
    assert task["pause_reason"] == "interrupted"
    assert get_tool_call(conn, "task-resolve", 0, "c1")["status"] == "pending"
    assert "已记录人工核对" in capsys.readouterr().out


def test_resolve_failure_returns_one(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-resolve-fail", PauseReason.interrupted)
    capsys.readouterr()
    monkeypatch.setattr(
        sys, "argv", ["promise_pi", "--resolve", "task-resolve-fail", "c1", "retry"]
    )

    assert cli.main() == 1
    assert "无法核对任务" in capsys.readouterr().err


def test_resume_requires_explicit_permission_mode(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--resume", "missing"])

    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--resume 必须显式指定 --permission-mode" in capsys.readouterr().err


def test_resume_missing_task_does_not_require_llm(capsys, monkeypatch):
    monkeypatch.setattr(
        sys, "argv", ["promise_pi", "--resume", "missing", "--permission-mode", "workspace"]
    )

    assert cli.main() == 1
    assert "不存在" in capsys.readouterr().out


def test_resume_prints_permission_mode_and_answer(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-resume", PauseReason.interrupted)
    created = _install_model(monkeypatch, [AIMessage(content="done")])
    monkeypatch.setattr(
        sys,
        "argv",
        ["promise_pi", "--resume", "task-resume", "--permission-mode", "workspace"],
    )

    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "权限模式: workspace" in out
    assert "回答: done" in out
    assert [message.content for message in created[0].messages[0]] == ["system", "do it"]


def test_resume_without_snapshot_injects_system_prompt(conn, tmp_path, capsys, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    _new_task(conn, "task-no-snapshot", workspace)
    with transaction(conn):
        epoch = claim_task(conn, "task-no-snapshot", "w1", 30)
    with transaction(conn):
        pause_task(conn, "task-no-snapshot", "w1", epoch, PauseReason.interrupted)

    created = _install_model(monkeypatch, [AIMessage(content="done")])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "promise_pi",
            "--resume",
            "task-no-snapshot",
            "--permission-mode",
            "workspace",
        ],
    )

    assert cli.main() == 0
    first_input = created[0].messages[0]
    assert "你是 Coding Agent" in first_input[0].content
    assert first_input[1].content == "do it"


def test_resume_lock_busy_is_reported(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-busy", PauseReason.interrupted)
    _install_model(monkeypatch, [])
    lock = TaskLock(tmp_path / "locks", "task-busy")
    assert lock.acquire() is True
    try:
        monkeypatch.setattr(
            sys,
            "argv",
            ["promise_pi", "--resume", "task-busy", "--permission-mode", "workspace"],
        )
        assert cli.main() == 1
    finally:
        lock.release()
    assert "锁被持有" in capsys.readouterr().out


def test_resume_unknown_effect_is_rejected_until_resolved(conn, tmp_path, capsys, monkeypatch):
    _unknown_effect_task(conn, tmp_path, "task-unknown")
    _install_model(monkeypatch, [])
    monkeypatch.setattr(
        sys,
        "argv",
        ["promise_pi", "--resume", "task-unknown", "--permission-mode", "workspace"],
    )

    assert cli.main() == 1
    out = capsys.readouterr().out
    assert "不可认领" in out
    assert "unknown_effect" in out


def test_resume_waits_for_lease_expiry(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-wait", None)
    with transaction(conn):
        conn.execute(
            "UPDATE tasks SET lease_expires_at = ? WHERE task_id = ?",
            (
                (datetime.now(timezone.utc) + timedelta(seconds=1.5)).isoformat(),
                "task-wait",
            ),
        )
    _install_model(monkeypatch, [AIMessage(content="done")])
    monkeypatch.setattr(
        sys,
        "argv",
        ["promise_pi", "--resume", "task-wait", "--permission-mode", "workspace"],
    )

    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "租约尚未过期，等待" in out
    assert "回答: done" in out


def test_resume_does_not_wait_without_lease_expiry(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-null-lease", None)
    with transaction(conn):
        conn.execute(
            "UPDATE tasks SET lease_expires_at = NULL WHERE task_id = ?",
            ("task-null-lease",),
        )
    _install_model(monkeypatch, [])
    monkeypatch.setattr(
        sys,
        "argv",
        ["promise_pi", "--resume", "task-null-lease", "--permission-mode", "workspace"],
    )
    monkeypatch.setattr(cli.time, "sleep", lambda *_: pytest.fail("不应等待"))

    assert cli.main() == 1
    assert "不可认领" in capsys.readouterr().out


def test_resume_keyboard_interrupt_returns_130(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-interrupt", PauseReason.interrupted)
    _install_model(monkeypatch, [KeyboardInterrupt()])
    monkeypatch.setattr(
        sys,
        "argv",
        ["promise_pi", "--resume", "task-interrupt", "--permission-mode", "workspace"],
    )

    assert cli.main() == 130
    out = capsys.readouterr().out
    assert "task-interrupt" in out


def test_resume_claim_window_interrupt_returns_130(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-claim-interrupt", PauseReason.interrupted)
    _install_model(monkeypatch, [AIMessage(content="done")])

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr("promise_pi.runtime.engine.claim_task", interrupt)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "promise_pi",
            "--resume",
            "task-claim-interrupt",
            "--permission-mode",
            "workspace",
        ],
    )

    assert cli.main() == 130
    out = capsys.readouterr().out
    assert "task-claim-interrupt" in out


def test_modes_are_mutually_exclusive(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--list", "do it"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2

    monkeypatch.setattr(sys, "argv", ["promise_pi", "--resume", "t1", "--list"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2


def test_log_prints_events_in_seq_order_without_llm(conn, tmp_path, capsys, monkeypatch):
    _new_task(conn, "task-log", tmp_path / "workspace")
    with transaction(conn):
        append_event(
            conn,
            make_event(EventType.turn_created, task_id="task-log"),
            task_id="task-log",
        )
        append_event(
            conn,
            make_event(
                EventType.tool_finished,
                task_id="task-log",
                tool_name="read",
                status="success",
            ),
            task_id="task-log",
        )
        append_event(
            conn,
            make_event(EventType.turn_cancelled, task_id="task-log"),
            task_id="task-log",
        )
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--log", "task-log"])

    assert cli.main() == 0
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    assert lines[0].startswith("seq\tevent_type\t")
    assert lines[1].startswith("1\tturn_created\t")
    assert lines[2].startswith("2\ttool_finished\t")
    assert lines[3].startswith("3\tturn_cancelled\t")


def test_cancel_running_only_requests(conn, tmp_path, capsys, monkeypatch):
    _new_task(conn, "task-cancel-running", tmp_path / "workspace")
    with transaction(conn):
        claim_task(conn, "task-cancel-running", "w1", 30)
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cancel", "task-cancel-running"])

    assert cli.main() == 0
    task = get_task(conn, "task-cancel-running")
    assert task["status"] == "running"
    assert task["cancel_requested"] == 1
    assert "已请求取消" in capsys.readouterr().out


def test_cancel_pending_only_requests(conn, tmp_path, capsys, monkeypatch):
    _new_task(conn, "task-cancel-pending", tmp_path / "workspace")
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cancel", "task-cancel-pending"])

    assert cli.main() == 0
    task = get_task(conn, "task-cancel-pending")
    assert task["status"] == "pending"
    assert task["cancel_requested"] == 1
    assert "第一个安全边界" in capsys.readouterr().out


def test_cancel_paused_terminates(conn, tmp_path, capsys, monkeypatch):
    _snapshot_task(conn, tmp_path, "task-cancel-paused", PauseReason.budget)
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cancel", "task-cancel-paused"])

    assert cli.main() == 0
    task = get_task(conn, "task-cancel-paused")
    assert task["status"] == "cancelled"
    assert task["pause_reason"] is None
    assert task["cancel_requested"] == 1
    assert "cancelled" in capsys.readouterr().out


def test_cancel_unknown_effect_warns_before_discarding(
    conn, tmp_path, capsys, monkeypatch
):
    _unknown_effect_task(conn, tmp_path, "task-cancel-unknown")
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cancel", "task-cancel-unknown"])

    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "警告" in out
    assert "放弃未确认的副作用" in out
    assert get_task(conn, "task-cancel-unknown")["status"] == "cancelled"


def test_cancel_terminal_reports_without_error(conn, tmp_path, capsys, monkeypatch):
    _new_task(conn, "task-cancel-terminal", tmp_path / "workspace")
    with transaction(conn):
        conn.execute(
            "UPDATE tasks SET status = 'completed' WHERE task_id = ?",
            ("task-cancel-terminal",),
        )
    capsys.readouterr()
    monkeypatch.setattr(
        sys, "argv", ["promise_pi", "--cancel", "task-cancel-terminal"]
    )

    assert cli.main() == 0
    assert get_task(conn, "task-cancel-terminal")["status"] == "completed"
    assert "终态" in capsys.readouterr().out


def test_readonly_modes_reject_budget_options(monkeypatch, capsys):
    monkeypatch.setattr(
        sys, "argv", ["promise_pi", "--list", "--max-model-calls", "3"]
    )
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "预算参数" in capsys.readouterr().err


def test_invalid_budget_option_is_rejected(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--max-model-calls", "0"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    assert "--max-model-calls 必须大于 0" in capsys.readouterr().err


def test_log_conflicts_with_task(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--log", "t1", "do it"])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2


def test_normal_task_prints_task_id_and_statistics(conn, tmp_path, capsys, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    _install_model(monkeypatch, [AIMessage(content="done")])
    monkeypatch.setattr(
        sys,
        "argv",
        ["promise_pi", "--cwd", str(workspace), "do it"],
    )
    monkeypatch.setattr("builtins.input", _eof)

    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "任务 ID:" in out
    assert "model_calls=1" in out
    assert "tokens_in=0" in out
    assert "回答: done" in out


def test_cli_max_model_calls_executes_batch_then_pauses(
    conn, tmp_path, capsys, monkeypatch
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    _install_model(
        monkeypatch,
        [
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "read", "args": {"path": "a.txt"}, "id": "c1"}
                ],
            )
        ],
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "promise_pi",
            "--cwd",
            str(workspace),
            "--max-model-calls",
            "1",
            "read a.txt",
        ],
    )
    monkeypatch.setattr("builtins.input", _eof)

    assert cli.main() == 1
    out = capsys.readouterr().out
    assert "已达到模型调用上限" in out
    assert "model_calls=1" in out


def test_cli_budget_environment_is_used(conn, tmp_path, capsys, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("hello", encoding="utf-8")
    _install_model(
        monkeypatch,
        [
            AIMessage(
                content="",
                tool_calls=[
                    {"name": "read", "args": {"path": "a.txt"}, "id": "c1"}
                ],
            )
        ],
    )
    monkeypatch.setenv("PROMISE_MAX_MODEL_CALLS", "1")
    monkeypatch.setattr(
        sys, "argv", ["promise_pi", "--cwd", str(workspace), "read a.txt"]
    )
    monkeypatch.setattr("builtins.input", _eof)

    assert cli.main() == 1
    assert "已达到模型调用上限" in capsys.readouterr().out
