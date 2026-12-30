"""第四个组件只使用 Core 的公开接口，不需要改动正式 Loop 和 Runtime。"""

from dataclasses import dataclass

from promise_pi.core import ComponentRegistry, Runtime
from promise_pi.core.messages import TurnCompleted, UserInput


@dataclass(frozen=True)
class CalculateRequest:
    a: int
    b: int


@dataclass(frozen=True)
class CalculateResponse:
    result: int


class Calculator:
    def handle(self, request: CalculateRequest) -> CalculateResponse:
        return CalculateResponse(request.a + request.b)


class CalculationLoop:
    def run(self, user):
        a, b = map(int, user.text.split())
        response = yield CalculateRequest(a, b)
        return TurnCompleted(answer=str(response.result))


def test_new_request_round_trip():
    registry = ComponentRegistry()
    registry.register(CalculateRequest, Calculator().handle)
    progress = []
    runtime = Runtime(CalculationLoop(), registry)
    result = runtime.run(UserInput("2 3"), progress.append)
    assert progress == [CalculateRequest(2, 3), CalculateResponse(5)]
    assert result == TurnCompleted(answer="5")
