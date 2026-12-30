"""按请求的具体类型查找唯一处理器。"""

from collections.abc import Callable
from typing import Any, TypeVar

T = TypeVar("T")


class ComponentRegistry:
    def __init__(self):
        self._handlers: dict[type, Callable[[Any], object]] = {}

    def register(self, request_type: type[T], handler: Callable[[T], object]) -> None:
        if not isinstance(request_type, type) or not callable(handler):
            raise TypeError("注册需要请求类型和可调用的处理器")
        if request_type in self._handlers:
            raise ValueError(f"请求类型已注册：{request_type.__name__}")
        self._handlers[request_type] = handler

    def dispatch(self, request: object) -> object:
        handler = self._handlers.get(type(request))
        if handler is None:
            raise LookupError(f"未注册的请求类型：{type(request).__name__}")
        return handler(request)
