from io import StringIO

import pytest

from promise_pi.clients.cli.renderer import TerminalRenderer
from promise_pi.core import AgentEvent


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
