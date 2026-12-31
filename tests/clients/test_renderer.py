import re
from io import StringIO

import pytest

from promise_pi.clients.cli.renderer import TerminalRenderer
from promise_pi.core import AgentEvent


class FakeTTY:
    """只模拟交互终端的外部特征：isatty、UTF-8 编码和可写流。"""

    encoding = "utf-8"

    def __init__(self):
        self.chunks = []

    def isatty(self):
        return True

    def fileno(self):
        raise OSError()

    def write(self, text):
        self.chunks.append(text)

    def flush(self):
        pass

    def getvalue(self):
        return "".join(self.chunks)


def _strip(text):
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _event(kind, **data):
    return AgentEvent(kind, "run", 1, "", data)


@pytest.mark.parametrize("live", [True, False])
def test_tool_display(live, monkeypatch):
    monkeypatch.setenv("WT_SESSION", "test")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    stream = StringIO()
    stream.isatty = lambda: live
    renderer = TerminalRenderer(stream=stream)
    cases = [
        ("list_dir", {"path": "."}, {"entry_count": 0}, "0 entries"),
        ("read", {"path": "测试.py"}, {"lines_read": 2, "start_line": 5, "end_line": 6}, "测试.py:5-6"),
        ("edit", {"path": "x"}, {"added_lines": 2, "removed_lines": 1, "diff_preview": "+new"}, "+new"),
        ("write", {"path": "x"}, {"lines_written": 1}, "1 line"),
        ("glob", {"pattern": "*.py"}, {"file_count": 1, "incomplete": True}, "结果不完整"),
        ("grep", {"pattern": "abc", "path": "."}, {"match_count": 3}, "3 matches"),
        ("shell", {"command": "git status"}, {"exit_code": 0}, "exit 0"),
    ]
    for index, (name, args, result, expected) in enumerate(cases):
        info = dict(tool=name, call_id=str(index))
        renderer.handle(AgentEvent("tool.started", "run", index*2+1, "", dict(info, arguments=args)))
        if name == "shell":
            assert "git status" in stream.getvalue()
        end = dict(info, status="success", duration_ms=1000, result=result)
        renderer.handle(AgentEvent("tool.completed", "run", index*2+2, "", end))
        assert expected in stream.getvalue()
    assert not renderer.pending
    assert ("\r" in stream.getvalue()) == live
    assert ("\x1b" in stream.getvalue()) == live


def test_live_blocks_use_compact_style(monkeypatch):
    monkeypatch.setenv("WT_SESSION", "test")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLUMNS", "155")
    monkeypatch.delenv("NO_COLOR", raising=False)
    stream = FakeTTY()
    renderer = TerminalRenderer(stream=stream)
    renderer.banner()
    renderer.handle(_event("tool.started", tool="read", call_id="1", arguments={"path": "a.py"}))
    renderer.handle(_event("tool.completed", tool="read", call_id="1", status="success",
                           duration_ms=2,
                           result={"lines_read": 3, "start_line": 1, "end_line": 3}))
    renderer.handle(_event("run.completed", duration_ms=1300, model_calls=2,
                           tool_calls=1, tool_errors=0))
    renderer.answer("done")
    out = _strip(stream.getvalue())
    assert "▀" in out and "│" in out and "─" in out
    assert "Promise Coding Agent" in out
    assert "Give me a task, and I promise to give you a result" in out
    assert "但授其事，必见功成" in out
    assert "/help" in out and "/exit" in out and "cwd:" not in out
    assert _strip(renderer.prompt) == "promise> " and "\x1b[" in renderer.prompt
    assert "⏺ Read(a.py:1-3)" in out
    assert "⎿" in out and "2ms" in out
    assert "✻ 完成 · 模型 2 次 · 工具 1 次 · 1.3s" in out
    assert "⏺ done" in out
    assert "回答:" not in out and "[OK]" not in out
    assert "\r\x1b[2K" in stream.getvalue()


def test_no_color_live_keeps_layout_but_drops_unicode(monkeypatch):
    monkeypatch.setenv("WT_SESSION", "test")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("COLUMNS", "155")
    monkeypatch.setenv("NO_COLOR", "1")
    stream = FakeTTY()
    renderer = TerminalRenderer(stream=stream)
    renderer.banner()
    renderer.handle(_event("tool.started", tool="list_dir", call_id="1", arguments={"path": "."}))
    renderer.handle(_event("tool.completed", tool="list_dir", call_id="1", status="success",
                           duration_ms=1, result={"entry_count": 2}))
    renderer.answer("done")
    out = stream.getvalue()
    assert "\x1b" not in out and "╭" not in out and "⏺" not in out
    assert "▀" not in out and "│" not in out and "─" not in out
    assert "Promise Coding Agent" in out and "但授其事，必见功成" in out
    assert renderer.prompt == "promise> "
    assert "* List(.)" in out and "|_" in out and "2 entries" in out


def test_banner_and_answer_stay_plain_when_redirected(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    stream = StringIO()
    renderer = TerminalRenderer(stream=stream)
    renderer.banner()
    renderer.answer("done")
    assert renderer.prompt == "promise> "
    assert "Promise Coding Agent" not in stream.getvalue()
    assert stream.getvalue() == "回答: done\n"


def test_dumb_terminal_skips_welcome(monkeypatch):
    monkeypatch.setenv("TERM", "dumb")
    stream = FakeTTY()
    renderer = TerminalRenderer(stream=stream)
    renderer.banner()
    assert stream.getvalue() == ""
    assert renderer.prompt == "promise> "
