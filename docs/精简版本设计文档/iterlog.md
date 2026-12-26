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

## 2026-12-24 · 迭代 3 完成（SQLite 持久化与执行权基础）

新增 `promise_pi/store/`（`__init__.py`、`db.py`、`repo.py`）与 `tests/test_store.py`，把迭代 2 的状态与事件语义落到 SQLite；包含 5 张数据表 + `schema_version`、显式事务、租约认领与执行权栅栏。本代不改 `agent.py` / `cli.py` / `tools.py`，不写 engine/lease/lock，不引入环境变量；数据库路径由调用方传入。

### 主要变动

- **SQLite 持久化**：数据库是一个 `.db` 文件，包含 `sessions`、`tasks`、`events`、`task_snapshots`、`tool_calls` 五张数据表和 `schema_version`。迭代 2 的状态、事件从“只定义在内存里”变成可跨进程、跨重启保存的持久数据。
- **事务一致性**：`connect` 启用 WAL、外键和 `busy_timeout`；`transaction(conn)` 使用 `BEGIN IMMEDIATE`，异常全部回滚。repo 函数不自行提交，由调用方把一次 Tick 相关写入包在同一事务里，保证状态、事件、快照、回执同生同灭。
- **租约与执行权**：`claim_task` 认领任务并递增 `lease_epoch`；`heartbeat` 续租，`lease_expires_at` 判断过期；带栅栏写接口同时校验 `worker_id + lease_epoch` 和任务状态，不满足抛 `LeaseLost`，防止旧 worker 覆盖新 worker，或任务暂停后被继续写入。
- **repo 语义接口**：SQL 集中在 `repo.py`，对外提供 `commit_model_reply`、`mark_tool_started`、`commit_tool_result`、`pause_task`、`resume_task`、`resolve_unknown` 等业务动作，而不是通用增删改查。
- **未知副作用核对**：`resolve_unknown` 只接受 `paused(unknown_effect)` 且无回执的工具调用；`success/error` 写人工回执，`retry` 重置为 `pending`；任务保持暂停，`pause_reason` 变为 `interrupted`。
- **消息持久化**：LangChain 消息用 `message_to_dict` / `messages_from_dict` 存取，`get_snapshot_messages` 用于读取快照消息。
- **测试**：`tests/test_store.py` 覆盖表结构、事务回滚、事件 seq、认领/过期接管、旧 epoch 拒绝、暂停后写接口被拒、`resolve_unknown` 和跨连接并发认领。

### 文件

- `promise_pi/store/db.py`：`connect`、`init_db`、`transaction`、`SCHEMA_VERSION = 1`；WAL / synchronous=NORMAL / foreign_keys=ON / busy_timeout=5000 / row_factory=Row / isolation_level=None；`transaction` 使用 `BEGIN IMMEDIATE`。
- `promise_pi/store/repo.py`：repo 接口与 `LeaseLost`。
- `promise_pi/store/__init__.py`：轻量导出。
- `tests/test_store.py`：25 项测试。

### 表

`schema_version`、`sessions`、`tasks`、`events`、`task_snapshots`、`tool_calls`；字段按 `iter03.md` 的 DDL。`events` 为通用事件表（`session_id` / `task_id` / `goal_id` 可空，`data_json` 保留 `make_event` 的 `data`；有 `task_id` 时 `seq = MAX(seq)+1`）。`schema_version` 初值 1。

### 冻结接口（后续迭代只依赖这里）

