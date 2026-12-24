# 迭代 3 迭代稿：SQLite 持久化与执行权基础

> 来源：`docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` 第 3 行 + v3 手册迭代 3（素材库）+ 迭代 2 iterlog 冻结接口。
> 前置：迭代 2 完成（`promise_pi/runtime/state.py`、`events.py`、`__init__.py`）。本代只新增 `store/` 与测试，不改 `agent.py` / `cli.py` / `tools.py`，不写 `engine.py` / `lease.py` / `lock.py`。
> 性质：本次迭代的唯一权威稿；细节若与 v3 手册冲突，以本文件为准。收尾后归档，不再回改。
> 关键决策见文末「本稿采用的关键决策」；本代已完成实现与验收。

## 提示词（整段复制给 AI）

```
【项目约束（每次迭代都带上）】
1. 只增量修改，不重写 agent.py / tools.py 核心实现，原函数签名与 CLI 用法保持兼容。
2. 新能力放独立文件/目录，尽量不改核心文件；旧用法与 tests/test_smoke.py 必须继续通过。
3. 只做指定的一步，不顺手实现后续步骤，不换框架或无关模块。
4. 配置、密钥、阈值走环境变量，禁止硬编码；密钥、提示词正文、完整文件内容不得写进日志和事件。
5. 新增行为配 pytest 单测；用假模型 / 替身执行器，不发真实网络请求，不执行破坏性命令。
6. 数据库写入事务一致：状态、事件、快照/回执同事务提交，失败全回滚。
7. 完成后输出：①改动文件清单 ②核心实现思路（≤5 条）③测试命令与预期结果 ④已知局限与边界。

本次迭代目标：
新增 promise_pi/store/__init__.py、db.py、repo.py 与 tests/test_store.py，用内置 sqlite3 实现五类数据表、事务接口、心跳租约与执行权栅栏。本代不接主循环，不改 agent.py / cli.py / tools.py，不写 engine.py / lease.py / lock.py，不引入环境变量（数据库路径由调用方传入）。

具体要求：
1. db.py：
   - connect(path) -> sqlite3.Connection：打开/创建 SQLite 文件；WAL、synchronous=NORMAL、foreign_keys=ON、busy_timeout=5000；row_factory=sqlite3.Row；isolation_level=None。
   - init_db(path) -> None：建表并写入 schema_version=1，可重复调用。
   - transaction(conn) 上下文管理器：BEGIN IMMEDIATE，正常提交、异常回滚。
2. 表结构（建表 DDL；字段名固定，-- 开头是注释；文本用 TEXT、计数用 INTEGER、时间用 UTC ISO8601 TEXT）：
   CREATE TABLE IF NOT EXISTS schema_version (
       version INTEGER PRIMARY KEY                 -- 当前表结构版本，本代写入 1
   );

   CREATE TABLE IF NOT EXISTS sessions (
       session_id          TEXT PRIMARY KEY,       -- 会话 ID
       title               TEXT,                   -- 会话标题
       status              TEXT NOT NULL,          -- SessionStatus：active/paused/closed
       goal_id             TEXT,                   -- 预留：Goal 表建立后关联
       pending_user_input  INTEGER NOT NULL DEFAULT 0,  -- 预留：是否有待处理用户输入
       no_progress_turns   INTEGER NOT NULL DEFAULT 0,  -- 预留：连续无进展 Turn 数
       created_at          TEXT NOT NULL,          -- 创建时间（UTC ISO8601）
       updated_at          TEXT NOT NULL           -- 最近更新时间
   );

   CREATE TABLE IF NOT EXISTS tasks (
       task_id             TEXT PRIMARY KEY,       -- Turn/Task ID
       prompt              TEXT NOT NULL,          -- 用户任务文本
       workspace           TEXT NOT NULL,          -- 工作区路径
       status              TEXT NOT NULL,          -- TaskStatus：pending/running/paused/completed/failed/cancelled
       phase               TEXT,                   -- TaskPhase：await_model/await_tools/await_verify
       pause_reason        TEXT,                   -- PauseReason；运行中为空
       session_id          TEXT NOT NULL REFERENCES sessions(session_id),  -- 所属会话
       goal_id             TEXT,                   -- 预留：所属 Goal
       turn_index          INTEGER NOT NULL DEFAULT 0,  -- 预留：会话内 Turn 序号
       model_calls         INTEGER NOT NULL DEFAULT 0,  -- 模型调用次数统计
       step_count          INTEGER NOT NULL DEFAULT 0,  -- 已完成 step 数
       tokens_in           INTEGER NOT NULL DEFAULT 0,  -- 输入 token 累计
       tokens_out          INTEGER NOT NULL DEFAULT 0,  -- 输出 token 累计
       cost_cents          INTEGER NOT NULL DEFAULT 0,  -- 费用累计（分）
       verify_command      TEXT,                   -- 预留：验证命令
       task_type           TEXT,                   -- 预留：任务类型
       cancel_requested    INTEGER NOT NULL DEFAULT 0,  -- 用户是否请求取消
       result              TEXT,                   -- 最终结果/回答
       worker_id           TEXT,                   -- 当前租约持有者
       lease_epoch         INTEGER NOT NULL DEFAULT 0,  -- 执行权 epoch，认领时 +1
       heartbeat_at        TEXT,                   -- 最近心跳时间
       lease_expires_at    TEXT,                   -- 租约过期时间
       created_at          TEXT NOT NULL,
       updated_at          TEXT NOT NULL
   );

   CREATE TABLE IF NOT EXISTS events (
       event_id        INTEGER PRIMARY KEY AUTOINCREMENT,  -- 全局事件序号
       session_id      TEXT REFERENCES sessions(session_id),  -- 所属会话
       task_id         TEXT REFERENCES tasks(task_id),        -- 所属 Turn/Task
       goal_id         TEXT,                                  -- 所属 Goal（预留）
       seq             INTEGER,                               -- 任务内事件序号；非任务事件为 NULL
       event_type      TEXT NOT NULL,                         -- EventType 的值
       summary         TEXT,                                  -- 事件摘要
       data_json       TEXT NOT NULL DEFAULT '{}',            -- make_event 的 data，JSON 文本
       duration_ms     INTEGER,                               -- 可选耗时（毫秒）
       tokens          INTEGER,                               -- 可选 token 数
       created_at      TEXT NOT NULL,                         -- 事件时间（UTC ISO8601）
       UNIQUE (task_id, seq)                                  -- 同一任务内 seq 唯一
   );

   CREATE TABLE IF NOT EXISTS task_snapshots (
       task_id             TEXT NOT NULL REFERENCES tasks(task_id),  -- 所属 Turn/Task
       version             INTEGER NOT NULL,   -- 快照版本，从 1 递增
       phase               TEXT,               -- 快照时的 TaskPhase
       history_json        TEXT,               -- 历史消息 JSON
       messages_json       TEXT,               -- 本轮消息 JSON
       pending_calls_json  TEXT,               -- 未完成工具调用 JSON
       cursor              TEXT,               -- 执行游标
       candidate_answer    TEXT,               -- 候选回答
       summary_json        TEXT,               -- 预留：上下文摘要
       created_at          TEXT NOT NULL,
       UNIQUE (task_id, version)
   );

   CREATE TABLE IF NOT EXISTS tool_calls (
       task_id         TEXT NOT NULL REFERENCES tasks(task_id),  -- 所属 Turn/Task
       batch           INTEGER NOT NULL,   -- 第几批工具调用
       call_id         TEXT NOT NULL,      -- LangChain tool_call id
       tool_name       TEXT NOT NULL,      -- 工具名
       args_json       TEXT NOT NULL,      -- 调用参数 JSON
       pre_state       TEXT,               -- 预留：执行前状态
       exec_pid        INTEGER,            -- 执行中的进程号
       status          TEXT NOT NULL,      -- pending/running/success/error/unknown 等
       receipt_json    TEXT,               -- 工具回执 JSON
       duration_ms     INTEGER,            -- 耗时（毫秒）
       UNIQUE (task_id, batch, call_id)
   );
3. 执行权栅栏（必须）：
   - 新增 LeaseLost 异常；claim_task(conn, task_id, worker_id, lease_seconds) -> int | None：
     pending，或 pause_reason 非空且 can_auto_resume 为真的 paused，或 lease_expires_at < now 的 running，
     可被认领；同一事务内 lease_epoch+1、status='running'、pause_reason=NULL、写 worker_id/heartbeat_at/lease_expires_at，
     返回新 epoch；不可认领返回 None。
   - 其后所有写接口（reserve_model_call、commit_model_reply、mark_tool_started、commit_tool_result、
     commit_verification、pause_task、resume_task）都带 worker_id + lease_epoch；SQL 带
     AND worker_id=? AND lease_epoch=?；影响 0 行回滚并抛 LeaseLost。
   - heartbeat(conn, task_id, worker_id, lease_epoch, lease_seconds) -> bool：仅当前 worker+epoch 且
     status='running' 时更新并返回 True，否则返回 False。
   - list_expired_leases(conn, now) -> list：返回 status='running' 且 lease_expires_at < now 的任务行。
4. repo.py 接口（所有函数第一个参数是 conn，不自行提交；调用方用 with transaction(conn) 控制事务边界）：
   - create_session(conn, session_id, title=None)、get_session(conn, session_id)、
     create_turn(conn, task_id, session_id, prompt, workspace, turn_index=0)、
     get_task(conn, task_id)、list_tasks(conn, session_id=None, status=None)、
     list_events(conn, *, task_id=None, session_id=None, goal_id=None)、
     append_event(conn, event, *, task_id=None, session_id=None, goal_id=None,
                  summary=None, duration_ms=None, tokens=None)。
   - 读取辅助：get_snapshot(conn, task_id, version=None)、get_latest_snapshot(conn, task_id)、
     get_tool_call(conn, task_id, batch, call_id)、list_tool_calls(conn, task_id, *, batch=None, status=None)。
   - append_event 的 event 是 runtime.events.make_event 返回的字典（type/ts/data）；
     有 task_id 时在事务内分配 seq（该任务 MAX(seq)+1），否则 seq 为 NULL；type 存 event_type，
     ts 存 created_at，data 存 data_json。
   - commit_model_reply（单事务：快照+事件+任务字段）、mark_tool_started（写 exec_pid 等）、
     commit_tool_result（回执+游标+事件；status ∈ success|error|unknown）、
     commit_verification（可选写 result；未传 event 时按 passed 写 verify_passed/verify_failed）、
     pause_task、resume_task、request_cancel、resolve_unknown。
   - request_cancel(conn, task_id) 仅置 cancel_requested=1，不带 worker_id/lease_epoch（用户动作）。
   - 消息用 langchain_core.messages.message_to_dict / messages_from_dict；时间统一 UTC ISO8601。
5. resolve_unknown(conn, task_id, call_id, decision)（decision ∈ success|error|retry）：
   - 仅当任务处于 paused 且 pause_reason='unknown_effect'、目标 tool_call 无回执时允许；
   - success/error：写入人工回执并把该 tool_call 置为 success/error；
   - retry：把该 tool_call 重置为 pending 并清空回执；
   - 任务保持 paused，pause_reason 置为 'interrupted'（可自动恢复）；
   - 不带 worker_id / lease_epoch。
6. tests/test_store.py：
   - 5 张数据表与 schema_version 存在，sessions 可写、tasks.session_id 非空；
   - 事件 seq 递增、同事务失败全部回滚、data_json 保留原始 data；
   - commit_model_reply / commit_tool_result 的快照与事件、回执与事件同生同灭；
   - claim_task 未过期重复认领返回 None、过期 running 可接管且 epoch 再 +1；
   - 旧 worker 持旧 epoch 调 commit_tool_result / pause_task 抛 LeaseLost 且库无变化；
   - heartbeat 仅当前 worker+epoch 返回 True；
   - resolve_unknown 后 pause_reason=='interrupted'，retry 后 tool_call 回到 pending；
   - 全部用 tmp_path 临时数据库，不连网络、不执行真实命令。
7. 只做本步：不写 engine.py / lease.py / lock.py，不改 cli.py / agent.py / tools.py，
   不提前实现 Goal、预算、取消循环、上下文压缩。
```

