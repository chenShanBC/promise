from io import StringIO

import pytest

from promise_pi.clients.cli.renderer import TerminalRenderer
from promise_pi.component_03_tools import ToolRegistry, create_tools
from promise_pi.core.event_data import tool_info
from promise_pi.core.events import RunEvents
from promise_pi.core.messages import ToolCall, ToolRequest
from promise_pi.utils.redaction import SecretRedactor


@pytest.mark.parametrize("cmd,expected", [
    ("python -m venv .venv", "python -m venv .venv"),
    (r".venv\Scripts\python.exe -m pip install -r requirements.txt",
     r".venv\Scripts\python.exe -m pip install -r requirements.txt"),
    ("pip install pytest==8.3.4", "pip install pytest==8.3.4"),
    ("git status && echo private", "git status [命令参数已隐藏]"),
    ("pip install --index-url https://name:private@test", "pip install [命令参数已隐藏]"),
    ("python -c 'print(123)'", "python -c [命令参数已隐藏]"),
    ("pip install private", "pip install [命令参数已隐藏]"),
    ("custom private", "[命令参数已隐藏]"),
])
def test_command_summary(cmd, expected, monkeypatch):
    monkeypatch.setenv("CUSTOM_TOKEN", "private")
    call = ToolCall("id", "shell", {"command": cmd})
    assert tool_info(call, SecretRedactor().text)["arguments"]["command"] == expected
    assert call.args["command"] == cmd


@pytest.mark.parametrize("timeout", [1, 6])
def test_silent_shell_timer(tmp_path, monkeypatch, timeout):
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("COLUMNS", "45")
    stream = StringIO()
    stream.isatty = lambda: True
    renderer = TerminalRenderer(stream=stream)
    (tmp_path / "sample.py").write_text(
        "import time\ntime.sleep(2.3)\nprint('private')\nraise SystemExit(2)", encoding="utf-8")
    redact = SecretRedactor().text
    tools = ToolRegistry(create_tools(tmp_path, command_timeout=timeout), redact)
    events = RunEvents(renderer.handle, redact)
    result = events.dispatch(ToolRequest(ToolCall("abc", "shell", {"command": "python sample.py"})),
                             tools.handle)
    out = stream.getvalue()
    assert "private" not in out and "%" not in out and "已运行 0 秒" in out
    assert not renderer.pending and not renderer.width and renderer._timer is None
    if timeout == 1:
        assert "命令执行超时" in out
    else:
        assert out.index("已运行 1 秒") < out.index("已运行 2 秒") < out.index("exit 2")
        assert "private" in result.output


def test_redirected_shell_has_no_timer():
    from promise_pi.core import AgentEvent

    stream = StringIO()
    renderer = TerminalRenderer(stream=stream)
    renderer.handle(AgentEvent("tool.started", "run", 1, "", {
        "tool": "shell", "call_id": "1", "arguments": {"command": "git status"}}))
    assert renderer._timer is None and "已运行" not in stream.getvalue()