```text
connect(path) -> sqlite3.Connection
init_db(path) -> None
transaction(conn)  # 上下文管理器，BEGIN IMMEDIATE

create_session(conn, session_id, title=None) -> dict
get_session(conn, session_id) -> dict | None
create_turn(conn, task_id, session_id, prompt, workspace, turn_index=0) -> dict
get_task(conn, task_id) -> dict | None
list_tasks(conn, session_id=None, status=None) -> list[dict]
list_events(conn, *, task_id=None, session_id=None, goal_id=None) -> list[dict]
append_event(conn, event, *, task_id=None, session_id=None, goal_id=None,
             summary=None, duration_ms=None, tokens=None) -> dict
get_snapshot(conn, task_id, version=None) -> dict | None
get_latest_snapshot(conn, task_id) -> dict | None
get_tool_call(conn, task_id, batch, call_id) -> dict | None
list_tool_calls(conn, task_id, *, batch=None, status=None) -> list[dict]
get_snapshot_messages(conn, task_id, version=None, *, history=False) -> list[BaseMessage]

claim_task(conn, task_id, worker_id, lease_seconds) -> int | None
heartbeat(conn, task_id, worker_id, lease_epoch, lease_seconds) -> bool
list_expired_leases(conn, now=None) -> list[dict]
reserve_model_call(conn, task_id, worker_id, lease_epoch) -> int
commit_model_reply(conn, task_id, worker_id, lease_epoch, *, phase, history, messages,
                   pending_calls=None, candidate_answer=None, summary_json=None,
                   event=None, tokens_in=None, tokens_out=None, cost_cents=None) -> dict
mark_tool_started(conn, task_id, batch, call_id, exec_pid, worker_id, lease_epoch, *,
                  tool_name, args, pre_state=None) -> dict
commit_tool_result(conn, task_id, batch, call_id, worker_id, lease_epoch, *,
                   status, receipt, cursor=None, duration_ms=None, event=None) -> dict
commit_verification(conn, task_id, worker_id, lease_epoch, *, passed, output=None,
                    event=None) -> dict
pause_task(conn, task_id, worker_id, lease_epoch, reason, *, event=None) -> dict
resume_task(conn, task_id, worker_id, lease_epoch, *, event=None) -> dict
request_cancel(conn, task_id) -> bool
resolve_unknown(conn, task_id, call_id, decision, *, batch=None) -> dict
```

- 所有 repo 函数第一个参数都是 `conn`，不自行提交；写事务由调用方用 `with transaction(conn):` 控制。
- 租约：`claim_task` 认领 pending / 可自动恢复的 paused / 过期 running，成功返回新 epoch（每次 +1），不可认领返回 None；`heartbeat` 仅当前 worker+epoch 且 running 返回 True；其余写接口带 `worker_id + lease_epoch` 栅栏并要求状态匹配（除 `resume_task` 要求 paused 外，其余要求 running），条件不满足抛 `LeaseLost`；`request_cancel` 与 `resolve_unknown` 不带租约。
- `resolve_unknown`：仅 `paused(unknown_effect)` 且目标 call 无回执时允许；`success/error` 写人工回执，`retry` 置 pending；任务保持 paused，`pause_reason` 置 interrupted。
- `commit_verification` 未传 event 时按 `passed` 写 `verify_passed` / `verify_failed`。
- 本代无环境变量、无主循环改动。

### 验收

- `.venv\Scripts\python.exe -m pytest -q tests/test_store.py`：25 passed。
- `.venv\Scripts\python.exe -m pytest -q`：77 passed（52 基线 + 25 新增）。
- 覆盖：5 张数据表与 schema_version、外键、事务回滚、事件 seq/data、重复认领、过期接管、旧 epoch 写入 LeaseLost、heartbeat、commit_model_reply / commit_tool_result 原子性、pause/resume、resolve_unknown、验证事件。

### 遗留问题

- `schema_version` 只写入 1，迁移框架尚未实现；后续加表/字段时再补。
- `commit_verification` 目前只写 result（可选）和 verify_* 事件，证据表留给迭代 7。
- 本代未实现 engine/tick/心跳线程/文件锁/CLI；迭代 4 再用这些接口。

## 2026-12-24 · 迭代 3 加固（进入迭代 4 前）

- 带栅栏写接口补状态校验：`reserve_model_call`、`commit_model_reply`、`mark_tool_started`、`commit_tool_result`、`commit_verification`、`pause_task` 要求任务 `status=running`；`resume_task` 要求 `status=paused`；仍校验 `worker_id + lease_epoch`，条件不满足抛 `LeaseLost`。
- 新增 `get_snapshot_messages(conn, task_id, version=None, *, history=False) -> list[BaseMessage]`；repo 内使用 `message_to_dict` 序列化、`messages_from_dict` 反序列化。
- `tests/test_store.py` 增加：暂停后写接口被拒、`resume_task` 仅允许 paused、两个独立连接并发认领同一任务 10 轮每轮仅一个成功。
- 验收：`tests/test_store.py` 28 passed；全量 80 passed。

