"""跨进程单机任务锁。"""

import os
from pathlib import Path
import subprocess
import sys

from promise_pi.runtime.lock import TaskLock

_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT = """
import sys, time
from promise_pi.runtime.lock import TaskLock
lock = TaskLock(sys.argv[1], sys.argv[2])
ok = lock.acquire()
print("ACQUIRED" if ok else "BUSY", flush=True)
if ok:
    time.sleep(float(sys.argv[3]))
"""


def _child_env():
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        value for value in [str(_ROOT), env.get("PYTHONPATH", "")] if value
    )
    return env


def _spawn(lock_dir, task_id, sleep_seconds):
    # 避免 venv 的 Windows 启动器再派生真正的解释器，否则 terminate 可能杀不到持锁进程。
    executable = getattr(sys, "_base_executable", sys.executable)
    return subprocess.Popen(
        [executable, "-c", _SCRIPT, str(lock_dir), task_id, str(sleep_seconds)],
        cwd=_ROOT,
        env=_child_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def test_child_process_sees_held_lock(tmp_path):
    lock_dir = tmp_path / "locks"
    lock = TaskLock(lock_dir, "shared")
    assert lock.acquire() is True
    process = _spawn(lock_dir, "shared", 0)
    try:
        assert process.stdout.readline().strip() == "BUSY"
        assert process.wait(timeout=15) == 0
    finally:
        lock.release()


def test_lock_is_released_when_holder_is_killed(tmp_path):
    lock_dir = tmp_path / "locks"
    process = _spawn(lock_dir, "shared", 30)
    try:
        assert process.stdout.readline().strip() == "ACQUIRED"
        process.terminate()
        process.wait(timeout=15)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=15)

    lock = TaskLock(lock_dir, "shared")
    assert lock.acquire() is True
    lock.release()


def test_two_processes_racing_only_one_acquires(tmp_path):
    lock_dir = tmp_path / "locks"
    first = _spawn(lock_dir, "race", 30)
    second = _spawn(lock_dir, "race", 30)
    try:
        lines = [first.stdout.readline().strip(), second.stdout.readline().strip()]
        assert sorted(lines) == ["ACQUIRED", "BUSY"]
        for process in (first, second):
            if process.poll() is None:
                process.terminate()
        for process in (first, second):
            process.wait(timeout=15)
    finally:
        for process in (first, second):
            if process.poll() is None:
                process.kill()
                process.wait(timeout=15)

    lock = TaskLock(lock_dir, "race")
    assert lock.acquire() is True
    lock.release()
