"""同步投递。只在这里将三个组件连接起来。"""

from .component_01_agent_loop import AgentLoop
from .component_02_model import ModelAdapter
from .component_03_tools import ToolRegistry, create_tools
from .messages import ModelRequest, ToolRequest, TurnCompleted, UserInput
from .redaction import SecretRedactor


class Runtime:
    def __init__(self, loop, model, tools):
        self._loop = loop
        self._model = model
        self._tools = tools

    def run(self, user: UserInput, report) -> TurnCompleted:
        turn = self._loop.run(user)
        request = next(turn)
        while True:
            report(request)
            if isinstance(request, ModelRequest):
                response = self._model.handle(request)
            elif isinstance(request, ToolRequest):
                response = self._tools.handle(request)
                report(response)
            else:
                raise TypeError(type(request).__name__)
            try:
                request = turn.send(response)
            except StopIteration as done:
                return done.value


def assemble(args, prompt, settings, redact: SecretRedactor):
    tools = create_tools(args.cwd, command_timeout=args.command_timeout,
                         permission_mode=args.permission_mode, redact=redact.text)
    registry = ToolRegistry(tools, redact.text)
    model = ModelAdapter(registry.definitions(), redact, **settings)
    return Runtime(AgentLoop(redact.text(prompt)), model, registry)
