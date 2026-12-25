# 迭代 4 迭代稿：Tick 状态机、接管与断点续跑

> 来源：`docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` 第 4 行 + v3 手册迭代 4（素材库）+ 迭代 2 / 迭代 3 iterlog 冻结接口。
> 前置：迭代 3 完成（`store/`、`LeaseLost`、租约栅栏）。本代新增 engine / lease / lock，改 `agent.py`、`cli.py`、`store/repo.py`、`runtime/events.py`；不改 `tools.py`，不写 sandbox、context、goal。
> 性质：本次迭代的唯一权威稿；细节若与 v3 手册冲突，以本文件为准。收尾后归档，不再回改。

## 已确认的决策（2026-12-25）

1. **多轮 CLI 用方案 B**：每次 `run_task` 新建 Session + Turn；历史只保存在 CLI 内存里，不跨 Turn 从数据库继承。
2. **新增接口与事件**：接受 `finish_step`、`event type` 的 `verify_pending`、`takeover_skipped`。
3. **事务边界**：接受“每次状态提交一个短事务”，不把模型/工具调用放进数据库事务。
4. **`permission_mode` 不入库**：`--resume` 必须显式传 `--permission-mode`；让恢复时的权限模式与创建时一致由用户保证；入库和迁移留到后续。

## 本稿采用的关键决策

- **新增 `fail_task`**：v3 验收要求“无效回复 → failed”，迭代 3 没有终态写入接口，本代补 `fail_task`（只做 running → failed）。
- **`run_task` 增加可选 `workspace` 参数**：旧调用不变，默认 `Path.cwd()`；CLI 传入 `--cwd` 解析后的工作区，保证 `--resume` 能找回工作区。
- **`Engine` 类**：持有 `conn / model / tools_map / db_path / worker_id / redactor / lease_seconds / lock_dir / max_model_calls`，方法 `tick`、`run_to_completion`、`recover_on_startup`。
- **心跳线程用独立 SQLite 连接**：SQLite 连接默认不能跨线程共用；LeaseKeeper 自己 `connect(db_path)`。
- **Windows 进程存活检查**：Windows 用 `ctypes` 的 `OpenProcess` / `GetExitCodeProcess`，POSIX 才用 `os.kill(pid, 0)`；不能直接在 Windows 上用 `os.kill(pid, 0)`。
- **恢复入口语义**：`recover_on_startup` 只做接管与安全判定，**不执行工具、不补回执**；返回被接管的 task_id 列表。本代 CLI 不自动调用它；`--resume` 通过 `run_to_completion` 接管并续跑。
- **失败/暂停语义**：无效回复 → `fail_task`；模型请求异常 → `pause_task(interrupted)`；达到 `--max-model-calls` → `pause_task(budget)`；无工具调用 → `pause_task(approval_required)` + `verify_pending`，本代不置 `completed`。
- **事务**：`reserve_model_call`、`commit_model_reply`、`mark_tool_started`、`commit_tool_result`、`finish_step`、`pause_task`、`fail_task` 各自放在短事务里；模型调用和工具执行不持有事务。
- **脱敏**：继承迭代 1 的 `SecretRedactor`；模型消息、会话历史、事件、终端输出脱敏。执行所需的原始工具参数只放在 `pending_calls_json` / `tool_calls.args_json` 等内部状态，不进入模型可见文本和事件。
- **`max_model_calls`**：迭代 4 继续保留 CLI 的 `--max-model-calls` 默认 8；达到上限暂停为 `budget`，迭代 5 再改成默认无限、可选配置。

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
新增 promise_pi/runtime/engine.py、lease.py、lock.py 与对应测试；补齐 store/repo.py 的 finish_step、fail_task 和 runtime/events.py 的 verify_pending、takeover_skipped；把 agent.run_task 改成 engine 兼容包装；cli.py 增加 --resume/--resolve/--list。保持 tests/test_smoke.py、test_permission_modes.py、test_redaction.py 通过。

