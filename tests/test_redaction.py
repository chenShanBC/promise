"""Verify that credentials are masked at the session boundaries."""

import sys

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from promise_pi import cli
from promise_pi.agent import run_task
from promise_pi.redaction import REDACTED, SecretRedactor
from promise_pi.tools import create_tools


def test_session_redacts_input_tool_calls_results_and_terminal_output(monkeypatch, capsys):
    known = "fixture-from-parent-environment"
    monkeypatch.setenv("LLM_API_KEY", known)
    observed = []
    history = []

    class FakeModel:
        def invoke(self, messages):
            observed.extend(messages)
            if isinstance(messages[-1], ToolMessage):
                return AIMessage(content=f"{known} and Authorization: Bearer fixture-reply-token")
            return AIMessage(content="", tool_calls=[{
                "name": "read", "args": {"path": known}, "id": "read-1",
            }])

    class FakeTool:
        def invoke(self, args):
            assert args["path"] == known
            raise ValueError(f"detail {known}, PASSWORD=fixture-result-password")

    assert run_task(FakeModel(), {"read": FakeTool()}, history, f"check {known}", 2) == 0
    assert history[0].content == f"check {REDACTED}"
    assert history[1].tool_calls[0]["args"]["path"] == REDACTED
    assert history[2].tool_call_id == "read-1"
    assert history[2].content == f"ValueError: detail {REDACTED}, PASSWORD={REDACTED}"
    assert history[3].content == f"{REDACTED} and Authorization: Bearer {REDACTED}"
    for visible in (repr(observed), repr(history), capsys.readouterr().out):
        assert known not in visible
        assert "fixture-result-password" not in visible
        assert "fixture-reply-token" not in visible


def test_cli_keeps_model_configuration_errors_out_of_terminal_logs(tmp_path, monkeypatch, capsys):
    secret = "fixture-from-invalid-configuration"

    def reject_config(**kwargs):
        raise ValueError(kwargs["api_key"])

    monkeypatch.setenv("LLM_API_KEY", secret)
    monkeypatch.setenv("LLM_MODEL", "offline-test")
    monkeypatch.setattr(cli, "load_dotenv", lambda *_: None)
    monkeypatch.setattr(cli, "ChatOpenAI", reject_config)
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(tmp_path)])

    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 2
    terminal = capsys.readouterr().err
    assert "无法初始化模型配置（ValueError）" in terminal
    assert secret not in terminal


def test_redactor_masks_named_fields_and_private_key_blocks():
    redact = SecretRedactor()
    text = ('{"client_secret": "fake value"}\n'
            '-----BEGIN PRIVATE KEY-----\nfixture\n-----END PRIVATE KEY-----')
    assert redact.text(text) == f'{{"client_secret": "{REDACTED}"}}\n{REDACTED}'


def test_file_tool_redacts_before_truncating_output(tmp_path, monkeypatch):
    secret = "fixture-secret-crossing-the-output-cutoff"
    monkeypatch.setenv("LLM_API_KEY", secret)
    (tmp_path / "long.txt").write_text("a" * 3985 + secret + "b" * 5000, encoding="utf-8")
    read = next(tool for tool in create_tools(tmp_path) if tool.name == "read")

    result = read.invoke({"path": "long.txt"})
    assert "output truncated" in result
    assert "fixture" not in result
