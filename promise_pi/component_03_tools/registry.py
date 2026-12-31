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
    tools = [*file_tools(root, permission_mode, redact), shell_tool(root, command_timeout, redact)]
    for tool in tools:
        schema = tool.args_schema
        schema.model_config.update(extra="forbid", hide_input_in_errors=True)
        schema.model_rebuild(force=True)
    return tools


class ToolRegistry:
    def __init__(self, tools, redact):
        self._tools = {tool.name: tool for tool in tools}
        self._redact = redact

    def definitions(self):
        from langchain_core.utils.function_calling import convert_to_openai_tool

        return [convert_to_openai_tool(tool) for tool in self._tools.values()]

    def handle(self, request: ToolRequest) -> ToolResult:
        from pydantic import ValidationError
        from .files import MAX_OUTPUT, _limit_output
        from .shell import ShellFailure

        call = request.call
        try:
            tool = self._tools[call.name]
            # 通过 ToolCall 取出内容和 artifact。直接 invoke(args) 仍只返回文本。
            message = tool.invoke({"type": "tool_call", "name": call.name,
                                   "id": call.call_id, "args": call.args})
            output, stats = message.content, message.artifact or {}
        except Exception as exc:
            kind = "ToolException" if isinstance(exc, ShellFailure) else type(exc).__name__
            output = f"{kind}: {exc}"
            stats = {"error_kind": type(exc).__name__}
            if isinstance(exc, ValidationError):
                fields = ", ".join(tool.args_schema.model_fields)
                output = f"工具参数无效，允许参数 {fields}。{exc}"
            if isinstance(exc, ShellFailure):
                stats.update(exc.stats)
            status = "error"
        else:
            status = "success"
        text = self._redact(str(output))
        if len(text) > MAX_OUTPUT:
            stats["truncated"] = True
        return ToolResult(call.call_id, call.name, status, _limit_output(text), stats)