具体要求：
1. 事件与 repo 补齐：
   - runtime/events.py：新增 EventType.verify_pending、EventType.takeover_skipped；事件名只新增，不改名、不删除。
   - store/repo.py 新增并导出：
     * finish_step(conn, task_id, worker_id, lease_epoch, *, event=None) -> dict：
       要求当前 worker+epoch 且 status=running；step_count+1，phase=await_model，
       若存在最新快照则把 pending_calls_json 置为 '[]'、cursor 置为 NULL；可选追加事件。
     * fail_task(conn, task_id, worker_id, lease_epoch, *, error=None, event=None) -> dict：
       要求当前 worker+epoch 且 status=running；status='failed'、pause_reason=NULL、
       result=error（如提供）；可选追加事件。
     * 更新 store/__init__.py 导出；更新 tests/test_store.py 覆盖这两个接口。
2. runtime/lock.py：
   - TaskLock(lock_dir, task_id)：锁文件名由 task_id 安全派生（不要直接拼路径）；锁目录不存在则创建。
   - acquire(blocking=False) -> bool、release()、上下文管理器；拿不到锁返回 False，不抛异常；
     POSIX 用 fcntl.flock(LOCK_EX|LOCK_NB)，Windows 用 msvcrt.locking(LK_NBLCK/LK_UNLCK)；
     锁文件至少 1 字节；release 不删除锁文件（避免删除竞态）。
   - 提供 TaskLockHeld 异常；上下文管理器拿不到锁时抛它。
3. runtime/lease.py：
   - LeaseKeeper(task_id, worker_id, lease_epoch, lease_seconds, db_path, *, interval=None)：
     后台守护线程；interval 默认 lease_seconds/3；线程内自己 connect(db_path)，不共用主线程连接；
     每次心跳用 transaction(conn) 调 repo.heartbeat；返回 False 或抛 LeaseLost 时置 lost 并退出线程；
     start()、stop()（stop 要 signal + join，可重复调用）、lost 属性；线程结束时关闭连接。
4. runtime/engine.py：
   - Engine(conn, model, tools_map, *, db_path, worker_id, redactor=None, lease_seconds=None,
     lock_dir=None, max_model_calls=None)；默认从 PROMISE_HOME / PROMISE_LEASE_SECONDS 解析
     db_path、lock_dir、lease_seconds；PROMISE_HOME 默认 ~/.promise，DB 为 {PROMISE_HOME}/promise.db，
     锁目录为 {PROMISE_HOME}/locks；lease 默认 30 秒。提供 default_db_path()/default_lock_dir()/
     default_lease_seconds()。redactor 默认 SecretRedactor。
   - tick(task_id, lease_epoch, *, initial_history=None)：
     * 开头检查当前 LeaseKeeper.lost；已 lost 就停止。
     * await_model：优先用最新快照的 history_json + messages_json 构造消息；无快照时用 initial_history +
       task.prompt。达到 max_model_calls 时 pause_task(budget) + turn_paused，停止。
       同一事务 reserve_model_call + append model_requested；model.invoke（tracing_context(enabled=False)）。
       沿用 finish_reason/invalid_tool_calls/缺失 ID/批内重复 ID 校验：
       无效回复 → fail_task（turn_failed）并停止；模型请求异常 → pause_task(interrupted)（turn_paused）并停止。
       对 reply 应用 redactor 得到 safe_reply；无工具调用 →
       commit_model_reply(phase=await_verify, candidate_answer=safe_reply.text, messages=[...safe_reply],
       event=model_replied)；有工具调用 → commit_model_reply(phase=await_tools, pending_calls=[...],
       event=model_replied)。pending_calls 每项含 batch（= 当前 step_count）、call_id、tool_name、args
       （执行所需原始参数；消息/事件里用脱敏后的值）。
     * await_tools：读最新快照 pending_calls，按 batch/call_id 处理：
       已有 success/error 回执 → 复用，不再执行；
       running 且无回执 → 按恢复规则：exec_pid 存活或工具为 write/edit/shell → 置 unknown 并 pause(unknown_effect)；
       list_dir/read 且 exec_pid 不存活 → 允许重试；
       无记录/pending → mark_tool_started（同事务 append tool_started）、执行工具（tracing disabled；
       异常转 error 回执）、commit_tool_result（success/error + 脱敏 receipt + cursor + tool_finished 事件）；
       全部完成后 finish_step。任一 LeaseLost 立即停止，不再写库、不再执行下一个工具。
     * await_verify：pause_task(approval_required) + turn_paused，并追加 verify_pending；不置 completed；
       打印候选回答（保留现有 CLI 输出）。
   - run_to_completion(task_id, *, initial_history=None) -> dict | None：
     先 TaskLock.acquire(blocking=False)；失败返回 None。先读 task，再 claim_task；
     按认领前状态追加 turn_started / turn_resumed / lease_taken_over（与 claim 同事务）。
     启动 LeaseKeeper，循环 tick 到任务不再 running 或 lease.lost；finally 停止心跳、释放锁；返回最终 task 行。
   - recover_on_startup() -> list[str]：
     list_expired_leases；每个先拿 TaskLock：拿不到写 takeover_skipped 事件、跳过、不接管；
     拿到则 claim_task（epoch+1）并写 lease_taken_over；扫描 status=running 且无回执的 tool_calls：
     exec_pid 存活或工具为 write/edit/shell → 置 unknown 并 pause(unknown_effect)；
     list_dir/read 且 exec_pid 不存活 → 保持可重试；已有 success/error 回执复用。
     接管/判定阶段绝不执行工具、不补回执；返回被接管的 task_id 列表。
   - Windows 上用 ctypes OpenProcess/GetExitCodeProcess 判断 pid；POSIX 才用 os.kill(pid, 0)。
   - 脱敏：模型消息、事件、终端输出用 redactor；执行所需原始参数只放 pending_calls_json / tool_calls.args_json；
     工具回执存脱敏版本。恢复时用最新快照 messages_json + tool_calls 回执补出 ToolMessage。
