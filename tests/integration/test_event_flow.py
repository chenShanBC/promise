"""独立的 JSON 客户端。无需导入 CLI 或改动 Runtime。"""

import json
import os
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from promise_pi.component_01_agent_loop import AgentLoop
from promise_pi.component_03_tools import ToolRegistry, create_tools, search
from promise_pi.core.bootstrap import assemble
from promise_pi.core.messages import ModelResponse, ToolCall, ToolResult, UserInput
from promise_pi.utils.redaction import SecretRedactor


def run_calls(root, *calls):
    redact = SecretRedactor()
    tools = ToolRegistry(create_tools(root, redact=redact.text), redact.text)
    model = Mock()
    model.handle.side_effect = [ModelResponse(calls=calls), ModelResponse(text="done")]
    runtime = assemble(AgentLoop("hidden system"), model, tools)
    records = []

    def client(event):
        records.append(json.loads(json.dumps(event.to_dict(), allow_nan=False)))
        if event.type == "tool.started":
            event.data["arguments"]["path"] = "tampered"

    assert runtime.run(UserInput("hidden user"), on_event=client).answer == "done"
    history = model.handle.call_args.args[0].history
    receipts = [item for item in history if isinstance(item, ToolResult)]
    assert len(receipts) == len(calls) and all(item.metadata is None for item in receipts)
    assert "hidden" not in str(records)
    assert [r["sequence"] for r in records] == list(range(1, len(records) + 1))
    assert len({r["run_id"] for r in records}) == 1
    assert [r["type"] for r in records] == [
        "run.started", "model.started", "model.completed",
        *["tool.started", "tool.completed"] * len(calls),
        "model.started", "model.completed", "run.completed",
    ]
    for i, call in enumerate(calls):
        start, end = records[3 + i * 2:5 + i * 2]
        assert start["data"]["call_id"] == end["data"]["call_id"] == call.call_id
        assert end["data"]["duration_ms"] >= 0
    return records


def test_second_client_seven_tools(tmp_path, monkeypatch):
    def failed_test(*args, stdout, **kwargs):
        os.write(stdout, b"private log\n1 failed, 32 passed")
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(subprocess, "run", failed_test)
    records = run_calls(tmp_path,
        ToolCall("1", "write", dict(path="calc.py", content="one\ntwo\n")),
        ToolCall("2", "list_dir", {}), ToolCall("3", "glob", dict(pattern="**/*.py")),
        ToolCall("4", "grep", dict(pattern="two")),
        ToolCall("5", "read", dict(path="calc.py", start_line=2)),
        ToolCall("6", "edit", dict(path="calc.py", old_text="two", new_text="three\nfour")),
        ToolCall("7", "shell", dict(command="python -m pytest -q")),
    )
    assert records[3]["data"]["arguments"] == {"path": "calc.py"}
    assert "private log" not in str(records)
    stats = {r["data"]["tool"]: r["data"]["result"] for r in records if r["type"] == "tool.completed"}
    assert stats["write"]["lines_written"] == 2
    assert stats["list_dir"]["entry_count"] == stats["glob"]["file_count"] == stats["grep"]["match_count"] == 1
    assert stats["read"]["start_line"] == stats["read"]["end_line"] == 2
    assert stats["read"]["lines_read"] == 1
    assert stats["edit"]["added_lines"] == 2 and stats["edit"]["removed_lines"] == 1
    assert "+three" in stats["edit"]["diff_preview"]
    assert stats["shell"]["exit_code"] == 1 and stats["shell"]["passed"] == 32
    assert records[-1]["data"]["tool_errors"] == 1


def test_search_limits_empty_range_and_redaction(tmp_path, monkeypatch):
    monkeypatch.setattr(search, "MAX_GLOB_RESULTS", 1)
    monkeypatch.setenv("LLM_API_KEY", "known-marker")
    (tmp_path / "a").write_text("password=sentinel\nknown-marker\noriginal\n")
    (tmp_path / "b").write_text("unrelated raw file")
    records = run_calls(tmp_path,
        ToolCall("1", "glob", {"pattern": "*"}),
        ToolCall("2", "read", {"path": "b", "start_line": 2}),
        ToolCall("3", "edit", dict(path="a", old_text="original", new_text="x\x1b[2J\n" * 30)),
        ToolCall("4", "unknown", dict(data="opaque")),
    )
    assert records[4]["data"]["result"]["incomplete"]
    assert records[6]["data"]["result"]["lines_read"] == 0
    diff = records[8]["data"]["result"]
    assert diff["truncated"] and len(diff["diff_preview"].splitlines()) == 12
    assert records[9]["data"]["arguments"] == {}
    for marker in ("sentinel", "known-marker", "opaque", "unrelated raw file", "\x1b"):
        assert marker not in str(records) and marker not in diff["diff_preview"]


def test_shell_timeout_does_not_end_the_task(tmp_path, monkeypatch):
    def expire(*args, **kwargs):
        raise subprocess.TimeoutExpired("sensitive", 1)

    monkeypatch.setattr(subprocess, "run", expire)
    records = run_calls(tmp_path, ToolCall("t", "shell", {"command": "curl --token sensitive"}))
    assert "sensitive" not in str(records)
    assert records[4]["data"]["result"]["timed_out"] is True
    assert records[4]["data"]["status"] == "error"


@pytest.mark.parametrize("exception", [False, True])
def test_failed_model_is_paired_and_no_error_payload_leaks(exception):
    model = Mock()
    model.handle.side_effect = [ValueError("private") if exception else ModelResponse(error="private")]
    runtime = assemble(AgentLoop("system"), model, Mock())
    events = []
    if exception:
        with pytest.raises(ValueError):
            runtime.run(UserInput("a"), on_event=events.append)
    else:
        assert runtime.run(UserInput("a"), on_event=events.append).error == "private"
    assert [e.type for e in events] == ["run.started", "model.started", "model.completed", "run.failed"]
    assert events[2].data["status"] == "error" and "private" not in str(events)
    model.handle.assert_called_once()