## 2026-12-25 · 迭代 4 完成（Tick 状态机、接管与断点续跑）

新增 `promise_pi/runtime/engine.py`、`lease.py`、`lock.py`；补齐 `store/repo.py` 的 `create_initial_snapshot`、`finish_step`、`fail_task` 与 `runtime/events.py` 的 `verify_pending`、`takeover_skipped`；`agent.run_task` 改为 Engine 兼容包装；`cli.py` 增加 `--resume`、`--resolve`、`--list`。数据库仍是 5 张数据表 + `schema_version`，`SCHEMA_VERSION` 保持 1，本代不改列、不做迁移；不改 `tools.py`、`runtime/state.py`。

### 文件

- `promise_pi/runtime/engine.py`：Engine、RunResult、Tick 状态机、消息重建、恢复与结果映射。
- `promise_pi/runtime/lease.py`：LeaseKeeper 独立心跳线程。
- `promise_pi/runtime/lock.py`：TaskLock、TaskLockHeld。
- `promise_pi/store/repo.py`、`store/__init__.py`、`runtime/events.py`：三个新接口与两个新事件。
- `promise_pi/agent.py`：保留旧 `run_task` 签名，内部改由 Engine 执行。
- `promise_pi/cli.py`：`--resume`、`--resolve`、`--list` 与显式权限模式要求。
- `tests/conftest.py` 与 `tests/test_engine_model.py`、`test_engine_tools.py`、`test_recovery.py`、`test_lock.py`、`test_lease.py`、`test_run_task_compat.py`、`test_cli.py`：迭代 4 测试。

### 主要变动

- **事务语义修正**：迭代 3 的“一次 Tick 一事务”在接入 Engine 后改为“每次状态提交原子，模型调用与工具执行不占数据库事务”。claim + turn 事件 + 初始快照、reserve + model_requested、commit_model_reply、mark_tool_started + tool_started、commit_tool_result + tool_finished、finish_step、pause_task、fail_task 各自使用短事务。
- **初始快照与消息模型**：claim 成功后创建 version=1 快照；`history_json` 存初始历史，`messages_json` 存本任务消息，`pending_calls_json` 存原始参数，`tool_calls` 存回执。`get_messages` 在 `await_tools` 时按 `pending_calls_json` 顺序用 success/error 回执补 `ToolMessage`，`finish_step` 保存完整消息并清空 pending/cursor。
- **执行权**：`LeaseKeeper` 使用独立 SQLite 连接、`threading.Event.wait` 和失败闭合；`TaskLock` 用 sha256 派生锁文件、操作系统级独占锁，进程退出自动释放。接管以“租约过期 + 拿到 TaskLock”为前提，租约未过期不强行接管。
- **恢复**：运行中工具无回执时，`list_dir` / `read` 且 `exec_pid` 已退出才重试；`exec_pid` 存活或其它工具一律置 `unknown` 并 `paused(unknown_effect)`，不重试、不补回执。`resolve_unknown` 之后任务可续跑。
- **CLI**：`--list` / `--resolve` 不要求 LLM；`--resume` 强制显式 `--permission-mode`，使用 `task.workspace` 和快照历史；锁空闲但租约未过期时打印等待并在到期后重试一次；Ctrl+C 返回 130。
- **兼容包装**：`run_task` 保持 `0/1` 返回码与历史追加规则；无工具回答仍是 `paused(approval_required)` 且返回 0；`[tool]` 输出仍由工具事件打印。
- **脱敏与事件**：事件在事务提交后发布，不写 prompt 正文、原始工具参数或完整回执；`event_sink` 的普通异常被忽略，`KeyboardInterrupt` 不吞。

### 冻结接口（后续迭代只依赖这里）

