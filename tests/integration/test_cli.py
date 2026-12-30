import signal
import sys
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from promise_pi.utils import cli
from promise_pi.config import system_prompt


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
    assert "[model] Step 4" in capsys.readouterr().out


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
