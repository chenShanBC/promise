import pytest

from promise_pi.core import ComponentRegistry, Runtime
from promise_pi.core.messages import TurnCompleted, UserInput


class EchoLoop:
    def run(self, user):
        if not user.text:
            return TurnCompleted(answer="empty")
        result = yield user.text
        return TurnCompleted(answer=result)


def test_turn_can_finish_without_request():
    progress = []
    runtime = Runtime(EchoLoop(), ComponentRegistry())
    assert runtime.run(UserInput(""), progress.append) == TurnCompleted(answer="empty")
    assert not progress


def test_handler_stop_iteration_is_not_turn_completion():
    registry = ComponentRegistry()

    def fail(request):
        raise StopIteration("handler failed")

    registry.register(str, fail)
    with pytest.raises(StopIteration, match="handler failed"):
        Runtime(EchoLoop(), registry).run(UserInput("hello"), lambda _: None)
