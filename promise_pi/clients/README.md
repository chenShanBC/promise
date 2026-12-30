# 接入 Promise 客户端

[CLI](cli/README.md) 和其他客户端共用同一个 Runtime。`run` 接收用户输入，`on_event` 同步接收进度，最终回答和错误从 `TurnCompleted` 读取一次。省略回调即可无界面运行。

## 最小 JSON 客户端

将已装配好的 Runtime 传入下面的函数即可。完整的离线示例见[第二客户端测试](../../tests/integration/test_event_flow.py)。

```python
import json
from promise_pi.core import AgentEvent
from promise_pi.core.messages import UserInput
from promise_pi.utils.redaction import SecretRedactor


def submit(runtime, task):
    def receive(event: AgentEvent):
        print(json.dumps(event.to_dict(), ensure_ascii=False), flush=True)

    return runtime.run(UserInput(SecretRedactor().text(task)), on_event=receive)
```

## 事件顺序

每条事件含 `type`、`run_id`、`sequence`、UTC 时间 `timestamp` 和 `data`。每个任务的序号从 1 开始，耗时使用单调时钟，单位为毫秒。

| 事件 | 客户端处理 |
| --- | --- |
| run.started | 开始一轮任务，重置状态 |
| model.started / model.completed | 按 step 更新模型状态，结束时读取 status 和 duration_ms |
| tool.started | 按 call_id 记录 tool 和 arguments 中的安全目标 |
| tool.completed | 用 call_id 配对，取 status、duration_ms 和 result，移除待处理项 |
| run.completed / run.failed | 展示 model_calls、tool_calls、tool_errors 和 duration_ms，结束本轮 |

工具失败后模型仍可继续执行。模型返回错误时任务以 run.failed 结束。组件抛出的异常会在收尾后继续向调用方传播。回调与执行共用线程，应尽快返回并自行处理输出异常。回调接收筛选后的字段，仍可能含路径和代码片段，请按项目权限处理。

后续桌面应用可以在进程边界序列化这些事件，独立渲染工具卡片。跨进程通信、授权及取消指令留待相应迭代。
