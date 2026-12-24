# 迭代记录

## 2026-12-24 · 迭代 1 完成（继承基线：权限模式、Bash、脱敏）

新增 `tests/test_smoke.py`，锁定文件工具的写入、精确编辑、输出截断和 Agent Loop 的退出码及历史行为。

### 文件权限模式

- `--permission-mode workspace` 是默认模式。文件工具限制在工作区内，并保护 `.git`、`.env` 和 `.env.*`。
- `--permission-mode full` 在启动时启用。文件工具按当前用户的系统权限访问路径。两种模式都以 `--cwd` 为相对路径基准，`shell` 从此目录启动并按当前用户权限执行。
- `tests/test_permission_modes.py` 覆盖两种模式的文件操作、受保护路径、无效模式和 CLI 接入。

### Bash 优先执行

- 保留 `shell(command)` 工具接口，优先使用 Bash。Windows 查找 Git Bash，Linux/macOS 查找 Bash。缺失时按平台回退到 `cmd.exe` 或 `/bin/sh`，并在工具说明中标明实际解释器。
- `tests/test_shell.py` 覆盖 Bash 多行命令、带空格和中文的文件名以及备用解释器。后续 Runtime 验收和沙箱应沿用同一命令执行策略。

### 脱敏

- 新增 `promise_pi/redaction.py`：`SecretRedactor` 在内容进入模型、写入会话历史、打印到终端前遮盖凭据。
- 规则分两类：格式规则（`password` / `api_key` 等凭据赋值、`Authorization: Bearer|Basic`、私钥块）与当前进程环境中名称命中密钥字段的已知值。
- 覆盖用户输入、AI 消息（content、tool_calls、metadata）、工具参数与回执、diff、终端输出；模型与工具调用期间关闭 LangSmith tracing，避免原始回包进入第三方跟踪。
- `tests/test_redaction.py` 覆盖跨输入/调用/回执/终端边界的脱敏、脱敏先于输出截断、配置错误不泄露密钥。
- `agent.run_task` 增加 `redactor` 关键字参数；`create_tools` 增加 `redact` 回调。

### 项目说明与提示词

- `_project_prompt` 从 `--cwd` 逐级向上，每级按 `AGENTS.override.md → AGENTS.md → PROMISE.md` 取第一个，遇到 `.git` 停止；基础系统提示词、项目说明与当前权限模式说明拼接。
- README、CLI help、系统提示对权限模式的描述已同步：`workspace` 只约束 `list_dir` / `read` / `write` / `edit`，`shell` 在两种模式下都以当前用户权限执行。
- README 文档导航已按精简版文档结构更新（路线图 / iterlog / iterations / 参考）。

### 冻结接口（后续迭代只依赖这里）

- `run_task(model, tools_map, history, task, max_model_calls, *, redactor=None) -> int`；成功返回 `0`，模型失败、无效回复或达到调用上限返回 `1`；成功时追加请求、已执行的工具调用与回执、最终回复。失败时仅在已有工具调用及回执时追加本次记录，保留原有历史。
- `create_tools(workspace, *, command_timeout=30, permission_mode="workspace", redact=None) -> list[BaseTool]`。
- 工具名：`list_dir`、`read`、`write`、`edit`、`shell`；命令工具签名 `shell(command)`。
- `SecretRedactor.text(text) -> str`、`SecretRedactor.value(value)`；常量 `REDACTED`。
- CLI 参数：`--cwd`、`--permission-mode`、`--command-timeout`、`--max-model-calls`；入口 `python -m promise_pi`。
- 测试基线包含 `tests/test_smoke.py`、`tests/test_permission_modes.py`、`tests/test_shell.py` 和 `tests/test_redaction.py`。`pytest.ini` 配置 `pythonpath = .`。

### 验收

- Windows / Python 3.12.7。`.venv\Scripts\python.exe -m pytest -q -rs` 通过 29 项，无跳过。实际运行了 Git Bash 外部命令和 `cmd.exe` 回退用例，并检查了 CLI 的 `--help`。
- 现有 `.venv` 启用了 `include-system-site-packages`。另建独立虚拟环境，按 `promise_pi/requirements.txt` 安装运行依赖及 `pytest` 后，29 项也全部通过。换机器按 README 重建。
- 本次用假模型做离线验收。真实模型手工验收需通过环境变量或本地 `.env` 提供 `LLM_API_KEY` 和 `LLM_MODEL`。

### 已知限制 / 遗留

