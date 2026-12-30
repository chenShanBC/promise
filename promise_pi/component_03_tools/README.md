# Component 03 —— 工具层

## 1. 组件职责

在指定项目上提供目录浏览、检索、读写、精确编辑和命令执行。

## 2. 组件边界

[ComponentRegistry](../core/registry.py) 根据 `ToolRequest` 找到 `ToolRegistry.handle`，后者按工具名称选择具体实现并检查执行边界。失败后把结果交回 Loop，由下一次模型响应决定如何处理。

## 3. 核心对象

`create_tools` 把工具绑定到工作区。`ToolRegistry` 管理工具实例，`ScanBudget` 管理每次搜索的扫描量。

## 4. 对外消息契约

`definitions()` 提供工具描述数据。`handle(ToolRequest)` 返回含调用 ID、名称、状态、输出及可选统计的 ToolResult。

直接调用 `tool.invoke(args)` 仍返回文本。注册表以 ToolCall 调用时，同时获得文本和独立的 artifact。文件工具在实际读写位置统计行数，搜索在追加截断提示前记录命中数量。Shell 记录退出码、超时及可识别的测试计数。Runtime 将统计投影到客户端事件后，在送回 Loop 前移除 metadata，模型只看到原有文本回执。

`incomplete` 表示扫描或条目数量达到上限，`truncated` 表示输出或展示预览被裁剪。两种状态可以同时存在。

## 5. 内部执行流程

从 `registry.py` 跟进文件工具 `files.py`、搜索算法 `search.py` 和命令执行 `shell.py`。调用参数交给工具校验，错误也转成回执。

## 6. 与其他组件的交互

例如 shell 返回非零退出码时，模型会在下一次请求中看到退出码和经过截断的日志。工具层不会自动重新执行命令。

## 7. 核心不变量

write 只新建文件，edit 要求原文唯一匹配。输出在截断前脱敏。

`glob` 和 `grep` 默认从工作区开始搜索。`workspace` 模式限制搜索范围并保护 `.git`、`.env` 等路径。`full` 模式允许显式指定这些路径，也可以用绝对路径或 `../` 搜索工作区外的文件，例如 `glob(pattern="../shared/**/*.py")` 和 `grep(pattern="TODO", path="../shared")`。工作区内的结果使用相对路径，工作区外的结果使用绝对路径。

两种模式的递归扫描都会跳过链接、受保护路径和依赖目录等默认忽略项。

## 8. 当前已实现能力

默认 shell 超时 30 秒，输出阈值 8,000 字符。搜索每次最多扫描 10,000 项，时间预算 3 秒。glob 最多返回 200 项，grep 最多读取 16 MiB、返回 100 条。正则使用可终止的子进程。

## 9. 对应成熟度节点

T1 基本工具及部分 T2 资源限制、输出截断与冲突检查。shell 使用用户权限，工作区模式没有提供进程沙箱。

## 10. 测试与验证

在临时目录验证目录越界、精确编辑、搜索预算、正则子进程回收、命令超时及环境隔离。

从仓库根目录运行 `python -m pytest -q tests/component_03_tools/`。
