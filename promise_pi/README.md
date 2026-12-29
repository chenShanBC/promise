# Promise Coding Agent

基于 Python 和 LangChain 的本地 Coding Agent。主流程是调用模型、执行模型请求的工具、把工具回执送回模型，直到模型给出回答。

> **迭代 1–5 已完成。** 回归基线包含 Agent Loop、工作区和完全授权两种文件权限模式、Bash 优先执行及脱敏。Session/Turn/Task 状态与事件语义、SQLite 持久化、执行权栅栏、Tick 状态机、租约心跳、单机任务锁、断点续跑、动态预算、协作式取消、事件查询与最小停滞检测已接入 CLI 与主循环；任务、快照和工具回执默认落库。Goal、上下文预算与证据验收见后续迭代计划。

## 文档导航

- [Promise Agent 迭代路线图](../docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md)：唯一活文档，迭代顺序、验收关卡与跨代预留。
- [上下文记忆系统总体设计](../docs/精简版本设计文档/03、Promise-Agent-上下文记忆系统设计.md)：跨迭代的上下文压缩、原始日志、长期记忆与检索策略。
- [迭代记录](../docs/精简版本设计文档/iterlog.md)：每代结果与冻结接口。
- [迭代稿目录](../docs/精简版本设计文档/iterations/)：开工时生成的当代详细稿。
- [完整 L2 服务化扩展手册（迭代 12–17）](../docs/精简版本设计文档/参考/02、Promise-Agent-完整L2服务化扩展手册-迭代12-17.md) 与 [多会话并发模型与容量规划](../docs/精简版本设计文档/参考/02、Promise-Agent-多会话并发模型与容量规划.md)：后续阶段参考。
- 迭代 1–11 的详细素材在 `docs/初次尝试设计文档（冗余版）——已废弃/`，仅作参考，不再维护。

## 当前实现

- `cli.py` 加载配置、绑定工具、接收输入，并提供 `--list`、`--resolve`、`--resume`、`--log`、`--cancel` 及预算参数。
- `agent.py` 保留旧 `run_task` 签名与返回语义，内部委托给 Runtime Engine，继续维护多轮对话历史并输出任务统计。
- `tools.py` 提供目录列表、文件读取、新建文件、精确编辑和命令执行。
- `runtime/engine.py` 实现 Tick 状态机、接管、恢复、预算、取消、最小停滞检测与 `RunResult`；`runtime/stagnation.py` 提供稳定指纹与连续窗口判断；`runtime/lease.py` 提供独立心跳线程；`runtime/lock.py` 提供单机任务文件锁。
- `store/` 提供 SQLite 表结构、事务、事件、快照、工具回执、取消接口和租约栅栏，已接入 CLI 与 Engine。

## 进度

| 迭代 | 内容 | 状态 |
|---|---|---|
| 0 | 基线 Demo | 已具备 |
| 1 | 基础测试与标准 Agent Loop | 完成 |
| 2 | Session、Turn、Task 状态与事件机制 | 完成 |
| 3 | SQLite 持久化与事务一致性 | 完成 |
| 4 | Tick 调度、安全恢复、断点续跑 | 完成 |
| 5 | 动态预算、取消、用户干预、最小停滞检测 | 完成 |
| 6 | 自动上下文压缩与历史摘要 | 未开始 |
| 7 | 基于证据的任务验收 | 未开始 |
| 8 | Goal 持久化与自动持续执行 | 未开始 |
| 9 | 动态规划、增强停滞检测、增强故障恢复 | 未开始 |
| 10 | 工具权限、执行隔离与资源管理 | 未开始 |
| 11 | 自动化评测与可观测性 | 未开始 |

第 1–8 步完成后即 L1 主版本；9–11 以及 L2 服务化（迭代 12–17）为后续阶段。

## 安装

在 Promise 根目录用 Python 3.12 建立本机虚拟环境，再从依赖清单安装运行依赖和测试工具。换机器时重新创建虚拟环境。此基线机器上已有的 `.venv` 启用了 `include-system-site-packages`，部分依赖来自系统环境。下面的命令适用于没有 `.venv` 的新检出目录。

