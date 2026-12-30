"""在应用启动时装配具体组件，运行期间复用同一组实例。"""

from ..component_01_agent_loop import AgentLoop
from ..component_02_model import ModelAdapter
from ..component_03_tools import ToolRegistry, create_tools
from ..utils.redaction import SecretRedactor
from .component import Component
from .messages import ModelRequest, ModelResponse, ToolRequest, ToolResult
from .registry import ComponentRegistry
from .runtime import Runtime


def assemble(
    loop: AgentLoop,
    model: Component[ModelRequest, ModelResponse],
    tools: Component[ToolRequest, ToolResult],
    *, redact=None,
) -> Runtime:
    registry = ComponentRegistry()
    registry.register(ModelRequest, model.handle)
    registry.register(ToolRequest, tools.handle)
    return Runtime(loop, registry, redact=redact)


def bootstrap(args, prompt: str, settings: dict, redact: SecretRedactor) -> Runtime:
    tools = create_tools(args.cwd, command_timeout=args.command_timeout,
                         permission_mode=args.permission_mode, redact=redact.text)
    tool_registry = ToolRegistry(tools, redact.text)
    model = ModelAdapter(tool_registry.definitions(), redact, **settings)
    loop = AgentLoop(redact.text(prompt))
    return assemble(loop, model, tool_registry, redact=redact.text)
