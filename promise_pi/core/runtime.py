"""驱动生成器，按请求类型同步投递并送回结果。"""

from collections.abc import Callable
from dataclasses import replace

from ..utils.redaction import SecretRedactor
from .events import EventHandler, RunEvents
from .messages import ToolResult, TurnCompleted, UserInput
from .registry import ComponentRegistry


class Runtime:
    def __init__(self, loop, registry: ComponentRegistry, *, redact=None):
        self._loop = loop
        self._registry = registry
        self._redact = redact or SecretRedactor().text

    def run(self, user: UserInput, report: Callable[[object], None] | None = None, *,
            on_event: EventHandler | None = None) -> TurnCompleted:
        """report 是旧的内部消息探针。客户端只使用 on_event 和返回值。"""
        events = RunEvents(on_event, self._redact) if on_event is not None else None
        if events:
            events.emit("run.started")
        result = None
        try:
            result = self._drive(user, report, events)
            return result
        finally:
            if events:
                events.finish(result)

    def _drive(self, user, report, events):
        turn = self._loop.run(user)
        response = None  # 首次 send(None) 相当于 next(turn)。
        while True:
            try:
                request = turn.send(response)
            except StopIteration as done:
                return done.value
            if report:
                report(request)
            dispatch = self._registry.dispatch
            response = events.dispatch(request, dispatch) if events else dispatch(request)
            if isinstance(response, ToolResult) and response.metadata is not None:
                response = replace(response, metadata=None)
            if report:
                report(response)