```cmd
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r promise_pi/requirements.txt pytest
.venv\Scripts\python.exe -m pytest -q
```

自动测试使用假模型和临时工作区，无需 `LLM_API_KEY`。调用真实模型做手工验收时，按下一节配置。

## 配置

通过环境变量或根目录的 `.env` 设置 `LLM_API_KEY`、`LLM_MODEL` 和可选的 `LLM_BASE_URL`。程序从 `cli.py` 所在目录逐级向上查找，加载最近的一份 `.env`。搜索在 Git 仓库根目录结束。已有的同名环境变量优先。模型服务须支持 Chat Completions 工具调用。

任务与会话默认落库到 `PROMISE_HOME`（默认 `~/.promise`）：数据库为 `{PROMISE_HOME}/promise.db`，任务锁目录为 `{PROMISE_HOME}/locks`。`PROMISE_LEASE_SECONDS` 控制执行租约时长，默认 30 秒。`PROMISE_HOME` 是敏感目录，内部会保存执行所需的原始工具参数；请按敏感数据处理。`--list`、`--log`、`--cancel` 和 `--resolve` 不要求模型配置，但会确保数据库存在。

**预算默认开放。** 只有显式设置 CLI 参数、Engine 参数或环境变量时才限制：`PROMISE_MAX_MODEL_CALLS`（单次运行模型请求数）、`PROMISE_MAX_STEPS`（单次运行 step 数）、`PROMISE_MAX_TOKENS`（Turn 累计 token）、`PROMISE_MAX_COST_CENTS`（Turn 累计费用，分）、`PROMISE_MAX_RUNTIME`（单次运行秒数）。CLI 对应 `--max-model-calls`、`--max-steps`、`--max-tokens`、`--max-cost-cents`、`--max-runtime`，显式参数优先于环境变量。

**费用是可选估算。** `PROMISE_COST_INPUT_CENTS_PER_1K` 与 `PROMISE_COST_OUTPUT_CENTS_PER_1K` 默认 0；不配置费率时 `cost_cents` 始终为 0，费用预算不会触发。费率按“分 / 1K tokens”解析为 Decimal；每次回复把输入与输出费用合并后按 `ROUND_HALF_UP` 舍入一次到整数分。只有成功提交的模型回复才累计 tokens/cost；未返回 usage 的调用不累计。`PROMISE_STAGNATION_REPEAT` 控制连续重复窗口，默认 3。

## 运行

```cmd
python -m promise_pi --cwd "D:\path\to\python-project" "修复失败的测试并总结改动"
python -m promise_pi --cwd "D:\path\to\python-project"
```

`-m promise_pi` 会运行包内的 `__main__.py`。`--cwd` 后面接工作区路径，省略时使用启动命令的当前目录。双引号把包含空格的路径或完整的任务文本作为一个参数传给程序。

传入任务时先执行这条任务，再显示 `promise>` 等待下一条输入。省略任务时直接显示提示符。后续任务沿用同一段对话历史，输入 `/exit` 结束。输入流关闭时返回最近一条任务的退出码，没有执行过任务时返回 `0`。

每次调用会新建 Session 与 Turn，任务、快照、工具回执和事件落库；多轮交互的会话历史仍保存在内存中，并作为新 Turn 的初始历史写入快照。任务结束后打印 `task_id`、`status`、`model_calls`、`tokens_in`、`tokens_out`。`--max-model-calls` 默认不限制；显式限制时，当前工具批次先执行完，在下一次模型请求前暂停在 `budget`。`--max-steps` / `--max-tokens` / `--max-cost-cents` / `--max-runtime` 同理；已经产生的最终回答不会因 tokens/cost 越界被丢弃。

## 任务查询与断点续跑

```cmd
python -m promise_pi --list
python -m promise_pi --log TASK_ID
python -m promise_pi --cancel TASK_ID
python -m promise_pi --resolve TASK_ID CALL_ID retry --batch 0
python -m promise_pi --resume TASK_ID --permission-mode workspace
```

