"""单机任务文件锁：由操作系统持有，进程退出时自动释放。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

if os.name == "nt":  # pragma: no cover - 平台分支由对应系统测试覆盖
    import msvcrt
else:
    import fcntl


class TaskLockHeld(Exception):
    """任务锁已被其他执行者持有。"""


class TaskLock:
    """按 task_id 派生锁文件，使用操作系统级独占锁。"""

    def __init__(self, lock_dir: str | Path, task_id: str):
        self.lock_dir = Path(lock_dir)
        self.task_id = str(task_id)
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(self.task_id.encode("utf-8")).hexdigest()
        self.path = self.lock_dir / f"{digest}.lock"
        self._handle = None

    def acquire(self, blocking: bool = False) -> bool:
        if self._handle is not None:
            return True
        handle = self.path.open("a+b")
        try:
            handle.seek(0, os.SEEK_END)
            if handle.tell() == 0:
                handle.write(b"\0")
                handle.flush()
            handle.seek(0)
            if os.name == "nt":  # pragma: no cover - 平台分支
                mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
                msvcrt.locking(handle.fileno(), mode, 1)
            else:
                operation = fcntl.LOCK_EX
                if not blocking:
                    operation |= fcntl.LOCK_NB
                fcntl.flock(handle.fileno(), operation)
        except OSError:
            handle.close()
            return False
        self._handle = handle
        return True

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        try:
            handle.seek(0)
            if os.name == "nt":  # pragma: no cover - 平台分支
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            handle.close()

    def __enter__(self) -> "TaskLock":
        if not self.acquire():
            raise TaskLockHeld(self.task_id)
        return self

    def __exit__(self, exc_type, exc, traceback) -> None:
        self.release()