5. agent.run_task 兼容包装：
   - 签名：run_task(model, tools_map, history, task, max_model_calls, *, redactor=None, workspace=None) -> int。
   - 每次调用新建 Session + Turn（方案 B）：uuid；redactor.text(task) 存 prompt；
     create_session + session_created 事件 + create_turn + turn_created 事件在同一事务；workspace 默认 Path.cwd()。
   - 用默认数据库路径创建 Engine 并 run_to_completion(task_id, initial_history=history)；
     运行结束后若有快照，history.extend(get_snapshot_messages(conn, task_id))（脱敏后的消息）。
   - 返回 0 当任务最终 paused(approval_required) 且有候选回答；模型异常、无效回复、达到上限、其他暂停/失败返回 1。
   - 保留回答输出、[tool] 输出、模型错误提示；Ctrl+C 时由 engine 暂停并打印 task_id。
   - 继续使用 tracing_context(enabled=False) 与 redactor；旧调用方式不变。
6. cli.py：
   - 新增 --resume TASK_ID、--resolve TASK_ID CALL_ID DECISION（DECISION ∈ success|error|retry）、--list；
     三者互斥，且与位置参数 task 互斥。
   - --list：不要求 LLM 配置；连接默认 DB，打印 task_id / status / phase / step_count / model_calls / updated_at。
   - --resolve：不要求 LLM 配置；调用 repo.resolve_unknown；打印结果；失败打印原因并返回 1。
   - --resume：要求显式 --permission-mode（argparse 默认 None；普通模式缺省仍为 workspace）；使用 task.workspace、
     task 的 prompt/快照；构建 tools/system_prompt/model；Engine.run_to_completion；打印 task_id/状态；
     锁被持有时提示；Ctrl+C 暂停并返回 130。
   - 普通模式保留现有交互：--cwd、--permission-mode（缺省 workspace）、--command-timeout、
     --max-model-calls（默认 8）、history 仍在内存；run_task 传入 workspace=当前 workspace。
   - 不传任务时，不初始化 DB、不创建模型调用；保留 /exit、EOF、BOM 处理；
     保留模型配置错误的中文脱敏提示。