- `--list` 打印 `task_id`、状态、阶段、暂停原因、`step_count`、`model_calls`、更新时间、`tokens_in`、`tokens_out` 和 `cost_cents`。
- `--log` 按 `seq` 打印任务事件（`seq`、`event_type`、`summary`、`data_json`、`created_at`）；不要求模型配置，不打印 prompt 正文或完整文件内容。
- `--cancel` 取消 `running`、`paused` 或 `pending` 任务：`running` 只写入取消请求，执行者在下一次安全边界停止；`pending` 只写入请求，任务启动后在第一个安全边界取消；`paused` 直接落 `cancelled`，其中 `paused(unknown_effect)` 会先打印放弃副作用的警告。已经进入终态的任务只报告当前状态。
- `--resolve` 人工核对 `paused(unknown_effect)` 的工具调用。`DECISION` 为 `success`、`error` 或 `retry`；同一 `call_id` 出现在多个批次时必须用 `--batch` 指定批次。核对后任务变为 `paused(interrupted)`，可继续 `--resume`。
- `--resume` 必须显式传入 `--permission-mode`，使用任务记录的 `workspace`（忽略 `--cwd`），并用快照恢复历史；没有快照时才注入当前系统提示。权限模式不落库，恢复时由用户保证与创建时一致；预算参数对 `--resume` 生效，`tasks.model_calls` 等统计继续累计。
- 取消是协作式的：不杀正在执行的工具，不覆盖已落盘回执；`--cancel` 对 `running` 不等待。`Ctrl+C` 与取消不同：`Ctrl+C` 把任务暂停为 `paused(interrupted)` 并返回 130，可由 `--resume` 继续；`--cancel` 落终态 `cancelled`。若中断落在 `write`、`edit` 或 `shell` 执行中，工具调用会保留 `running`；下一次 `--resume` 会把它置为 `unknown_effect` 并暂停，必须先 `--resolve` 才能继续，不会自动重试写入。
- 崩溃接管以租约过期和任务文件锁为准，`kill -9` 后最多等待 `PROMISE_LEASE_SECONDS`（默认 30 秒）才能接管；`--resume` 遇到“锁空闲但租约未过期”会提示并等待到期后重试一次。启动恢复目前只提供 `Engine.recover_on_startup()` 候选扫描，CLI 不会自动调用；没有流式输出，也没有真实 `shell` 子进程树回收。
- 最小停滞检测只判断连续重复错误或连续同参调用，默认窗口 3；命中后本次运行不执行该批剩余工具，`--resume` 从剩余工具继续。正常答完的任务仍停在 `paused(approval_required)`，证据验收与 `completed` 语义在迭代 7 补齐。

## 项目说明

Agent 会参考工作区及其上级目录的项目说明来选择验证命令。每个目录优先读取 `AGENTS.override.md`，其次是 `AGENTS.md`、`PROMISE.md`。遇到 Git 仓库根目录时，读完该级就结束查找。

## 文件权限模式

- **工作区模式 `workspace`**是默认值。工作区限制作用于 `list_dir`、`read`、`write` 和 `edit`。这四个工具只能访问 `--cwd` 内的路径，并保护 `.git`、`.env` 和 `.env.*`。
- **完全授权模式 `full`**适合完全信任 Agent 的用户。四个文件工具按当前系统用户权限访问路径，包括工作区外和上述受保护路径。两种模式都对会话消息和终端输出中可识别的密钥、口令及令牌做脱敏。

**两种模式下，`glob` 和 `grep` 都只搜索工作区。** `glob(pattern="src/**/*.py")` 按相对路径查找文件，优先从固定目录前缀开始，最多返回 200 个文件。`grep(pattern="class Engine", path="promise_pi")` 默认逐行搜索字面文本，支持指定文件或目录。使用 `regex=true` 时，正则匹配在独立子进程中执行，超时后终止并回收。结果包含路径、行号和行内容，最多 100 条，每行最多展示前 500 个字符。