## 验收（自己跑，不看 AI 自述）

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_store.py
.\.venv\Scripts\python.exe -m pytest -q
```

- 新测试和迭代 1、2 的回归全部通过。
- 5 张数据表、schema_version、事务回滚、事件 seq、租约栅栏、`LeaseLost`、`resolve_unknown` 均覆盖。
- 抽查：重复 `claim_task` 返回 `None`；过期 `running` 接管后 `lease_epoch` 再 +1；旧 epoch 写入抛 `LeaseLost` 且数据库无变化；`resolve_unknown(..., "retry")` 后 `pause_reason == "interrupted"`。

## 收尾

1. `git commit -m "迭代3 —— SQLite 持久化与执行权基础"`；
2. `docs/精简版本设计文档/iterlog.md` 追加迭代 3 一节，冻结以下接口（后一代只依赖这里）：
   - 文件：`promise_pi/store/__init__.py`、`db.py`、`repo.py`、`tests/test_store.py`；
   - 表与字段（含预留字段）、`schema_version` 初值；
   - 公开名称：`LeaseLost`、`connect`、`init_db`、`transaction`、`claim_task`、`heartbeat`、`list_expired_leases`、repo 接口清单；
   - `resolve_unknown` 的完整语义与 `request_cancel` 不带租约的约定；
   - 明确本代无环境变量、无主循环改动；
   - 遗留问题（如果有）。
3. 更新路线图「状态」列：迭代 3 → 完成。

## 本稿采用的关键决策

1. **事件表**：使用通用 `events`（`session_id` / `task_id` / `goal_id` 可空，任务事件保留 `seq`），不改回 v3 的 `task_events`。
2. **事件 data**：保留 `data_json`，并保留 `summary` / `duration_ms` / `tokens` 列。
3. **数据库路径**：本代不引入环境变量，`connect` / `init_db` 接收显式路径；`PROMISE_HOME` 和 CLI 接线留到迭代 4。
4. **事务风格**：所有 repo 函数接收 `conn` 且不自行提交，由调用方用 `with transaction(conn)` 控制事务边界；`transaction` 使用 `BEGIN IMMEDIATE`。
5. **`resolve_unknown`**：只有 `paused(unknown_effect)` 且目标 call 无回执时可调用；`success/error` 写人工回执，`retry` 重置 `pending`；任务保持 `paused`，`pause_reason → interrupted`。
