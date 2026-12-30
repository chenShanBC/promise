"""将公共消息转换成 Chat Completions 消息。模型 SDK 仅在适配器内使用。"""

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage as System, ToolMessage
from langchain_openai import ChatOpenAI

from ..core.messages import (
    AssistantMessage, Item, ModelRequest, ModelResponse, SystemMessage, ToolCall, UserMessage,
)


def _convert(item: Item):
    if isinstance(item, SystemMessage):
        return System(content=item.text)
    if isinstance(item, UserMessage):
        return HumanMessage(content=item.text)
    if isinstance(item, AssistantMessage):
        calls = [dict(id=c.call_id, name=c.name, args=c.args) for c in item.calls]
        return AIMessage(content=item.text, tool_calls=calls)
    return ToolMessage(content=item.output, tool_call_id=item.call_id, name=item.name, status=item.status)


class ModelAdapter:
    def __init__(self, definitions, redact, **settings):
        self._client = ChatOpenAI(**settings, timeout=60, max_retries=0).bind_tools(definitions)
        self._redact = redact

    def handle(self, request: ModelRequest) -> ModelResponse:
        try:
            reply = self._client.invoke([_convert(item) for item in request.history])
        except Exception as exc:
            return ModelResponse(error=f"模型请求失败（{type(exc).__name__}）")
        reason = reply.response_metadata.get("finish_reason")
        if (reply.invalid_tool_calls or reason not in (None, "stop", "tool_calls")
                or (reason == "tool_calls" and not reply.tool_calls)):
            return ModelResponse(error="模型回复不完整或工具调用格式无效")
        calls = tuple(ToolCall(c.get("id"), c.get("name"), c.get("args")) for c in reply.tool_calls)
        if any(self._redact.value(c.args) != c.args or self._redact.text(c.name) != c.name
               for c in calls):
            return ModelResponse(error="工具参数含敏感信息，已停止派发")
        return ModelResponse(self._redact.text(reply.text), calls)