每次搜索最多检查 10,000 个目录项，时间预算为 3 秒。递归扫描跳过 `.git`、`.venv`、`node_modules` 等目录、`.env` 系列文件和符号链接。`grep` 最多读取 16 MiB，跳过超过 1,000,000 字节或含空字节的文件。达到预算或结果上限时保留部分结果并标记 `search incomplete`。

**`shell` 在两种模式下都没有工作区隔离。** `--cwd` 仅指定启动目录。命令以当前系统用户权限运行，可以访问工作区外的路径和文件工具保护的路径。

```cmd
python -m promise_pi --cwd "D:\path\to\python-project"
python -m promise_pi --cwd "D:\path\to\python-project" --permission-mode full
```

两种模式都以 `--cwd` 为相对路径基准。`write` 创建新文件，`edit` 修改已有文件。

## 预算、取消与停滞的边界

- **预算检查点是下一次模型请求前**：已经产生的最终回答不会因为 tokens/cost 越界被丢弃；触界后只阻止继续调用模型。`model_calls` / `steps` / `runtime` 按单次运行重置，`tokens_in` / `tokens_out` / `cost_cents` 按 Turn 累计。
- **缺失或不完整 usage 不累计**：模型不返回 usage 时 tokens/cost 不增长，配置的 token/cost 预算不会触发；被取消或无效回复的模型调用只计 `model_calls`，不计 tokens/cost，费用统计会少算这些调用。
- **没有工具调用次数预算**：`steps` 只统计模型请求与工具批次轮次，一个 step 可包含多个工具调用，单批工具数量不设上限。`shell` 可启动子进程或递归脚本，父任务预算不覆盖它们；进程树回收与执行隔离留到迭代 10。
- **停滞只用两条最小规则**：连续相同错误指纹或连续相同调用指纹，不判断“无进展”，不跨 Turn，不是语义级卡死检测。
- **取消是协作式的**：不杀正在执行的工具；`running` 任务依赖执行者在安全边界检查取消请求。对 `paused(unknown_effect)` 执行 `--cancel` 会放弃未确认的副作用，CLI 只打印警告，不提供交互确认。
- **`approval_required` 仍是占位**：无工具回答在迭代 5 仍暂停在此状态，真正的证据验收与 `completed` 语义在迭代 7 补齐。

## 工具与命令执行

`shell` 优先使用 Bash。Windows 会在系统级 Git 目录、`%LOCALAPPDATA%\Programs\Git` 以及 PATH 上 `git.exe` 所在目录及其上两级目录中查找 `bin/bash.exe` 或 `usr/bin/bash.exe`。找不到 Bash 时，Windows 使用 `cmd.exe`，Linux 和 macOS 使用 `/bin/sh`。模型看到的工具说明会注明实际使用的解释器。例如仓库使用 npm 时可以运行 `npm test`，使用 pytest 时可以运行 `python -m pytest`。

**已知限制。** 默认超时为 30 秒，可用 `--command-timeout` 调整。超时只终止启动的解释器进程。它派生的编译、测试等子进程可能继续运行并持有文件句柄，Windows 上可能导致后续 `edit` 替换文件失败。迭代 10 计划引入独立工具进程，并在 Windows 上用 Job Object、在 POSIX 上用进程组回收进程树。文件系统安全隔离需要额外的操作系统边界。

`MAX_OUTPUT` 当前控制返回文本的保留长度。`shell` 的 stdout 和 stderr 仍先整体缓存在内存里，再做脱敏和截断。迭代 10 将加入有界采集。

**密钥处理。** `shell` 仅继承白名单中的环境变量，例如 `PATH` 和 `HOME`。Promise 在把内容交给模型、存入会话历史或打印回复前，遮盖从当前进程环境识别的凭据值以及可识别的凭据赋值、授权头和私钥块。任务期间关闭 LangSmith 跟踪，避免原始返回值进入跟踪记录。脱敏按已知值和格式匹配，可能漏掉未知格式、经过变换的值或不完整的输出。请通过本地环境或配置使用凭据。
