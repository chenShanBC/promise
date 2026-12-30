# Component 02 —— 模型接入

## 1. 组件职责

将模型可见的历史交给一个支持工具调用的 Chat Completions 服务，返回统一的响应。

## 2. 组件边界

模型适配器拥有 SDK 客户端。它接收工具说明，不能执行工具。

## 3. 核心对象

`ModelAdapter` 在初始化时绑定工具。`_convert` 将四类历史记录转换成 SDK 消息。

## 4. 对外消息契约

输入 ModelRequest，输出 ModelResponse。正文与 calls 可以同时存在，error 表示本轮不可继续。

## 5. 内部执行流程

在 `model.py` 查看 handle。先转换历史，再请求模型，检查结束原因、解析失败的调用及敏感参数，最后提取正文和调用列表。

## 6. 与其他组件的交互

[Bootstrap](../core/bootstrap.py) 在启动时把工具说明交给 ModelAdapter，并将 `ModelRequest` 绑定到 `model.handle`。返回的 ToolCall 只带 ID、工具名和参数。Loop 负责检查整批的配对条件。

## 7. 核心不变量

每次请求只调用一次 SDK，禁用自动重试。响应被截断或存在无法解析的调用时，不发出可执行调用。

## 8. 当前已实现能力

单提供商、同步非流式、60 秒请求超时。请求失败只显示异常类型。

## 9. 对应成熟度节点

M1 单提供商和 2.3 的完整响应校验。暂缓流式拼装、计费及多提供商。

## 10. 测试与验证

离线替换 SDK，检查工具转换、截断、敏感参数及请求失败时的调用次数。

从仓库根目录运行 `python -m pytest -q tests/component_02_model/`。