- **repo**：`create_initial_snapshot(conn, task_id, worker_id, lease_epoch, *, history, messages, event=None) -> dict`、`finish_step(conn, task_id, worker_id, lease_epoch, *, messages=None, event=None) -> dict`、`fail_task(conn, task_id, worker_id, lease_epoch, *, error=None, event=None) -> dict`。
- **事件**：新增 `verify_pending`、`takeover_skipped`；事件名只增不改。
- **Engine**：`Engine(conn, model, tools_map, *, db_path=None, worker_id, redactor=None, lease_seconds=None, lock_dir=None, max_model_calls=8, event_sink=None)`；`tick(task_id, lease_epoch)`、`run_to_completion(task_id, *, initial_history=None) -> RunResult`、`recover_on_startup() -> list[str]`、`get_messages(task_id)`、`get_model_messages(task_id)`；`default_db_path()` / `default_lock_dir()` / `default_lease_seconds()` 同时作为模块函数和 `Engine` 静态方法提供。
- **RunResult**：`kind`（`completed` / `paused` / `failed` / `lease_lost` / `lock_busy` / `not_claimable` / `not_found`）、`task_id`、`task`、`reason`、`answer`、`error`、`interrupted`。
- **锁与租约**：`TaskLock(lock_dir, task_id)` 的 `acquire(blocking=False)`、`release()`、上下文管理器；`TaskLockHeld`；`LeaseKeeper(task_id, worker_id, lease_epoch, lease_seconds, db_path, *, interval=None)` 的 `start()`、`stop()`、`lost`、`last_error`。
- **环境变量**：`PROMISE_HOME`（默认 `~/.promise`，DB 为 `{PROMISE_HOME}/promise.db`，锁目录为 `{PROMISE_HOME}/locks`）、`PROMISE_LEASE_SECONDS`（默认 30）。`permission_mode` 不入库。
- **CLI**：`--resume TASK_ID`（必须显式 `--permission-mode`）、`--resolve TASK_ID CALL_ID DECISION`（可选 `--batch N`）、`--list`；`--permission-mode` 普通模式缺省仍为 `workspace`。
- **兼容函数**：`run_task(model, tools_map, history, task, max_model_calls, *, redactor=None, workspace=None) -> int`。
- **测试基线**：迭代 1–3 的 80 项 + 迭代 4 新增 64 项，共 144 项；新增 `tests/conftest.py` 用 autouse fixture 把 `PROMISE_HOME` 指向 `tmp_path`。

### 验收

- `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`：144 passed。
- 跨进程锁用真实子进程验证：持有、进程终止后释放、两个进程竞争只有一个成功。
- 租约测试覆盖续租、慢工具期间持续续租、旧 epoch 失效和心跳数据库异常闭合；恢复测试覆盖模型回复已落盘、回执已落盘、写入无回执、只读重试、写工具 unknown、`resolve_unknown` 和写工具执行中 Ctrl+C。
- 真实模型 CLI 冒烟：在临时工作区执行“只回复 OK”的任务成功，`--list` 显示任务为 `paused(await_verify, approval_required)`，CLI 返回 0；使用临时 `PROMISE_HOME`，未污染用户目录。
- 自动测试不访问真实网络、不执行破坏性命令。

### 遗留问题

- 启动恢复是手动的：CLI 不自动调用 `recover_on_startup`；它只返回候选，不 claim。
- 崩溃接管有延迟：必须以租约过期为前提（默认最长 30 秒）；`--resume` 会等待并自动重试一次，不在租约有效期内强行接管。
- `permission_mode` 不入库：`--resume` 必须显式传入；系统提示仍来自创建时快照，传与创建时不一致的模式由用户保证。
- 心跳失败闭合：心跳线程遇到数据库异常立即停止续租，不做瞬时重试；任务保持 `running`，由租约到期后的新进程接管。
- 写工具执行中 Ctrl+C：任务先 `paused(interrupted)`、工具保留 running；下一次 `--resume` 才落 `paused(unknown_effect)` 并等待 `--resolve`。
- `exec_pid` 是 Engine 进程 PID；真实 `shell` 子进程树存活判断与回收留到迭代 10。
- 工具参数明文落盘：`pending_calls_json` / `tool_calls.args_json` 保存执行所需原始参数，`PROMISE_HOME` 应按敏感目录保护。
- 仅支持文件型 SQLite（心跳线程使用独立连接）；`:memory:` 不适用。
- `approval_required` 仍是占位：无工具回答在迭代 4 先暂停，真实证据验收与 `completed` 在迭代 7。
- `max_model_calls` 仍是默认 8 的每轮上限；最后一轮返回工具调用时不执行该批工具，迭代 5 再改为默认无限。
- 无流式输出、无自动进程树回收、无 schema 迁移框架；`--cwd` 在 `--resume` 下被忽略；`--resolve` 的 `call_id` 不唯一时必须用 `--batch`。

