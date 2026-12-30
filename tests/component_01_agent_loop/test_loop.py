import pytest

from promise_pi.component_01_agent_loop import AgentLoop
from promise_pi.core.messages import (
    AssistantMessage, ModelRequest, ModelResponse, ToolCall, ToolRequest,
    ToolResult, TurnCompleted, UserInput, UserMessage,
)


def finish(turn, response):
    with pytest.raises(StopIteration) as done:
        turn.send(response)
    return done.value.value


def test_direct_answer_and_new_turn_share_history():
    loop = AgentLoop("system")
    turn = loop.run(UserInput("hello"))
    assert next(turn).step == 1
    assert finish(turn, ModelResponse("world")) == TurnCompleted(answer="world")
    request = next(loop.run(UserInput("again")))
    assert request.step == 1
    assert request.history[1:] == (UserMessage("hello"), AssistantMessage("world"), UserMessage("again"))


def test_batch_waits_for_both_receipts_even_on_error():
    turn = AgentLoop("system").run(UserInput("find"))
    next(turn)
    calls = (ToolCall("c1", "glob", {"pattern": "*"}), ToolCall("c2", "grep", {"pattern": "add"}))
    first = turn.send(ModelResponse(calls=calls))
    assert first == ToolRequest(calls[0])
    first.call.args.clear()  # 工具拿到的是副本
    a = ToolResult("c1", "glob", "success", "calc.py")
    b = ToolResult("c2", "grep", "error", "missing")
    assert turn.send(a) == ToolRequest(calls[1])
    second = turn.send(b)
    assert second.step == 2
    assert second.history[-3:] == (AssistantMessage("", calls), a, b)


@pytest.mark.parametrize("bad", [ToolCall("a", "read", {}), ToolCall("", "read", {}),
                                 ToolCall("b", " ", {}), ToolCall("b", "edit", None)])
def test_invalid_second_call_stops_before_any_dispatch(bad):
    turn = AgentLoop("system").run(UserInput("edit"))
    next(turn)
    assert finish(turn, ModelResponse(calls=(ToolCall("a", "edit", {}), bad))).error


def test_mismatched_result_never_publishes_half_a_batch():
    loop = AgentLoop("system")
    turn = loop.run(UserInput("read"))
    next(turn)
    turn.send(ModelResponse(calls=(ToolCall("a", "read", {}),)))
    assert finish(turn, ToolResult("b", "read", "success", "wrong")).error
    assert not any(isinstance(i, AssistantMessage) for i in next(loop.run(UserInput("next"))).history)


def test_ninth_request_after_eight_batches():
    turn = AgentLoop("system").run(UserInput("long"))
    request = next(turn)
    for number in range(1, 9):
        assert request.step == number
        call = ToolCall(str(number), "read", {})
        assert turn.send(ModelResponse(calls=(call,))) == ToolRequest(call)
        request = turn.send(ToolResult(call.call_id, call.name, "success", "ok"))
    assert isinstance(request, ModelRequest) and request.step == 9
    assert finish(turn, ModelResponse("done")).answer == "done"
