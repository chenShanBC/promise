import re
import signal
import sys
from threading import Event, current_thread, main_thread
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from promise_pi.clients.cli import app as cli
from promise_pi.component_03_tools import PERMISSION_MODES
from promise_pi.config import system_prompt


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


def _feed(monkeypatch, *replies):
    pending = iter(replies)
    monkeypatch.setattr("builtins.input", lambda _: next(pending))


@pytest.fixture
def invoke(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path), "fix"])
    monkeypatch.setenv("LLM_MODEL", "offline")
    monkeypatch.setenv("LLM_API_KEY", "unit-secret-123")
    monkeypatch.setattr("promise_pi.config.load_dotenv", lambda *_: None)
    monkeypatch.setattr("builtins.input", lambda _: "\ufeff/exit")
    with patch("promise_pi.component_02_model.model.ChatOpenAI") as provider:
        yield provider.return_value.bind_tools.return_value.invoke


def test_failure_then_repair_and_retest(invoke, tmp_path, capsys):
    source = tmp_path / "calc.py"
    source.write_text("assert 1 == 2")

    def ask(name, **kwargs):
        return AIMessage(content="", tool_calls=[dict(id=name, name=name, args=kwargs)])

    invoke.side_effect = [
        ask("shell", command="python calc.py"),
        ask("edit", path="calc.py", old_text="1 == 2", new_text="1 == 1"),
        ask("shell", command="python calc.py"),
        AIMessage(content="ok"),
    ]
    assert cli.main() == 0
    messages = invoke.call_args.args[0]
    receipts = [m for m in messages if isinstance(m, ToolMessage)]
    assert [m.status for m in receipts] == ["error", "success", "success"]
    assert "AssertionError" in receipts[0].content
    assert "Exit code: 0" in receipts[-1].content
    assert source.read_text() == "assert 1 == 1"
    out = capsys.readouterr().out
    assert "[model]" not in out and "模型 4 次" in out and "工具失败 1 次" in out
    assert "Shell  python calc.py" in out and "exit 1" in out and "exit 0" in out
    assert "Edit   calc.py" in out and "+1 -1" in out and "+assert 1 == 1" in out
    assert out.count("回答: ok") == 1 and "\x1b" not in out


def test_verbose_only_prints_safe_details(invoke, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path), "-v", "test"])
    invoke.side_effect = [
        AIMessage(content="", tool_calls=[dict(id="x1", name="write",
                                               args={"path": "x", "content": "private-body"})]),
        AIMessage(content="done\x1b[2J"),
    ]
    assert cli.main() == 0
    out = capsys.readouterr().out
    assert "[model] Step 2" in out and "[tool] x1" in out
    assert "private-body" not in out and "\x1b" not in out


def test_redacts_history_prompt_and_answer(invoke, tmp_path, monkeypatch, capsys):
    (tmp_path / "AGENTS.md").write_text("unit-secret-123")
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path), "unit-secret-123"])
    invoke.return_value = AIMessage(content="answer unit-secret-123")
    assert cli.main() == 0
    assert all("unit-secret-123" not in item.content for item in invoke.call_args.args[0])
    assert "answer [REDACTED]" in capsys.readouterr().out


def test_interrupt_stops_dispatch(invoke, capsys):
    def interrupt(_):
        signal.raise_signal(signal.SIGINT)

    invoke.side_effect = interrupt
    assert cli.main() == 130
    assert "中断" in capsys.readouterr().err
    invoke.assert_called_once()


def test_prompt_priority_and_git_boundary(tmp_path):
    project = tmp_path / "repo"
    sub = project / "sub"
    sub.mkdir(parents=True)
    (project / ".git").touch()
    (tmp_path / "AGENTS.md").write_text("outside-repo")
    (project / "PROMISE.md").write_text("project-rules")
    (sub / "AGENTS.md").write_text("ignored-rules")
    (sub / "AGENTS.override.md").write_text("specific-rules")
    prompt = system_prompt(sub, "workspace")
    assert prompt.index("project-rules") < prompt.index("specific-rules")
    assert "outside-repo" not in prompt and "ignored-rules" not in prompt


