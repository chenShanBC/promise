from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from ..core.messages import ToolRequest, ToolResult
from ..utils.redaction import SecretRedactor

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

DEFAULT_COMMAND_TIMEOUT = 30
PERMISSION_MODES = ("workspace", "full")


def create_tools(
    workspace: Path,
    *,
    command_timeout: int = DEFAULT_COMMAND_TIMEOUT,
    permission_mode: str = "workspace",
    redact: Callable[[str], str] | None = None,
) -> list["BaseTool"]:
    """按所选权限模式创建文件工具，命令从工作区启动。"""
    # CLI 解析参数时只需要默认值，装配工具时再加载 SDK。
    from .files import file_tools
    from .shell import shell_tool

    if permission_mode not in PERMISSION_MODES:
        raise ValueError("权限模式必须为 workspace 或 full")
    if command_timeout < 1:
        raise ValueError("命令超时必须大于 0")
    root = workspace.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("工作区必须是目录")
    redact = redact if redact is not None else SecretRedactor().text
    return [*file_tools(root, permission_mode, redact), shell_tool(root, command_timeout, redact)]


class ToolRegistry:
    def __init__(self, tools, redact):
        self._tools = {tool.name: tool for tool in tools}
        self._redact = redact

    def definitions(self):
        from langchain_core.utils.function_calling import convert_to_openai_tool

        return [convert_to_openai_tool(tool) for tool in self._tools.values()]

    def handle(self, request: ToolRequest) -> ToolResult:
        from .files import _limit_output

        call = request.call
        try:
            output = self._tools[call.name].invoke(call.args)
        except Exception as exc:
            output = f"{type(exc).__name__}: {exc}"
            status = "error"
        else:
            status = "success"
        return ToolResult(call.call_id, call.name, status, _limit_output(self._redact(str(output))))