7. tests：
   - tests/conftest.py：autouse fixture 把 PROMISE_HOME 指向 tmp_path（隔离旧测试，避免写用户目录）。
   - 新增 tests/test_engine_model.py：正常回答、无工具调用 → paused(approval_required) + candidate_answer；
     无效回复 → failed；模型异常 → paused(interrupted)；达到 max_model_calls → paused(budget)。
   - 新增 tests/test_engine_tools.py：两轮工具调用 → await_tools；同一任务 tick 两次同一工具只执行一次；
     工具异常落 error 回执；LeaseLost 后不执行下一个工具。
   - 新增 tests/test_recovery.py：四个恢复窗口（模型回复已落盘 / 工具回执已落盘 / 写入已发生回执未落盘 →
     paused(unknown_effect) / 进程被杀后 running 过期可接管）；旧进程仍持锁 → takeover_skipped；
     exec_pid 存活 → unknown 不重试不补回执；exec_pid 已退出且只读 → 可重试；write/edit/shell → unknown；
     resolve_unknown(retry) 后可 resume，未解除时 resume 被拒。
   - 新增 tests/test_lock.py：两个进程抢同一任务锁仅一个成功；持锁进程被杀后另一个能拿到。
   - 新增 tests/test_lease.py：心跳线程会续租；旧 epoch/租约失效时 lost；慢工具期间心跳仍续租。
   - tests/test_state.py 的 REQUIRED_EVENTS 补 verify_pending、takeover_skipped；
     tests/test_store.py 补 finish_step / fail_task 用例。
   - 旧 tests/test_smoke.py、test_permission_modes.py、test_redaction.py 必须继续通过；
     run_task 的消息、历史、返回码、脱敏行为不变。
8. 只做本步：不改 tools.py、不改 runtime/state.py、不加数据库列、不做 schema 迁移、不写 sandbox/context/goal。
```

## 验收（自己跑，不看 AI 自述）

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

- 全量测试通过（旧测试 + 新增测试）。
- 重点抽查：
  - 假模型两轮工具调用能走完 await_tools 并回到 await_model；
  - 无效回复 → failed；无工具调用 → paused(approval_required) 且 candidate_answer 已落盘；
  - 同一任务 tick 两次，同一工具调用只执行一次；
  - 两个进程抢同一任务锁只有一个成功；持锁进程被杀后另一个能拿到；
  - 慢工具超过租约但心跳续租，任务不被接管；
  - 旧 epoch 写入抛 LeaseLost 且库无变化；
  - 接管时 exec_pid 存活 → paused(unknown_effect)、不重试、不补回执；
  - resolve_unknown(retry) 后任务可 --resume；未解除时 --resume 被拒；
  - tests/test_smoke.py 的 run_task 成功/失败/历史/脱敏断言仍成立。

手工验证：
- 运行中 `kill -9`，重启后用 `--resume <task_id>` 能接管并继续；
- 另开终端对同一任务 `--resume`，提示锁被持有；
- 旧工具进程仍存活时任务停在 `paused(unknown_effect)`，无重复写入；
- `--list` 能看到任务，`--resolve` 后 `--resume` 可继续；
- Ctrl+C 后打印 task_id，任务为 `paused(interrupted)`。

## 收尾

1. `git commit -m "迭代4 —— Tick 状态机、接管与断点续跑"`；
2. `docs/精简版本设计文档/iterlog.md` 追加迭代 4 一节，冻结新增接口、环境变量、事件名、CLI 参数与已知限制；
3. 更新路线图「状态」列：迭代 4 → 完成；
4. README 补：PROMISE_HOME、任务/会话落库、`--resume/--resolve/--list`、`--resume` 需显式 `--permission-mode`、Ctrl+C 行为。

## 风险与回滚

- **旧测试兼容**：test_smoke 对模型入参、history、返回码和 stdout 有精确断言；test_redaction 对脱敏后的 history 有精确断言。必须按本文档的“兼容包装”实现，不能改变消息顺序和脱敏边界。
- **测试隔离**：run_task 开始写数据库；用 `tests/conftest.py` 的 autouse fixture 把 `PROMISE_HOME` 指到临时目录，避免污染用户主目录。
- **CLI 默认权限模式**：`--permission-mode` 的 argparse 默认改为 `None`，普通任务再回退为 `workspace`，`--resume` 时缺省直接报错；要确认现有 CLI 测试仍走 workspace。
- **`permission_mode` 不入库**：恢复时由用户显式传入；这是本代已知限制，后续再迁移。
- **Windows 文件锁/进程检查**：Windows 用 `msvcrt` 与 `ctypes`；不要用 `os.kill(pid, 0)`，不要删除锁文件。
- **回滚**：先实现新模块和 repo/events 小改并跑新测试，最后再切换 `agent.run_task` 与 `cli.py`；切换前旧循环仍可用；失败可只回退 `agent.py` / `cli.py` 两个文件。
