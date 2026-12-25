"""Tick 状态机：模型、工具、恢复与执行权管理。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langsmith import tracing_context

from ..redaction import SecretRedactor
from ..store import (
    LeaseLost,
    append_event,
    claim_task,
    commit_model_reply,
    commit_tool_result,
    create_initial_snapshot,
    fail_task,
    finish_step,
    get_snapshot,
    get_snapshot_messages,
    get_task,
    get_tool_call,
    init_db,
    list_expired_leases,
    mark_tool_started,
    pause_task,
    reserve_model_call,
    transaction,
)
from .events import EventType, make_event
from .lease import LeaseKeeper
from .lock import TaskLock
from .state import PauseReason, TaskPhase, TaskStatus

_READ_ONLY_TOOLS = frozenset({"list_dir", "read"})
_REPLY_FIELDS = (
    "content",
    "additional_kwargs",
    "response_metadata",
    "tool_calls",
    "id",
    "name",
)
_INITIAL_MESSAGE_FIELDS = (*_REPLY_FIELDS, "tool_call_id")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} 必须是正整数") from exc
    if value <= 0:
        raise ValueError(f"{name} 必须是正整数")
    return value


def _promise_home() -> Path:
    home = Path(os.getenv("PROMISE_HOME") or (Path.home() / ".promise")).expanduser()
    home.mkdir(parents=True, exist_ok=True)
    return home


def default_db_path() -> Path:
    return _promise_home() / "promise.db"


def default_lock_dir() -> Path:
    directory = _promise_home() / "locks"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def default_lease_seconds() -> int:
    return _env_int("PROMISE_LEASE_SECONDS", 30)


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _receipt_text(receipt) -> str:
    if isinstance(receipt, str):
        return receipt
    return json.dumps(receipt, ensure_ascii=False)


def _main_db_file(conn: sqlite3.Connection) -> str:
    for row in conn.execute("PRAGMA database_list").fetchall():
        if row[1] == "main":
            return row[2] or ""
    return ""


def _pid_alive(pid: int | None) -> bool:
    if pid is None:
        return False
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - 平台分支
        import ctypes

        process_query_limited_information = 0x1000
        still_active = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(process_query_limited_information, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == still_active
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class RunResult:
    """一次 run_to_completion 的结构化结果。"""

    kind: str
    task_id: str
    task: dict | None = None
    reason: str | None = None
    answer: str | None = None
    error: str | None = None
    interrupted: bool = False


class Engine:
    """按 task_id 推进一个 Turn 的执行状态机。"""

    default_db_path = staticmethod(default_db_path)
    default_lock_dir = staticmethod(default_lock_dir)
    default_lease_seconds = staticmethod(default_lease_seconds)

    def __init__(
        self,
        conn,
        model,
        tools_map,
        *,
        db_path=None,
        worker_id: str,
        redactor=None,
        lease_seconds=None,
        lock_dir=None,
        max_model_calls=8,
        event_sink=None,
    ):
        self.conn = conn
        self.model = model
        self.tools_map = tools_map
        self.worker_id = worker_id
        self.redactor = redactor or SecretRedactor()
        self.db_path = Path(db_path) if db_path is not None else default_db_path()
        self.lock_dir = Path(lock_dir) if lock_dir is not None else default_lock_dir()
        self.lease_seconds = int(
            lease_seconds if lease_seconds is not None else default_lease_seconds()
        )
        if self.lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于 0")
        self.max_model_calls = 8 if max_model_calls is None else int(max_model_calls)
        if self.max_model_calls < 1:
            raise ValueError("max_model_calls 必须大于 0")
        self.event_sink = event_sink
        self._lease: LeaseKeeper | None = None
        self._reset_run_state()

        main_file = _main_db_file(conn)
        if not main_file:
            raise ValueError("Engine 需要文件型 SQLite 数据库，不支持 :memory:")
        if os.path.normcase(str(Path(main_file).resolve())) != os.path.normcase(
            str(self.db_path.resolve())
        ):
            raise ValueError("conn 必须指向 db_path")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        init_db(self.db_path)

    def _reset_run_state(self) -> None:
        self._run_model_calls = 0
        self._failure_reason: str | None = None
        self._last_error: str | None = None
        self._answer: str | None = None

    # ------------------------------------------------------------------ 事件与消息
    def _publish(self, *events) -> None:
        if self.event_sink is None:
            return
        for event in events:
            if event is None:
                continue
            try:
                self.event_sink(event)
            except Exception:
                # 展示层故障不能中断已经提交的执行；KeyboardInterrupt 仍然向上传播。
                pass

    def _lease_lost(self) -> bool:
        return self._lease is not None and self._lease.lost

    def _safe_reply(self, reply) -> AIMessage:
        updates = {
            field: self.redactor.value(getattr(reply, field))
            for field in _REPLY_FIELDS
            if hasattr(reply, field)
        }
        return reply.model_copy(update=updates)

    def _safe_messages(self, messages) -> list:
        safe = []
        for message in messages or []:
            if not isinstance(message, BaseMessage):
                safe.append(self.redactor.value(message))
                continue
            updates = {
                field: self.redactor.value(getattr(message, field))
                for field in _INITIAL_MESSAGE_FIELDS
                if hasattr(message, field)
            }
            safe.append(message.model_copy(update=updates))
        return safe

    def get_messages(self, task_id: str) -> list[BaseMessage]:
        """返回本任务模型可见的完整消息；await_tools 时按回执补 ToolMessage。"""
        snapshot = get_snapshot(self.conn, task_id)
        if snapshot is None:
            return []
        task = get_task(self.conn, task_id)
        phase = (task["phase"] if task is not None else snapshot["phase"]) or (
            TaskPhase.await_model.value
        )
        messages = get_snapshot_messages(self.conn, task_id)
        if phase != TaskPhase.await_tools.value:
            return messages

        present = {
            message.tool_call_id
            for message in messages
            if isinstance(message, ToolMessage)
        }
        try:
            pending = json.loads(snapshot["pending_calls_json"] or "[]")
        except (TypeError, ValueError):
            pending = []
        for call in pending:
            call_id = call.get("call_id")
            if not call_id or call_id in present:
                continue
            batch = call.get("batch", task["step_count"] if task is not None else 0)
            record = get_tool_call(self.conn, task_id, batch, call_id)
            if (
                record is None
                or record["status"] not in {"success", "error"}
                or record["receipt_json"] is None
            ):
                continue
            try:
                receipt = json.loads(record["receipt_json"])
            except (TypeError, ValueError):
                receipt = record["receipt_json"]
            messages.append(
                ToolMessage(
                    content=self.redactor.text(_receipt_text(receipt)),
                    name=self.redactor.text(record["tool_name"]),
                    tool_call_id=call_id,
                    status=record["status"],
                )
            )
            present.add(call_id)
        return messages

    def get_model_messages(self, task_id: str) -> list[BaseMessage]:
        return get_snapshot_messages(self.conn, task_id, history=True) + self.get_messages(
            task_id
        )

    # ------------------------------------------------------------------ 启动恢复
    def recover_on_startup(self) -> list[str]:
        """只返回租约已过期且当前可拿锁的任务，不认领、不写租约、不执行工具。"""
        candidates = []
        for task in list_expired_leases(self.conn):
            lock = TaskLock(self.lock_dir, task["task_id"])
            if not lock.acquire():
                continue
            lock.release()
            candidates.append(task["task_id"])
        return candidates

    # ------------------------------------------------------------------ tick
    def tick(self, task_id: str, lease_epoch: int) -> None:
        if self._lease_lost():
            return
        task = get_task(self.conn, task_id)
        if task is None or task["status"] != TaskStatus.running.value:
            return
        if get_snapshot(self.conn, task_id) is None:
            raise ValueError("任务尚无快照，请先创建初始快照")
        phase = task["phase"] or TaskPhase.await_model.value
        if phase == TaskPhase.await_model.value:
            self._tick_model(task, lease_epoch)
        elif phase == TaskPhase.await_tools.value:
            self._tick_tools(task, lease_epoch)
        elif phase == TaskPhase.await_verify.value:
            self._tick_verify(task, lease_epoch)

    def _pause_event(self, task_id: str, reason: str, **extra) -> dict:
        data = {"task_id": task_id, "reason": reason, "pause_reason": reason, **extra}
        return make_event(EventType.turn_paused, **data)

    def _tick_model(self, task: dict, lease_epoch: int) -> None:
        task_id = task["task_id"]
        if self._lease_lost():
            return
        if self._run_model_calls >= self.max_model_calls:
            if self._lease_lost():
                return
            event = self._pause_event(
                task_id,
                PauseReason.budget.value,
                used=self._run_model_calls,
                limit=self.max_model_calls,
            )
            with transaction(self.conn):
                pause_task(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    PauseReason.budget,
                    event=event,
                )
            self._publish(event)
            return

        if self._lease_lost():
            return
        request_event = make_event(
            EventType.model_requested,
            task_id=task_id,
            step_count=task["step_count"],
        )
        with transaction(self.conn):
            reserve_model_call(self.conn, task_id, self.worker_id, lease_epoch)
            append_event(self.conn, request_event, task_id=task_id)
        self._publish(request_event)
        self._run_model_calls += 1

        try:
            with tracing_context(enabled=False):
                reply = self.model.invoke(self.get_model_messages(task_id))
        except Exception as exc:
            self._last_error = self.redactor.text(
                f"模型请求失败（{type(exc).__name__}）: {exc}"
            )
            if self._lease_lost():
                return
            event = self._pause_event(
                task_id, PauseReason.interrupted.value, error=self._last_error
            )
            with transaction(self.conn):
                pause_task(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    PauseReason.interrupted,
                    event=event,
                )
            self._publish(event)
            return

        calls = reply.tool_calls
        ids = [call.get("id") for call in calls]
        if (
            reply.response_metadata.get("finish_reason") in {"length", "content_filter"}
            or reply.invalid_tool_calls
            or not all(ids)
            or len(set(ids)) != len(ids)
        ):
            self._failure_reason = "invalid_reply"
            if self._lease_lost():
                return
            event = make_event(
                EventType.turn_failed, task_id=task_id, reason="invalid_reply"
            )
            with transaction(self.conn):
                fail_task(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    error="模型回复不完整或工具调用格式无效",
                    event=event,
                )
            self._publish(event)
            return

        if calls and self._run_model_calls >= self.max_model_calls:
            if self._lease_lost():
                return
            event = self._pause_event(
                task_id,
                PauseReason.budget.value,
                used=self._run_model_calls,
                limit=self.max_model_calls,
            )
            with transaction(self.conn):
                pause_task(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    PauseReason.budget,
                    event=event,
                )
            self._publish(event)
            return

        safe_reply = self._safe_reply(reply)
        if self._lease_lost():
            return
        full_messages = self.get_messages(task_id) + [safe_reply]
        history = get_snapshot_messages(self.conn, task_id, history=True)
        reply_event = make_event(
            EventType.model_replied,
            task_id=task_id,
            tool_calls=len(calls),
            step_count=task["step_count"],
        )
        if self._lease_lost():
            return
        if calls:
            pending_calls = [
                {
                    "batch": task["step_count"],
                    "call_id": call["id"],
                    "tool_name": call["name"],
                    "args": call["args"],
                }
                for call in calls
            ]
            with transaction(self.conn):
                commit_model_reply(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    phase=TaskPhase.await_tools,
                    history=history,
                    messages=full_messages,
                    pending_calls=pending_calls,
                    event=reply_event,
                )
        else:
            self._answer = safe_reply.text
            with transaction(self.conn):
                commit_model_reply(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    phase=TaskPhase.await_verify,
                    history=history,
                    messages=full_messages,
                    candidate_answer=safe_reply.text,
                    event=reply_event,
                )
        self._publish(reply_event)

    def _tick_tools(self, task: dict, lease_epoch: int) -> None:
        task_id = task["task_id"]
        snapshot = get_snapshot(self.conn, task_id)
        if snapshot is None:
            return
        try:
            pending = json.loads(snapshot["pending_calls_json"] or "[]")
        except (TypeError, ValueError):
            pending = []

        for call in pending:
            if self._lease_lost():
                return
            batch = call.get("batch", task["step_count"])
            call_id = call["call_id"]
            tool_name = call["tool_name"]
            args = call.get("args") or {}
            existing = get_tool_call(self.conn, task_id, batch, call_id)

            if existing is not None and existing["status"] in {"success", "error"}:
                continue

            if existing is not None and existing["status"] == "unknown" and existing[
                "receipt_json"
            ] is None:
                self._pause_unknown(task, lease_epoch)
                return

            if existing is not None and existing["status"] == "running" and existing[
                "receipt_json"
            ] is None:
                if _pid_alive(existing["exec_pid"]) or tool_name not in _READ_ONLY_TOOLS:
                    if self._lease_lost():
                        return
                    event = self._pause_event(
                        task_id,
                        PauseReason.unknown_effect.value,
                        tool_name=tool_name,
                        call_id=call_id,
                    )
                    with transaction(self.conn):
                        commit_tool_result(
                            self.conn,
                            task_id,
                            batch,
                            call_id,
                            self.worker_id,
                            lease_epoch,
                            status="unknown",
                            receipt=None,
                        )
                        pause_task(
                            self.conn,
                            task_id,
                            self.worker_id,
                            lease_epoch,
                            PauseReason.unknown_effect,
                            event=event,
                        )
                    self._publish(event)
                    return

            if self._lease_lost():
                return
            started_event = make_event(
                EventType.tool_started,
                task_id=task_id,
                batch=batch,
                call_id=call_id,
                tool_name=self.redactor.text(tool_name),
                status="running",
            )
            with transaction(self.conn):
                mark_tool_started(
                    self.conn,
                    task_id,
                    batch,
                    call_id,
                    os.getpid(),
                    self.worker_id,
                    lease_epoch,
                    tool_name=tool_name,
                    args=args,
                )
                append_event(self.conn, started_event, task_id=task_id)
            self._publish(started_event)

            if self._lease_lost():
                return
            started_at = time.perf_counter()
            try:
                tool = self.tools_map[tool_name]
                with tracing_context(enabled=False):
                    output = tool.invoke(args)
            except Exception as exc:
                output = f"{type(exc).__name__}: {exc}"
                status = "error"
            else:
                status = "success"
            duration_ms = int((time.perf_counter() - started_at) * 1000)
            receipt = self.redactor.text(str(output))
            if self._lease_lost():
                return
            finished_event = make_event(
                EventType.tool_finished,
                task_id=task_id,
                batch=batch,
                call_id=call_id,
                tool_name=self.redactor.text(tool_name),
                status=status,
            )
            with transaction(self.conn):
                commit_tool_result(
                    self.conn,
                    task_id,
                    batch,
                    call_id,
                    self.worker_id,
                    lease_epoch,
                    status=status,
                    receipt=receipt,
                    cursor={"batch": batch, "call_id": call_id},
                    duration_ms=duration_ms,
                    event=finished_event,
                )
            self._publish(finished_event)

        if self._lease_lost():
            return
        messages = self.get_messages(task_id)
        with transaction(self.conn):
            finish_step(
                self.conn,
                task_id,
                self.worker_id,
                lease_epoch,
                messages=messages,
            )

    def _pause_unknown(self, task: dict, lease_epoch: int) -> None:
        if self._lease_lost():
            return
        event = self._pause_event(
            task["task_id"], PauseReason.unknown_effect.value
        )
        with transaction(self.conn):
            pause_task(
                self.conn,
                task["task_id"],
                self.worker_id,
                lease_epoch,
                PauseReason.unknown_effect,
                event=event,
            )
        self._publish(event)

    def _tick_verify(self, task: dict, lease_epoch: int) -> None:
        task_id = task["task_id"]
        if self._lease_lost():
            return
        snapshot = get_snapshot(self.conn, task_id)
        if snapshot is not None and snapshot["candidate_answer"] is not None:
            self._answer = snapshot["candidate_answer"]
        event = self._pause_event(task_id, PauseReason.approval_required.value)
        verify_event = make_event(EventType.verify_pending, task_id=task_id)
        with transaction(self.conn):
            pause_task(
                self.conn,
                task_id,
                self.worker_id,
                lease_epoch,
                PauseReason.approval_required,
                event=event,
            )
            append_event(self.conn, verify_event, task_id=task_id)
        self._publish(event, verify_event)

    # ------------------------------------------------------------------ run
    def _lease_expired(self, task: dict) -> bool:
        expires = _parse_iso(task.get("lease_expires_at"))
        return expires is not None and expires < _utc_now()

    def _write_takeover_skipped(self, task: dict) -> None:
        event = make_event(
            EventType.takeover_skipped,
            task_id=task["task_id"],
            reason="lock_busy",
            lease_expired=self._lease_expired(task),
        )
        try:
            with transaction(self.conn):
                append_event(self.conn, event, task_id=task["task_id"])
        except sqlite3.Error:
            return
        self._publish(event)

    def _current_answer(self, task_id: str) -> str | None:
        answer = self._answer
        if answer is None:
            try:
                snapshot = get_snapshot(self.conn, task_id)
            except sqlite3.Error:
                snapshot = None
            if snapshot is not None:
                answer = snapshot["candidate_answer"]
        return self.redactor.text(answer) if answer is not None else None

    def _safe_task(self, task_id: str) -> dict | None:
        try:
            return get_task(self.conn, task_id)
        except sqlite3.Error:
            return None

    def _build_result(
        self,
        task: dict | None,
        *,
        task_id: str = "",
        lease_lost_exception: bool = False,
        db_error: Exception | None = None,
        interrupted: bool = False,
    ) -> RunResult:
        if task is None:
            if db_error is not None:
                return RunResult(
                    kind="failed",
                    task_id=task_id,
                    reason="db_error",
                    error=self.redactor.text(f"{type(db_error).__name__}: {db_error}"),
                    interrupted=interrupted,
                )
            if lease_lost_exception:
                return RunResult(
                    kind="lease_lost",
                    task_id=task_id,
                    reason="lease_lost",
                    interrupted=interrupted,
                )
            return RunResult(
                kind="not_found",
                task_id=task_id,
                error=None,
                interrupted=interrupted,
            )
        task_id = task["task_id"]
        status = task["status"]
        answer = self._current_answer(task_id)
        error = self._last_error
        if db_error is not None:
            error = self.redactor.text(f"{type(db_error).__name__}: {db_error}")
        reason = None
        if db_error is not None:
            kind = "failed"
            reason = "db_error"
        elif lease_lost_exception:
            kind = "lease_lost"
            reason = "lease_lost"
        elif status == TaskStatus.paused.value:
            kind = "paused"
            reason = task["pause_reason"]
        elif status == TaskStatus.completed.value:
            kind = "completed"
        elif status == TaskStatus.failed.value:
            kind = "failed"
            reason = self._failure_reason or "invalid_reply"
        elif status == TaskStatus.cancelled.value:
            kind = "failed"
            reason = "cancelled"
        else:
            kind = "lease_lost"
            reason = "lease_lost"
        return RunResult(
            kind=kind,
            task_id=task_id,
            task=task,
            reason=reason,
            answer=answer,
            error=error,
            interrupted=interrupted,
        )

    def _handle_interrupt(self, task_id: str, lease_epoch: int) -> RunResult:
        event = self._pause_event(task_id, PauseReason.interrupted.value)
        try:
            with transaction(self.conn):
                task = pause_task(
                    self.conn,
                    task_id,
                    self.worker_id,
                    lease_epoch,
                    PauseReason.interrupted,
                    event=event,
                )
        except LeaseLost:
            current = self._safe_task(task_id)
            # 状态已不是 running 但仍由本次执行者持有，说明是收尾阶段中断，
            # 例如 verify_pending 已提交后 event_sink 触发 KeyboardInterrupt。
            if (
                current is not None
                and current["worker_id"] == self.worker_id
                and current["lease_epoch"] == lease_epoch
                and current["status"] != TaskStatus.running.value
            ):
                return self._build_result(current, task_id=task_id, interrupted=True)
            return self._build_result(
                current,
                task_id=task_id,
                lease_lost_exception=True,
                interrupted=True,
            )
        except sqlite3.Error as exc:
            return self._build_result(
                self._safe_task(task_id),
                task_id=task_id,
                db_error=exc,
                interrupted=True,
            )
        except ValueError:
            return self._build_result(
                self._safe_task(task_id), task_id=task_id, interrupted=True
            )
        self._publish(event)
        return self._build_result(task, task_id=task_id, interrupted=True)

    def run_to_completion(self, task_id: str, *, initial_history=None) -> RunResult:
        self._reset_run_state()
        try:
            task = get_task(self.conn, task_id)
        except sqlite3.Error as exc:
            return RunResult(
                kind="failed",
                task_id=task_id,
                reason="db_error",
                error=self.redactor.text(f"{type(exc).__name__}: {exc}"),
            )
        if task is None:
            return RunResult(kind="not_found", task_id=task_id)

        lock = TaskLock(self.lock_dir, task_id)
        if not lock.acquire():
            if task["status"] == TaskStatus.running.value:
                self._write_takeover_skipped(task)
            return RunResult(kind="lock_busy", task_id=task_id, task=task)

        lease: LeaseKeeper | None = None
        claimed = False
        epoch: int | None = None
        try:
            safe_history = self._safe_messages(initial_history)
            initial_message = HumanMessage(
                content=self.redactor.text(task["prompt"])
            )
            not_claimable: RunResult | None = None
            claimed_event: dict | None = None
            with transaction(self.conn):
                previous = get_task(self.conn, task_id)
                if previous is None:
                    not_claimable = RunResult(
                        kind="not_found", task_id=task_id, task=None
                    )
                else:
                    epoch = claim_task(
                        self.conn, task_id, self.worker_id, self.lease_seconds
                    )
                    if epoch is None:
                        not_claimable = RunResult(
                            kind="not_claimable",
                            task_id=task_id,
                            task=get_task(self.conn, task_id),
                        )
                    else:
                        if previous["status"] == TaskStatus.paused.value:
                            event = make_event(
                                EventType.turn_resumed,
                                task_id=task_id,
                                pause_reason=previous["pause_reason"],
                                lease_epoch=epoch,
                            )
                        elif previous["status"] == TaskStatus.running.value:
                            event = make_event(
                                EventType.lease_taken_over,
                                task_id=task_id,
                                worker_id=self.worker_id,
                                lease_epoch=epoch,
                                old_worker_id=previous["worker_id"],
                                old_lease_epoch=previous["lease_epoch"],
                            )
                        else:
                            event = make_event(
                                EventType.turn_started,
                                task_id=task_id,
                                turn_index=previous["turn_index"],
                                lease_epoch=epoch,
                            )
                        append_event(self.conn, event, task_id=task_id)
                        if get_snapshot(self.conn, task_id) is None:
                            create_initial_snapshot(
                                self.conn,
                                task_id,
                                self.worker_id,
                                epoch,
                                history=safe_history,
                                messages=[initial_message],
                            )
                        claimed_event = event
            if not_claimable is not None:
                return not_claimable
            claimed = True
            if claimed_event is not None:
                self._publish(claimed_event)

            lease = LeaseKeeper(
                task_id,
                self.worker_id,
                epoch,
                self.lease_seconds,
                self.db_path,
            )
            self._lease = lease
            lease.start()

            lease_lost_exception = False
            db_error: Exception | None = None
            try:
                while True:
                    if lease.lost:
                        break
                    self.tick(task_id, epoch)
                    current = get_task(self.conn, task_id)
                    if current is None or current["status"] != TaskStatus.running.value:
                        break
                    if lease.lost:
                        break
            except LeaseLost:
                lease_lost_exception = True
            except sqlite3.Error as exc:
                db_error = exc
            task = self._safe_task(task_id)
            return self._build_result(
                task,
                task_id=task_id,
                lease_lost_exception=lease_lost_exception,
                db_error=db_error,
            )
        except KeyboardInterrupt:
            if not claimed:
                raise
            return self._handle_interrupt(task_id, epoch)
        except LeaseLost:
            return self._build_result(
                self._safe_task(task_id),
                task_id=task_id,
                lease_lost_exception=True,
            )
        except sqlite3.Error as exc:
            return self._build_result(
                self._safe_task(task_id),
                task_id=task_id,
                db_error=exc,
            )
        finally:
            if lease is not None:
                lease.stop()
                self._lease = None
            lock.release()
