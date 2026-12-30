"""每个 Turn 独立计数。客户端只收到安全事件，不参与消息路由。"""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from time import perf_counter
from uuid import uuid4

from .event_data import tool_info, tool_result
from .messages import ModelRequest, ModelResponse, ToolRequest, ToolResult


@dataclass(frozen=True)
class AgentEvent:
    type: str
    run_id: str
    sequence: int
    timestamp: str
    data: dict

    def to_dict(self) -> dict:
        return asdict(self)


EventHandler = Callable[[AgentEvent], None]


def _elapsed(start):
    return round((perf_counter() - start) * 1000)


class RunEvents:
    def __init__(self, handler: EventHandler, redact):
        self.handler = handler
        self.redact = redact
        self.run_id = uuid4().hex
        self.sequence = self.models = self.tools = self.errors = 0
        self.started = perf_counter()

    def emit(self, kind, **data):
        self.sequence += 1
        event = AgentEvent(kind, self.run_id, self.sequence, datetime.now(UTC).isoformat(), data)
        self.handler(event)

    def dispatch(self, request, dispatch):
        if isinstance(request, ToolRequest):
            self.tools += 1
            kind, info = "tool", tool_info(request.call, self.redact)
        elif isinstance(request, ModelRequest):
            self.models += 1
            kind, info = "model", {"step": request.step}
        else:
            return dispatch(request)

        # 两次通知分别构造数据，客户端修改收到的事件不会影响内部请求。
        self.emit(kind + ".started", **info)
        start = perf_counter()
        response = None
        try:
            response = dispatch(request)
            return response
        finally:
            duration_ms = _elapsed(start)
            if kind == "model":
                ok = isinstance(response, ModelResponse) and not response.error
            else:
                paired = (isinstance(response, ToolResult) and response.call_id == request.call.call_id
                          and response.name == request.call.name)
                ok = paired and response.status == "success"
                self.errors += int(not ok)
                stats = (response.metadata or {}) if paired else {}
                info.pop("arguments")
                info["result"] = tool_result(info["tool"], stats, not ok, self.redact)
            self.emit(kind + ".completed", **info, status="success" if ok else "error",
                      duration_ms=duration_ms)

    def finish(self, result=None):
        failed = result is None or bool(result.error)
        self.emit("run.failed" if failed else "run.completed", duration_ms=_elapsed(self.started),
                  model_calls=self.models, tool_calls=self.tools, tool_errors=self.errors)
