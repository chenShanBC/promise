"""驱动生成器，按请求类型同步投递并送回结果。"""

from collections.abc import Callable

from .messages import TurnCompleted, UserInput
from .registry import ComponentRegistry


class Runtime:
    def __init__(self, loop, registry: ComponentRegistry):
        self._loop = loop
        self._registry = registry

    def run(self, user: UserInput, report: Callable[[object], None]) -> TurnCompleted:
        turn = self._loop.run(user)
        response = None  # 首次 send(None) 相当于 next(turn)。
        while True:
            try:
                request = turn.send(response)
            except StopIteration as done:
                return done.value
            report(request)
            response = self._registry.dispatch(request)
            report(response)
