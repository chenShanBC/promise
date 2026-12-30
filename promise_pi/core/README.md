# Component 00 —— Core

## 1. 组件职责

让流程驱动方通过统一的请求类型找到处理器，并接收一次同步响应。应用启动时装配一次，后续各个 Turn 复用同一组组件。

## 2. 组件边界

[Bootstrap](bootstrap.py) 了解具体实现。[Runtime](runtime.py) 驱动生成器、投递消息并通知客户端。Loop 负责决定何时发出请求。业务组件可以直接导入公共消息，无需导入 Bootstrap、模型 SDK 或其他组件。

## 3. 核心对象

| 源码 | 阅读重点 |
| --- | --- |
| [component.py](component.py) | `Component[Request, Response]` 通过 Protocol 描述 `handle` 的参数和返回类型。实现方无需继承基类 |
| [registry.py](registry.py) | `register` 将请求类绑定到可调用对象。一个实例的不同方法可以处理不同请求 |
| [bootstrap.py](bootstrap.py) | `bootstrap` 创建真实组件。`assemble` 接收已构造的组件并注册，也能传入测试替身 |
| [events.py](events.py) | 每次任务独立编号、计时并生成事件，[event_data.py](event_data.py) 筛选可展示字段 |
| [runtime.py](runtime.py) | `Runtime.run` 持续将处理器返回值送回当前 Turn |

## 4. 对外消息契约

[公共消息](messages.py) 中的 `UserInput` 和 `TurnCompleted` 代表一次任务的输入和输出。默认注册 `ModelRequest → ModelResponse` 和 `ToolRequest → ToolResult`。各处理器应遵循契约，Protocol 提供静态类型约束。注册表只检查请求类型和处理器是否可调用。

## 5. 内部执行流程

1. CLI 调用 `bootstrap`。交互模式下这一步与首次输入并行，首条任务会等待装配完成。它创建工具注册表，取出工具描述，初始化模型和 Loop，再调用 `assemble` 完成注册。
2. 用户输入交给 Loop。Runtime 第一次 `send(None)` 启动生成器，取得第一条请求。
3. `dispatch` 按请求的实际类型查找处理器，调用一次并返回结果。Runtime 把响应送回生成器。
4. Loop 继续发出请求或返回 `TurnCompleted`。只有生成器推进时的 StopIteration 表示任务结束。

## 6. 与其他组件的交互

模型要求搜索代码时，Core 按 `ToolRequest` 查到 `ToolRegistry.handle`，工具层再按 `grep` 找到搜索工具。Runtime 通过可选的 `on_event` 回调向[客户端](../clients/README.md)发送进度事件。原有第二个参数 `report` 为兼容保留，能看到内部请求、模型历史和回执，仅用于受信任的内部调试。

## 7. 核心不变量

每种具体请求类型只能注册一次。重复注册报 ValueError，未注册类型报 LookupError。子类也要显式注册。发生处理器错误时不重试。一个 Runtime 同步驱动一个 Turn。

## 8. 如何接入一个新组件

[可运行的计算器示例](../../tests/integration/test_component_integration.py) 定义 CalculateRequest、CalculateResponse 和 Calculator。在装配阶段绑定处理器，在流程需要结果时发出请求。

```python
registry = ComponentRegistry()
registry.register(CalculateRequest, Calculator().handle)
runtime = Runtime(CalculationLoop(), registry)
progress = []
result = runtime.run(UserInput("2 3"), progress.append)
assert result.answer == "5"
```

示例用 CalculationLoop 发出新请求。生产组件如需参与主流程，在 `assemble` 中注册并在所需业务位置产生请求。注册本身不会改变原有 Loop 的决策，也不会把组件自动暴露为模型工具。

## 9. 当前范围

V0.1.2 支持启动时装配、进程内同步路由和单客户端同步事件通知。保留 01～09 的原编号。多订阅者、动态插件、跨进程投递、多 Agent 和生命周期管理留待后续需求。

## 10. 测试与验证

在项目根目录执行 `python -m pytest -q tests/core tests/integration`。重点看 [替换处理器与跨 Turn 历史](../../tests/core/test_bootstrap.py) 和 [第四组件往返](../../tests/integration/test_component_integration.py)。全量回归使用 `python -m pytest -q`。
