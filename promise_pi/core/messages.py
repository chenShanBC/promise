"""组件只交换数据。Item 是模型可见的历史，控制消息不进入历史。"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ToolCall:
    call_id: str
    name: str
    args: dict


@dataclass(frozen=True)
class SystemMessage:
    text: str


@dataclass(frozen=True)
class UserMessage:
    text: str


@dataclass(frozen=True)
class AssistantMessage:
    text: str
    calls: tuple[ToolCall, ...] = ()


@dataclass(frozen=True)
class ToolResult:
    call_id: str
    name: str
    status: Literal["success", "error"]
    output: str
    metadata: dict | None = None  # 仅用于生成事件，投递给 Loop 前移除。


Item = SystemMessage | UserMessage | AssistantMessage | ToolResult


@dataclass(frozen=True)
class UserInput:
    text: str


@dataclass(frozen=True)
class ModelRequest:
    step: int
    history: tuple[Item, ...]


@dataclass(frozen=True)
class ModelResponse:
    text: str = ""
    calls: tuple[ToolCall, ...] = ()
    error: str = ""


@dataclass(frozen=True)
class ToolRequest:
    call: ToolCall


@dataclass(frozen=True)
class TurnCompleted:
    answer: str = ""
    error: str = ""
