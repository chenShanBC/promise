"""请求处理组件的结构化接口。实现方无需继承具体基类。"""

from typing import Protocol, TypeVar

Request = TypeVar("Request", contravariant=True)
Response = TypeVar("Response", covariant=True)


class Component(Protocol[Request, Response]):
    def handle(self, request: Request) -> Response: ...