## 2026-12-26 · 迭代 5 完成（动态预算、取消、用户干预与最小停滞检测）

新增 `promise_pi/runtime/stagnation.py`、`tests/test_budget.py`、`tests/test_stagnation_min.py`；修改 `runtime/engine.py`、`store/repo.py`、`store/__init__.py`、`agent.py`、`cli.py` 及现有测试。数据库仍是 5 张数据表 + `schema_version`，`SCHEMA_VERSION` 保持 1；不改 `tools.py`、`runtime/state.py`。

### 文件

- `promise_pi/runtime/stagnation.py`：`ToolStep`、`StagnationHit`、稳定指纹与最小停滞判定。
- `promise_pi/runtime/engine.py`：默认开放预算、用量与费用累计、取消检查点、工具回执/取消/停滞同事务提交、`RunResult` 新字段。
- `promise_pi/store/repo.py`、`store/__init__.py`：`cancel_task`、`cancel_paused_task` 与导出。
- `promise_pi/agent.py`：`run_task` 预算参数、任务 ID/统计输出、取消/预算/停滞提示。
- `promise_pi/cli.py`：预算参数、`--log`、`--cancel`、`--list` 新列。
- `tests/test_budget.py`、`tests/test_stagnation_min.py`：迭代 5 新测试；`tests/test_cli.py`、`test_store.py`、`test_engine_model.py`、`test_run_task_compat.py` 同步更新。

### 主要变动

- **预算默认开放**：`Engine`、CLI 的 `max_model_calls` 默认 `None`；环境变量或显式参数才启用。预算检查只在 `await_model` 开头、`reserve_model_call` 之前执行，并重新读取最新 `tasks` 行；顺序为 `model_calls → steps → tokens → cost_cents → runtime`。触界在同一个短事务中提交 `pause_task(budget)`、`turn_paused`、`budget_exceeded`，`data` 含 `kind/used/limit`。
- **用量与费用**：从 `usage_metadata` 或 `response_metadata["token_usage"]` 读取 input/output；只有成功提交的模型回复才累计。`commit_model_reply` 仍写绝对值，由 Engine 先读当前值再加本次增量。费率用 Decimal 从字符串解析，“分 / 1K tokens”，输入与输出费用合并后按 `ROUND_HALF_UP` 单次舍入到整数分；未配置费率为 0。
- **取消**：每个检查点重新查询 `cancel_requested`，不使用 tick 开头缓存的 task 字典；取消优先于预算和停滞。`cancel_task` 带 worker+epoch、只允许 running；`cancel_paused_task` 是用户动作、只允许 paused。工具结果提交时，回执、`tool_finished`、取消检查和停滞检查在同一事务；取消命中时保留回执只落 `cancelled`。
- **停滞**：两条规则 `repeat_error`（错误规则优先）与 `repeat_call`；SHA-256 + 规范化 JSON，跨进程稳定；Engine 用脱敏后的回执文本、`exit_code=None`，不解析独立退出码。命中时回执/`tool_finished`、`pause_task(stagnation)`、`turn_paused`、`stagnation_detected` 同事务；本次运行不执行剩余工具，`--resume` 从剩余工具继续，复用已有回执时不重复判定。
- **CLI**：新增 `--log TASK_ID`、`--cancel TASK_ID` 与 `--max-steps/--max-tokens/--max-cost-cents/--max-runtime`；只读/人工模式不要求 LLM，预算参数与只读模式同用时报错。`--list` 增加 tokens/cost 列。`--cancel` 对 running/pending 只写请求，对 paused 直接取消，对 `unknown_effect` 先打印警告，终态只报告状态。
- **兼容包装**：`run_task` 保留位置参数 `max_model_calls` 与 0/1 语义，增加可选预算关键字；任务创建后打印 `task_id`，结束后打印状态与 model_calls/tokens 统计；取消返回 1。

