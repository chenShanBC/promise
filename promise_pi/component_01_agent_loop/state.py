"""一个 Session 包含多个 Turn，每次模型请求开启一个 Step。"""

from dataclasses import dataclass, field

from ..core.messages import Item, ToolCall, ToolResult


@dataclass
class Session:
    history: list[Item]


@dataclass
class Step:
    number: int
    calls: tuple[ToolCall, ...] = ()
    results: list[ToolResult] = field(default_factory=list)

    @property
    def pending(self) -> ToolCall | None:
        if len(self.results) < len(self.calls):
            return self.calls[len(self.results)]
        return None


@dataclass
class Turn:
    step: Step = field(default_factory=lambda: Step(1))
