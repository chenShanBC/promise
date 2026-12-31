# 02 · 工具调用的信息太过简陋

[问题索引](README.md) · CLI 展示 · **部分实现**

旧界面只列工具名和成功状态，难以确认搜索范围与结果。现有摘要可显示操作目标和数量。原文中的示例耗时及文件数仅用于说明设计。

## 仓库核对

[格式化器](../../promise_pi/clients/cli/formatters.py)可展示目标、文件数、匹配数和退出码。[渲染器](../../promise_pi/clients/cli/renderer.py)负责组合摘要和耗时。

## 建议复验

用固定样例目录依次列目录、查文件、搜索文本。核对目标与实际数量，空结果也应可辨认。对照[渲染测试](../../tests/clients/test_renderer.py)，另查 [08](08-shell.md) 的命令显示。

---

## 语雀记录

原题「02、工具调用的信息太过简陋」

### 一、问题截图：
![工具调用的信息太过简陋（语雀截图）](assets/02/1.png)

### 二、理想中的展示效果
我建议参考现代 Coding Agent 的交互思路，保留 Promise 自己的简洁风格。

以截图中分析项目架构的任务为例，下面是一个模拟效果，文件数量、耗时等均为示意。

```plain
promise> 请你分析当前 Promise Coding Agent 项目的整体架构

● 正在了解项目的目录结构和主要模块。

  ✓ List    .                                  6 entries     3ms
  ✓ Glob    **/*.py                            38 files      8ms
  ✓ Shell   git status --short                 exit 0      126ms
  ✓ List    promise_pi/                        12 entries    2ms

● 正在阅读项目入口和核心运行逻辑。

  ✓ Read    promise_pi/README.md               1-120         4ms
  ✓ Read    promise_pi/core/bootstrap.py       1-86          3ms
  ✓ Read    promise_pi/core/messages.py        1-62          2ms

● 正在分析工具注册与调用机制。

  ✓ Grep    "ToolRegistry" in promise_pi/      5 matches     8ms
  ✓ Read    promise_pi/component_03_tools/registry.py
  ⠋ Read    promise_pi/component_03_tools/files.py

  Working · 10 tool calls · 8.3s
```

任务完成后：

```plain
● 已完成项目架构分析。

  读取 12 个文件 · 搜索 3 次 · 执行 2 条命令 · 用时 18.6s

  Promise Coding Agent 目前采用组件化架构，主要由以下部分组成……

promise>
```

这种展示让我能够随时知道 Agent 正在做什么，也能判断它的执行方向是否正确。

### 三、每个工具应该有自己的展示方式
现在的工具实现，目前共有 7 个工具。建议针对每种工具分别设计展示格式。

| 工具 | 应该展示的信息 | 示例 |
| --- | --- | --- |
| `list_dir` | 目录路径、条目数量 | `✓ List promise_pi/ · 12 entries` |
| `glob` | 匹配表达式、文件数量 | `✓ Glob **/*.py · 38 files` |
| `grep` | 搜索内容、搜索范围、匹配数量 | `✓ Grep "ToolCall" · 8 matches` |
| `read` | 文件路径、读取行号 | `✓ Read core/messages.py:1-62` |
| `write` | 创建路径、写入行数 | `✓ Create core/events.py · 46 lines` |
| `edit` | 修改路径、增删行数 | `✓ Edit utils/cli.py · +18 -6` |
| `shell` | 脱敏后的命令、退出码、耗时 | `✓ Shell pytest -q · exit 0 · 2.3s` |

其中，我认为有三类工具值得特殊处理。

#### 1. Shell 命令
应该在执行前就让用户看到命令，执行过程中显示运行状态。

```plain
⠋ Shell  python -m pytest tests/ -q              3.2s
```

执行成功：

```plain
✓ Shell  python -m pytest tests/ -q              4.6s
  └─ 32 passed in 4.12s
```

执行失败：

```plain
✗ Shell  python -m pytest tests/ -q              2.1s
  ├─ Exit code 1
  ├─ FAILED tests/integration/test_cli.py
  └─ 1 failed, 31 passed
```

失败时应该自动展示关键错误信息，方便用户判断 Agent 接下来的处理是否合理。

#### 2. 文件修改
这是 Coding Agent 最核心的能力之一，我建议直接展示精简 Diff。

```plain
✓ Edit promise_pi/utils/cli.py  (+3 -1)

  14 │ def _progress(message):
  15 │     if isinstance(message, ModelRequest):
- 16 │         print(f"[model] Step {message.step}")
+ 16 │         renderer.model_start(message.step)
+ 17 │     elif isinstance(message, ToolRequest):
+ 18 │         renderer.tool_start(message.call)
```

实际终端中，新增使用绿色，删除使用红色。

较大的 Diff 可以默认折叠，只展示前几行及修改统计。涉及敏感内容时需要脱敏或省略。

#### 3. 文件读取和搜索
这类操作频率非常高，应该尽量紧凑。

```plain
✓ Read  promise_pi/core/messages.py:1-62
✓ Read  promise_pi/core/bootstrap.py:1-86
✓ Read  promise_pi/utils/cli.py:1-78
✓ Grep  "ToolRequest" in promise_pi/ · 9 matches
```

甚至后续可以将连续的只读操作聚合展示：

```plain
✓ Explored 3 files, 2 searches
  ├─ Read core/messages.py
  ├─ Read core/bootstrap.py
  ├─ Read utils/cli.py
  ├─ Grep "ToolRequest"
  └─ Glob "**/*.py"
```

这样可以显著减少长任务的终端占用。

### 四、建议弱化 `[model] Step N`
现在这种：

```plain
[model] Step 1
[model] Step 2
[model] Step 3
```

对于我们开发 Agent 的人来说很有用，因为可以观察模型循环次数，但对于实际使用 CLI 的用户来说，价值比较有限。

我建议将模型调用过程区分成两种信息。

**第一种，运行状态。** 由 CLI 自己负责生成，不需要额外调用模型。

```plain
⠋ Thinking...  2.4s
```

```plain
⠋ Running tools...  1.2s
```

**第二种，任务进展说明。** 由模型在适当的时候生成简短的、面向用户的工作说明。

```plain
● 我先检查项目目录和入口文件，了解整体组织方式。
```

```plain
● 已找到核心运行循环，接下来检查工具调用和消息传递机制。
```

这里展示的是模型主动提供的工作进展摘要，不需要展示模型内部的推理过程，也不需要为每个工具额外发起一次模型请求。

原来的 Step 编号可以保留在调试模式中。

## V0.1.3 复验 · 2026-12-31

files.py 和 search.py 补充末尾换行预览及长行命中上下文，formatters.py 分别展示未完成与截断。后续工具摘要样式仍按原计划复验。工作树及离线包各 168 项通过。
