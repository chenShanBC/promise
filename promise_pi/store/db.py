"""SQLite 连接、建表与事务工具。"""

from contextlib import contextmanager
from pathlib import Path
import sqlite3

SCHEMA_VERSION = 1

_SCHEMA_STATEMENTS = (
    """
    CREATE TABLE IF NOT EXISTS schema_version (
        version INTEGER PRIMARY KEY
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id          TEXT PRIMARY KEY,
        title               TEXT,
        status              TEXT NOT NULL,
        goal_id             TEXT,
        pending_user_input  INTEGER NOT NULL DEFAULT 0,
        no_progress_turns   INTEGER NOT NULL DEFAULT 0,
        created_at          TEXT NOT NULL,
        updated_at          TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tasks (
        task_id             TEXT PRIMARY KEY,
        prompt              TEXT NOT NULL,
        workspace           TEXT NOT NULL,
        status              TEXT NOT NULL,
        phase               TEXT,
        pause_reason        TEXT,
        session_id          TEXT NOT NULL REFERENCES sessions(session_id),
        goal_id             TEXT,
        turn_index          INTEGER NOT NULL DEFAULT 0,
        model_calls         INTEGER NOT NULL DEFAULT 0,
        step_count          INTEGER NOT NULL DEFAULT 0,
        tokens_in           INTEGER NOT NULL DEFAULT 0,
        tokens_out          INTEGER NOT NULL DEFAULT 0,
        cost_cents          INTEGER NOT NULL DEFAULT 0,
        verify_command      TEXT,
        task_type           TEXT,
        cancel_requested    INTEGER NOT NULL DEFAULT 0,
        result              TEXT,
        worker_id           TEXT,
        lease_epoch         INTEGER NOT NULL DEFAULT 0,
        heartbeat_at        TEXT,
        lease_expires_at    TEXT,
        created_at          TEXT NOT NULL,
        updated_at          TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        event_id        INTEGER PRIMARY KEY AUTOINCREMENT,
        session_id      TEXT REFERENCES sessions(session_id),
        task_id         TEXT REFERENCES tasks(task_id),
        goal_id         TEXT,
        seq             INTEGER,
        event_type      TEXT NOT NULL,
        summary         TEXT,
        data_json       TEXT NOT NULL DEFAULT '{}',
        duration_ms     INTEGER,
        tokens          INTEGER,
        created_at      TEXT NOT NULL,
        UNIQUE (task_id, seq)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS task_snapshots (
        task_id             TEXT NOT NULL REFERENCES tasks(task_id),
        version             INTEGER NOT NULL,
        phase               TEXT,
        history_json        TEXT,
        messages_json       TEXT,
        pending_calls_json  TEXT,
        cursor              TEXT,
        candidate_answer    TEXT,
        summary_json        TEXT,
        created_at          TEXT NOT NULL,
        UNIQUE (task_id, version)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS tool_calls (
        task_id         TEXT NOT NULL REFERENCES tasks(task_id),
        batch           INTEGER NOT NULL,
        call_id         TEXT NOT NULL,
        tool_name       TEXT NOT NULL,
        args_json       TEXT NOT NULL,
        pre_state       TEXT,
        exec_pid        INTEGER,
        status          TEXT NOT NULL,
        receipt_json    TEXT,
        duration_ms     INTEGER,
        UNIQUE (task_id, batch, call_id)
    )
    """,
)


def connect(path: str | Path) -> sqlite3.Connection:
    """打开数据库并设置本项目约定的连接参数。"""
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_db(path: str | Path) -> None:
    """建表并写入 schema_version；可重复调用。"""
    conn = connect(path)
    try:
        with transaction(conn):
            for statement in _SCHEMA_STATEMENTS:
                conn.execute(statement)
            row = conn.execute("SELECT MAX(version) AS version FROM schema_version").fetchone()
            if row["version"] is None:
                conn.execute("INSERT INTO schema_version(version) VALUES (?)", (SCHEMA_VERSION,))
    finally:
        conn.close()


@contextmanager
def transaction(conn: sqlite3.Connection):
    """写事务：BEGIN IMMEDIATE，正常提交，异常回滚。"""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