### 冻结接口（后续迭代只依赖这里）

```text
Engine(conn, model, tools_map, *, db_path=None, worker_id, redactor=None,
       lease_seconds=None, lock_dir=None, max_model_calls=None, event_sink=None,
       max_steps=None, max_tokens=None, max_cost_cents=None, max_runtime=None,
       stagnation_repeat=None, cost_input_cents_per_1k=None,
       cost_output_cents_per_1k=None)

RunResult: kind（新增 cancelled）、task_id、task、reason、answer、error、
           interrupted、budget_kind、stagnation_kind

cancel_task(conn, task_id, worker_id, lease_epoch, *, event=None) -> dict
cancel_paused_task(conn, task_id, *, event=None) -> dict

run_task(model, tools_map, history, task, max_model_calls, *, redactor=None,
         workspace=None, max_steps=None, max_tokens=None, max_cost_cents=None,
         max_runtime=None) -> int
```

- **环境变量**：`PROMISE_MAX_MODEL_CALLS`、`PROMISE_MAX_STEPS`、`PROMISE_MAX_TOKENS`、`PROMISE_MAX_COST_CENTS`、`PROMISE_MAX_RUNTIME`、`PROMISE_STAGNATION_REPEAT`（默认 3）、`PROMISE_COST_INPUT_CENTS_PER_1K`、`PROMISE_COST_OUTPUT_CENTS_PER_1K`。
- **事件 data**：`budget_exceeded` 含 `kind/used/limit`；`stagnation_detected` 含 `kind/signature/count`；`turn_cancelled` 含 `reason="cancelled"`。事件名只增不改，本代未新增事件类型。
- **CLI**：`--log TASK_ID`、`--cancel TASK_ID`、`--max-model-calls`（默认 `None`）、`--max-steps`、`--max-tokens`、`--max-cost-cents`、`--max-runtime`。
- **测试基线**：迭代 1–4 的 144 项 + 迭代 5 新增 41 项，共 185 项；测试仍用假模型与临时数据库，不访问真实网络。

### 验收

- `.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider`：185 passed。
- 覆盖：默认不限连续 20 轮模型/工具循环；max_model_calls 在当前工具批次后暂停；steps/tokens/cost/runtime 触界；两次回复 tokens/cost 累计、无 usage、取消/无效回复不累计、Decimal 合并舍入；跨连接取消在模型/工具调用中生效且保留回执；预算/取消读取最新 DB；取消 running/paused/pending/terminal 分支；`--log` 按 seq 输出；停滞 repeat_call/repeat_error、不同参数不误判、命中后剩余工具不运行、resume 不重判旧窗口、事务回滚、取消优先；SHA-256 在不同 `PYTHONHASHSEED` 下稳定。

### 已知限制 / 遗留

- 预算检查点只在下一模型请求前；已经产生的最终回答不因 tokens/cost 越界丢弃。
- 模型不返回 usage、取消或无效回复不提交 usage；这些调用仍计 `model_calls`，费用统计会少算。
- 没有 `tool_calls` 预算，单批工具数量不设上限；`shell` 可启动子进程/递归脚本，父任务预算不覆盖，进程树回收与执行隔离留到迭代 10。
- 停滞只做同错误/同调用的连续规则，不做无进展或跨 Turn 判断；本代不自动重规划。
- 取消是协作式的，不杀正在执行的工具；running 依赖执行者在下一次安全边界处理，没有执行者时需等租约过期。
- `paused(unknown_effect)` 上的 `--cancel` 会放弃未确认副作用，CLI 只打印警告；pending 取消要等任务启动后才落 cancelled。
- CLI 仍不自动调用 `recover_on_startup`；无流式输出、无 schema 迁移框架、`permission_mode` 不入库；`approval_required` 仍是占位。
