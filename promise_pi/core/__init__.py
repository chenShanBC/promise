"""组件协作的公共接口。具体组件只在 bootstrap 模块中装配。"""

from .component import Component
from .events import AgentEvent, EventHandler
from .registry import ComponentRegistry
from .runtime import Runtime

__all__ = ["AgentEvent", "EventHandler", "Component", "ComponentRegistry", "Runtime"]
