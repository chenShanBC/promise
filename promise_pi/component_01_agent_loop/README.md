# Component 01 —— Agent Loop

## 1. 组件职责

从一条用户输入开始，决定接下来请求模型、派发哪个工具，或结束本次任务。

## 2. 组件边界

只依赖公共消息和标准库。会话保存在内存中，关闭程序即结束。

## 3. 核心对象

`Session.history` 保存可见的 Item。每次 `run` 创建一个 Turn，每轮模型请求创建一个 Step。Step 保存本批调用和已收到的回执，`pending` 指向下一项。

## 4. 对外消息契约

`run(UserInput)` 返回生成器。`next(turn)` 取第一条 ModelRequest。用 `turn.send(response)` 送回 ModelResponse 或 ToolResult。结束时 Runtime 从 StopIteration.value 取 TurnCompleted。

## 5. 内部执行流程

读 `loop.py` 的 `while True`。有正文且无调用时完成。存在调用时先校验整批，再逐个 yield ToolRequest。收齐回执后，助手消息与回执一起写入历史，Step 编号加一。

## 6. 与其他组件的交互

假设模型让 glob(c1) 和 grep(c2) 查找代码。收到 c1 后，Loop 只发出 c2。c2 完成后，下一次模型请求才能看见两项结果。[Runtime](../core/runtime.py) 通过 ComponentRegistry 投递请求，Tools 执行工具。Loop 只依赖 [消息契约](../core/messages.py)，可以用固定的响应直接测试。

## 7. 核心不变量

同一批次的 ID 非空且唯一。当前回执的 ID 和工具名必须匹配。请求中的历史是快照，外部修改参数不会改写已记录的调用。

## 8. 当前已实现能力

支持连续 Turn、串行批次、失败回执和无固定次数的循环。中断不回滚文件，未完成批次不进入历史。

## 9. 对应成熟度节点

覆盖 1.1、1.4、1.5 的同步路径。1.2、1.3、1.6、1.10 仅保留普通输入、整批完成、CLI 中断和单进程顺序执行。

## 10. 测试与验证

检查首轮直答、同批成功与失败、第二项无效时零派发、错误 ID，以及连续八批工具之后的第九次模型请求。

从仓库根目录运行 `python -m pytest -q tests/component_01_agent_loop/`。
