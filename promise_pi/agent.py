"""执行一条任务，并保留多轮对话历史。"""

from langchain_core.messages import HumanMessage, ToolMessage
from langsmith import tracing_context

from .redaction import SecretRedactor


def run_task(model, tools_map, history, task, max_model_calls, *, redactor=None):
    redactor = redactor or SecretRedactor()
    messages = [HumanMessage(content=redactor.text(task))]
    for turn in range(1, max_model_calls + 1):
        try:
            #invoke返回一个AIMessage
            #数据结构是：
                #     {
                #     "content": "",                 # 这一轮没有返回正文
                #     "type": "ai",
                #     "name": None,
                #     "id": "msg_123",               # 整条 AIMessage 的 ID
                #     "additional_kwargs": {},      # 附加数据
                #     "response_metadata": {},      # 可包含模型名、结束原因等
                #     "tool_calls": [
                #         {
                #             "name": "get_weather",
                #             "args": {"city": "上海"},
                #             "id": "call_123",      # 这一次工具调用的 ID
                #             "type": "tool_call",
                #         }
                #     ],
                #     "invalid_tool_calls": [],     # 解析失败的工具调用，例如参数 JSON 格式错误
                #     "usage_metadata": None,       # 有用量数据时可包含 input_tokens、output_tokens、total_tokens
                #      }
            # 第三方 trace 会在 Promise 有机会脱敏前收到原始模型回包。
            with tracing_context(enabled=False):
                reply = model.invoke(history + messages)
        except Exception as exc:
            print(f"模型请求失败（{type(exc).__name__}）")
            break



        #工具调用相关逻辑
        calls = reply.tool_calls
        ids = [call.get("id") for call in calls]  #拿到所有工具id的集合
        if (
            #模型结束的时候会写入response_metadata，正常答完可以返回 "stop"，请求调用工具时可以返回 "tool_calls"，达到 token 上限时返回 "length"，有内容被过滤时返回 "content_filter"
            reply.response_metadata.get("finish_reason") in {"length", "content_filter"}
            or reply.invalid_tool_calls
            or not all(ids)                 # all() 是 Python 自带的内置函数，all(可迭代对象) 会逐个检查元素的真假。只要遇到一个假值（比如 None、"" 或 0），就立即返回 False
            or len(set(ids)) != len(ids)                
                                            # len(set(ids)) != len(ids) 用来检查 工具调用 ID 有没有重复。
                                            #     - len(ids) 数原列表有几项，重复的也算。
                                            #     - set(ids) 把列表转成集合，相同的 ID 只保留一个。
                                            #     - len(set(ids)) 数有几个不同的 ID。
                                            #     - != 判断两个数量是否不相等。
        ):
            print("模型回复不完整或工具调用格式无效")
            break

        safe_reply = reply.model_copy(update={
            field: redactor.value(getattr(reply, field))
            for field in ("content", "additional_kwargs", "response_metadata", "tool_calls", "id", "name")
        })
        if not calls:
            # extend 追加多条消息，append 追加一条消息
            history.extend([*messages, safe_reply])    #计算 [*messages, reply]。 *messages 会把 messages 里的项逐个取出来，按原顺序放进新列表，再把 reply 放到最后。
            print(f"\n回答: {safe_reply.text}")        #reply.text 提取 content 纯文本
            return 0

        # 最后一轮只收答案。未执行的工具请求不进入历史。
        if turn == max_model_calls:
            print("已达到模型调用上限")
            break

        messages.append(safe_reply)
        for call, safe_call in zip(calls, safe_reply.tool_calls):
                #call的数据结构：
                #      call = {
                #           "name": "get_weather",
                #           "args": {"city": "上海"},
                #           "id"  : "call_123",
                #           "type": "tool_call",
                #       }
            name = call["name"]
            safe_name = safe_call["name"]
            print(f"[tool] {safe_name}", flush=True)         #- f"[tool] {name}" 是 Python 的 f-string。[tool] 是固定文字，{name} 会替换成变量 name 的值。比如 name = "read_file"，就会打印 [tool] read_file。#- flush=True 让 print() 立即把缓冲区里的内容写出去。这样即使下面的工具要跑几秒，你也能先在终端看到程序正在调用哪个工具。
            try:
                with tracing_context(enabled=False):
                    output = tools_map[name].invoke(call["args"])
            except Exception as exc:
                output, status = f"{type(exc).__name__}: {exc}", "error"
            else:
                status = "success"
            # 回执用 ID 配对，模型才能在下一轮看到每个工具的结果。
            messages.append(ToolMessage(
                content=redactor.text(str(output)), name=safe_name,
                tool_call_id=safe_call["id"], status=status,
            ))
            print(f"[tool] {safe_name}: {status}", flush=True)

    # 失败时也保留已完成的工具调用和回执。
    if len(messages) > 1:
        history.extend(messages)
    return 1
