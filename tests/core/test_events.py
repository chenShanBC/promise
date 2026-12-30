from types import SimpleNamespace

import pytest

from promise_pi.core import ComponentRegistry, Runtime
from promise_pi.core.event_data import tool_info
from promise_pi.core.messages import ModelRequest, ModelResponse, ToolCall, TurnCompleted, UserInput
from promise_pi.utils.redaction import SecretRedactor


def test_headless_and_fresh_run_ids():
    def run(user):
        reply = yield ModelRequest(1, ())
        return TurnCompleted(answer=reply.text)

    registry = ComponentRegistry()
    registry.register(ModelRequest, lambda request: ModelResponse(text="ok"))
    runtime = Runtime(SimpleNamespace(run=run), registry)
    assert runtime.run(UserInput("test")).answer == "ok"
    events = []
    for _ in range(2):
        runtime.run(UserInput("test"), on_event=events.append)
    assert events[0].run_id != events[4].run_id
    assert events[0].sequence == events[4].sequence == 1


@pytest.mark.parametrize("command", ["curl -u abc:private", "git status && echo private",
                                     "python x.py --password private", "pytest\nprivate"])
def test_sensitive_commands(command):
    call = ToolCall("id\r\x1b\n", "shell", {"command": command, "other": "private"})
    data = tool_info(call, SecretRedactor().text)
    assert "private" not in str(data) and data["call_id"].strip() == "id"
