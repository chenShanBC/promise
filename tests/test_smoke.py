"""Lock the file-tool and Agent Loop contracts without a live model."""

import sys

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.tools import ToolException

from promise_pi import cli
from promise_pi.agent import run_task
from promise_pi.tools import MAX_OUTPUT, create_tools


@pytest.fixture
def tools(tmp_path):
    return {tool.name: tool for tool in create_tools(tmp_path)}


def test_write_creates_but_does_not_overwrite(tmp_path, tools):
    target = tmp_path / "note.txt"
    assert tools["write"].invoke({"path": target.name, "content": "original"}) == "Created note.txt"
    with pytest.raises(FileExistsError):
        tools["write"].invoke({"path": target.name, "content": "replacement"})
    assert target.read_text(encoding="utf-8") == "original"


def test_edit_replaces_one_match_and_reports_diff(tmp_path, tools):
    target = tmp_path / "note.txt"
    target.write_bytes(b"one\r\noriginal\r\n")

    diff = tools["edit"].invoke({"path": target.name, "old_text": "original", "new_text": "changed\nline"})

    assert "-original\n+changed\n+line" in diff
    assert target.read_bytes() == b"one\r\nchanged\r\nline\r\n"


@pytest.mark.parametrize("old_text", ["missing", "repeat"])
def test_edit_rejects_zero_or_multiple_matches(tmp_path, tools, old_text):
    target = tmp_path / "note.txt"
    original = b"repeat\nrepeat\n"
    target.write_bytes(original)

    with pytest.raises(ToolException, match="恰好匹配一次"):
        tools["edit"].invoke({"path": target.name, "old_text": old_text, "new_text": "changed"})
    assert target.read_bytes() == original


def test_read_truncates_output_but_keeps_both_ends(tmp_path, tools):
    target = tmp_path / "long.txt"
    target.write_text("start-" + "x" * MAX_OUTPUT + "-end", encoding="utf-8")

    output = tools["read"].invoke({"path": target.name})

    assert output.startswith("1: start-")
    assert output.endswith("-end")
    assert "output truncated" in output


def test_run_task_returns_success_and_appends_history(capsys):
    system = SystemMessage(content="Coding assistant")
    history = [system]
    request = HumanMessage(content="Summarize the fixture")
    answer = AIMessage(content="Fixture summarized")

    class FakeModel:
        def invoke(self, messages):
            assert messages == [system, request]
            return answer

    assert run_task(FakeModel(), {}, history, request.content, 1) == 0
    assert history == [system, request, answer]
    assert "Fixture summarized" in capsys.readouterr().out


def test_run_task_returns_failure_on_model_error():
    system = SystemMessage(content="Coding assistant")
    history = [system]

    class OfflineFailure:
        def invoke(self, messages):
            raise RuntimeError("simulated model failure")

    assert run_task(OfflineFailure(), {}, history, "Summarize the fixture", 1) == 1
    assert history == [system]


def test_cli_ignores_utf8_bom_before_exit(monkeypatch, tmp_path):
    delivered = []

    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            delivered.append(messages)
            return AIMessage(content="unexpected model call")

    answers = iter(["\ufeff/exit", "/exit"])
    monkeypatch.setattr(cli, "ChatOpenAI", FakeModel)
    monkeypatch.setattr(cli, "load_dotenv", lambda *_: None)
    monkeypatch.setenv("LLM_API_KEY", "offline-test")
    monkeypatch.setenv("LLM_MODEL", "offline-test")
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])

    assert cli.main() == 0
    assert delivered == []
