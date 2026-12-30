from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage

from promise_pi.component_02_model import ModelAdapter
from promise_pi.core.messages import ModelRequest, ToolCall, UserMessage
from promise_pi.utils.redaction import SecretRedactor


@pytest.fixture
def model():
    with patch("promise_pi.component_02_model.model.ChatOpenAI") as provider:
        adapter = ModelAdapter([], SecretRedactor())
        assert provider.call_args.kwargs["max_retries"] == 0
        yield adapter, provider.return_value.bind_tools.return_value.invoke


def test_tool_call_translation(model):
    adapter, invoke = model
    invoke.return_value = AIMessage(content="", tool_calls=[dict(name="read", id="a", args={"path": "a.py"})])
    result = adapter.handle(ModelRequest(1, (UserMessage("read"),)))
    assert result.calls == (ToolCall("a", "read", {"path": "a.py"}),)


@pytest.mark.parametrize("response", [
    AIMessage(content="cut", response_metadata={"finish_reason": "length"}),
    AIMessage(content="", response_metadata={"finish_reason": "tool_calls"}),
    AIMessage(content="", invalid_tool_calls=[dict(id="a", name="edit", args="{")]),
    AIMessage(content="", tool_calls=[dict(id="b", name="write", args={"password": "test"})]),
])
def test_no_partial_dispatch(model, response):
    adapter, invoke = model
    invoke.return_value = response
    result = adapter.handle(ModelRequest(1, ()))
    assert result.error and not result.calls


def test_no_retry_or_exception_leak(model):
    adapter, invoke = model
    invoke.side_effect = RuntimeError("sensitive")
    result = adapter.handle(ModelRequest(1, ()))
    assert result.error and "sensitive" not in result.error
    invoke.assert_called_once()
