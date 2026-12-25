"""测试隔离：每个用例使用独立的 Promise 数据库与锁目录。"""

import pytest


@pytest.fixture(autouse=True)
def promise_home(monkeypatch, tmp_path):
    monkeypatch.setenv("PROMISE_HOME", str(tmp_path))
    monkeypatch.delenv("PROMISE_LEASE_SECONDS", raising=False)
    return tmp_path
