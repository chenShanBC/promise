"""独立心跳线程：续租失败时失败闭合，避免旧执行者继续提交。"""

from __future__ import annotations

import threading
from pathlib import Path

from ..store import connect, heartbeat, transaction
from ..store.repo import LeaseLost


class LeaseKeeper:
    """后台续租；任何续租异常都置 lost 并退出。"""

    def __init__(
        self,
        task_id: str,
        worker_id: str,
        lease_epoch: int,
        lease_seconds: int,
        db_path: str | Path,
        *,
        interval: float | None = None,
    ):
        if lease_seconds <= 0:
            raise ValueError("lease_seconds 必须大于 0")
        self.task_id = task_id
        self.worker_id = worker_id
        self.lease_epoch = lease_epoch
        self.lease_seconds = lease_seconds
        self.db_path = Path(db_path)
        self.interval = float(interval) if interval is not None else lease_seconds / 3
        if self.interval <= 0:
            raise ValueError("interval 必须大于 0")
        self.lost = False
        self.last_error: str | None = None
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if self.lost:
            return
        if self._stop_event.is_set():
            self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=f"promise-lease-{self.task_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join()

    def _run(self) -> None:
        conn = None
        try:
            conn = connect(self.db_path)
            while not self._stop_event.wait(self.interval):
                with transaction(conn):
                    ok = heartbeat(
                        conn,
                        self.task_id,
                        self.worker_id,
                        self.lease_epoch,
                        self.lease_seconds,
                    )
                if not ok:
                    self.lost = True
                    self.last_error = "lease lost"
                    return
        except LeaseLost as exc:
            self.lost = True
            self.last_error = str(exc)
        except Exception as exc:  # 失败闭合：任何异常都停止续租
            self.lost = True
            self.last_error = f"{type(exc).__name__}: {exc}"
        finally:
            if conn is not None:
                conn.close()