- 迭代 10 回收命令进程树。当前超时只结束直接启动的进程，继承输出管道的后台子进程可能拖延工具返回。
- 迭代 10 增加有界输出采集。当前命令输出先整体进入内存，再按 `MAX_OUTPUT` 截断返回文本。
- 迭代 4 的失败注入用替身执行器模拟工具存活和未知副作用，验证 `unknown_effect` 与接管逻辑。真实子进程与高输出场景留在迭代 10 验收。
- 会话历史无上限、无 `/clear`；上下文超限后只能重启（迭代 6 处理）。
- 已知值脱敏按子串匹配，短密钥值（如 `1`、`cat`）会误伤正常内容；需增加最小长度或边界匹配。
- `workspace` 模式只约束文件工具，`shell` 不受工作区或受保护路径限制（已在 README/系统提示中说明，不属于隔离边界）。

## 2026-12-24 · 迭代 1 后 · 真实模型冒烟与输入修补

- 使用 `.env` 中的 DeepSeek 配置（`deepseek-flash`，`api.deepseek.com`）在临时工作区做真实模型冒烟：`write → list_dir → read → shell` 均成功，创建的 `hello.txt` 为 18 字节、内容正确。真实模型调用不进入自动测试；仍用假模型做离线回归。
- CLI 交互读取任务时去除 UTF-8 BOM，避免脚本管道的 `\ufeff/exit` 被误当成任务发送给模型；`tests/test_smoke.py` 增加回归用例。
- 验收：`.venv\Scripts\python.exe -m pytest -q` 通过 30 项。

## 2026-12-24 · 迭代 2 完成（状态与事件语义）

新增 `promise_pi/runtime/` 与 `tests/test_state.py`，只定义状态、迁移规则、事件名与纯函数；不接持久化、不改 `agent.py` / `cli.py` / `tools.py`。本代无数据库、无环境变量。

### 文件

- `promise_pi/runtime/__init__.py`：轻量导出 state 与 events 的公开名称。
- `promise_pi/runtime/state.py`：5 个枚举、Task/Goal 迁移表、终态集合与 4 个纯函数。
- `promise_pi/runtime/events.py`：`EventType`（28 个事件名）与 `make_event`。
- `tests/test_state.py`：覆盖迁移、终态、暂停原因判定与事件构造。

### 冻结接口（后续迭代只依赖这里）

- 枚举：`TaskStatus`、`TaskPhase`、`PauseReason`、`SessionStatus`、`GoalStatus`。
- 集合：`TASK_TERMINAL`、`GOAL_TERMINAL`、`TERMINAL`、`TASK_TRANSITIONS`、`GOAL_TRANSITIONS`。
- 函数：`assert_transition(old, new) -> None`、`assert_goal_transition(old, new) -> None`、`is_terminal(status) -> bool`、`can_auto_resume(reason) -> bool`、`make_event(type, **data) -> dict`。
- 输入兼容枚举与字符串值；非法 Task/Goal 迁移抛 `ValueError`；`can_auto_resume` 仅对 `unknown_effect`、`approval_required`、`sandbox_unavailable` 返回 `False`。
- `make_event` 返回 `{"type": <事件名值>, "ts": <UTC ISO8601>, "data": {<传入 kwargs>}}`。
- 事件名（28 个，只增不改）：`goal_created`、`goal_evaluated`、`goal_achieved`、`goal_blocked`、`goal_paused`、`goal_resumed`、`goal_cancelled`、`session_created`、`turn_created`、`turn_started`、`turn_paused`、`turn_resumed`、`turn_completed`、`turn_failed`、`turn_cancelled`、`model_requested`、`model_replied`、`tool_started`、`tool_finished`、`tool_blocked`、`verify_passed`、`verify_failed`、`context_summarized`、`plan_updated`、`stagnation_detected`、`lease_taken_over`、`worker_heartbeat`、`budget_exceeded`。

### 验收

- `.venv\Scripts\python.exe -m pytest -q tests/test_state.py`：22 passed。
- `.venv\Scripts\python.exe -m pytest -q`：52 passed（30 基线 + 22 新增）。
- 抽查：`assert_transition("completed", "running")` 抛 `ValueError`；`can_auto_resume("unknown_effect") is False`；`make_event(EventType.turn_started, task_id="t1")` 含 `type/ts/data` 且 `ts` 为 UTC。

### 遗留问题

- `is_terminal(status)` 同时服务 Task 与 Goal，传裸字符串时按终态值集合判断；调用方应优先传枚举实例，避免 Goal 语境传 `cancelled` 这类歧义。
- `SessionStatus` 尚无迁移表，事件目前只有 `session_created`；若后续需要暂停/关闭事件，按“只新增事件名”规则补充。
- `goal_cancelled` 事件对应 `GoalStatus.abandoned`，命名不对称，后续沿用该映射。
- `str(TaskStatus.running)` 得到 `TaskStatus.running`；落库、日志和事件构造请统一使用 `.value`。