def test_interactive_input_overlaps_initialization_and_reuses_runtime(invoke, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])
    started, typing = Event(), Event()
    initialize = cli._initialize
    inputs = iter(["  ", "first", "second", "/exit"])

    def slow_start(args, redact):
        assert current_thread() is not main_thread()
        started.set()
        assert typing.wait(timeout=5), "初始化不应阻塞输入"
        return initialize(args, redact)

    def read(prompt):
        assert prompt == "promise> "
        assert current_thread() is main_thread()
        assert started.wait(timeout=5)
        typing.set()
        return next(inputs)

    invoke.side_effect = [AIMessage(content="one"), AIMessage(content="two")]
    monkeypatch.setattr("builtins.input", read)
    with patch.object(cli, "_initialize", side_effect=slow_start) as startup:
        assert cli.main() == 0
    startup.assert_called_once()
    assert invoke.call_count == 2
    assert [m.content for m in invoke.call_args.args[0][1:]] == ["first", "one", "second"]


def test_banner_precedes_first_input_and_only_appears_once(invoke, monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path), "--permission-mode", "full"])
    replies = iter(["", "/help", "/exit"])
    with patch.object(cli.TerminalRenderer, "banner") as banner:
        def read(prompt):
            banner.assert_called_once()
            assert banner.call_args.args[0].permission_mode == "full"
            return next(replies)

        monkeypatch.setattr("builtins.input", read)
        assert cli.main() == 0
        banner.assert_called_once()
    invoke.assert_not_called()


def test_welcome_screen_prints_once_and_keeps_answering(invoke, monkeypatch, tmp_path):
    """模拟真彩 UTF-8 终端：欢迎区只在启动时出现一次，连续输入照常继续。"""
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])
    monkeypatch.setenv("COLUMNS", "120")
    monkeypatch.setenv("COLORTERM", "truecolor")
    monkeypatch.setenv("ANSICON", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("WT_SESSION", raising=False)
    stream = FakeTTY()
    monkeypatch.setattr(sys, "stdout", stream)
    _feed(monkeypatch, "first", "second", "/exit")
    invoke.side_effect = [AIMessage(content="one"), AIMessage(content="two")]
    assert cli.main() == 0
    out = stream.getvalue()
    plain = re.sub(r"\x1b\[[0-9;]*m", "", out)
    assert plain.count("Promise Coding Agent") == 1
    assert sum("▀" in row for row in plain.splitlines()) == 9
    assert "权限 workspace · 超时 30 秒" in plain and "Ctrl+C" in plain and "中断并退出" in plain
    assert plain.index("但授其事，必见功成") < plain.index("/help") < plain.index(tmp_path.name[-12:])
    assert "Give me a task, and I promise to give you a result" in plain
    assert "回答:" not in plain
    assert "done" not in plain
    assert plain.index("但授其事，必见功成") < plain.index("one") < plain.index("two")


def test_help_command_prints_guide_without_model_call(invoke, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])
    _feed(monkeypatch, "/help", "/exit")
    assert cli.main() == 0
    invoke.assert_not_called()
    out = capsys.readouterr().out
    assert out.count("内置命令") == 1
    assert "/help" in out and "/exit" in out and "Ctrl+C" in out
    assert all(mode in out for mode in PERMISSION_MODES)
    assert "glob、grep 限于工作区" in out
    assert "glob、grep 可按当前系统用户权限访问工作区外" in out
    assert f"工作区      {tmp_path.resolve()}" in out
    assert "权限模式    workspace" in out and "命令超时    30 秒" in out
    assert "回答:" not in out and "[model]" not in out and "\x1b" not in out


def test_help_as_first_task_reports_current_settings(invoke, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path),
                                      "--permission-mode", "full", "-v", "/help"])
    _feed(monkeypatch, "/exit")
    assert cli.main() == 0
    invoke.assert_not_called()
    out = capsys.readouterr().out
    assert "内置命令" in out and "权限模式    full" in out and "调试模式    开" in out


def test_help_between_turns_keeps_session_and_history(invoke, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])
    _feed(monkeypatch, "first", "/help", "second", "/exit")
    invoke.side_effect = [AIMessage(content="one"), AIMessage(content="two")]
    assert cli.main() == 0
    assert invoke.call_count == 2
    out = capsys.readouterr().out
    assert out.index("回答: one") < out.index("内置命令") < out.index("回答: two")
    history = " ".join(str(item.content) for item in invoke.call_args.args[0])
    assert "/help" not in history and "first" in history and "second" in history


def test_preload_failure_stops_before_task(invoke, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])
    monkeypatch.setattr("builtins.input", lambda _: "first")
    with patch.object(cli, "_initialize", side_effect=ValueError("private-value")):
        assert cli.main() == 2
    invoke.assert_not_called()
    err = capsys.readouterr().err
    assert "初始化失败" in err and "private-value" not in err


def test_exit_at_first_prompt_never_calls_model(invoke, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])
    assert cli.main() == 0
    invoke.assert_not_called()
