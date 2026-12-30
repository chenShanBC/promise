"""接收一条消息，返回下一条。Loop 不调用模型或工具。"""

from copy import deepcopy

from ..core.messages import (
    AssistantMessage, ModelRequest, ModelResponse, SystemMessage, ToolRequest,
    ToolResult, TurnCompleted, UserInput, UserMessage,
)
from .state import Session, Step, Turn


class AgentLoop:
    def __init__(self, prompt: str):
        self._session = Session([SystemMessage(prompt)])

    def run(self, user: UserInput):
        """一个生成器处理一个 Turn。yield 发出请求，send 收到回执。"""
        turn = Turn()
        history = self._session.history
        history.append(UserMessage(user.text))
        while True:
            step = turn.step
            reply = yield ModelRequest(step.number, deepcopy(tuple(history)))
            if not isinstance(reply, ModelResponse):
                return TurnCompleted(error="期待模型响应")
            if reply.error:
                return TurnCompleted(error=reply.error)
            if not reply.calls:
                if not reply.text.strip():
                    return TurnCompleted(error="模型回复为空")
                history.append(AssistantMessage(reply.text))
                return TurnCompleted(answer=reply.text)

            # 派发前检查整批调用，防止第一项已写文件才发现后面的 ID 无效。
            step.calls = deepcopy(reply.calls)
            ids = set()
            for call in step.calls:
                if (not isinstance(call.call_id, str) or not call.call_id.strip()
                        or call.call_id in ids or not isinstance(call.name, str)
                        or not call.name.strip() or not isinstance(call.args, dict)):
                    return TurnCompleted(error="工具调用不完整或 ID 重复")
                ids.add(call.call_id)

            while call := step.pending:
                result = yield ToolRequest(deepcopy(call))
                if (not isinstance(result, ToolResult) or result.call_id != call.call_id
                        or result.name != call.name):
                    return TurnCompleted(error="回执与当前调用不匹配，请核对已执行操作")
                step.results.append(result)

            # 只发布配对完整的批次。失败回执也交给模型，由它决定是否修复。
            history.extend([AssistantMessage(reply.text, step.calls), *step.results])
            turn.step = Step(step.number + 1)
