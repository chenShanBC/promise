# 迭代 4 迭代稿：Tick 状态机、接管与断点续跑

> 来源：`docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` 第 4 行 + v3 手册迭代 4（素材库）+ 迭代 2 / 迭代 3 iterlog 冻结接口。
> 前置：迭代 3 完成（`store/`、`LeaseLost`、租约栅栏）。本代新增 engine / lease / lock，改 `agent.py`、`cli.py`、`store/repo.py`、`runtime/events.py`；不改 `tools.py`，不写 sandbox、context、goal。
> 性质：本次迭代的唯一权威稿；细节若与 v3 手册冲突，以本文件为准。收尾后归档，不再回改。
> 设计参考（只借原则，不引入依赖）：本地 Benchmark 中 `emperor-agent`（持久化日志、崩溃修复、状态根锁、UI/内核分离）、`pi/apps/p2`（控制状态与展示进度分离、事务文档）、`piDesk`（桌面外壳通过进程协议调用 Agent，不复刻内核）。

## 已确认的决策（2026-12-25，含补充）

1. **多轮 CLI 用方案 B**：每次 `run_task` 新建 Session + Turn；新 Turn 不自动继承旧 Turn 的历史。调用方通过 `initial_history` 传入当前 CLI 历史；该历史写入本 Task 的初始快照，供本 Task 的 tick 与 `--resume` 使用。CLI 交互历史仍保存在内存。
2. **新增接口与事件**：接受 `create_initial_snapshot`、`finish_step`、`fail_task`，以及 `verify_pending`、`takeover_skipped` 事件。
3. **事务边界**：接受“每次状态提交一个短事务”，不把模型/工具调用放进数据库事务。
4. **`permission_mode` 不入库**：`--resume` 必须显式传 `--permission-mode`；让恢复时的权限模式与创建时一致由用户保证；入库和迁移留到后续。
5. **启动恢复与执行权获取分离**：`recover_on_startup` 只做“租约过期任务 + 当前可拿锁”的候选扫描，不 claim、不写 lease、不触发工具；真正的 claim、`lease_taken_over`、`takeover_skipped`、心跳和 tick 都由 `run_to_completion` 完成。CLI 默认仍手动 `--resume`。
6. **Engine 不做终端输出**：Engine 不直接 `print`；通过可选 `event_sink` 回调发布已提交事件，最终回答通过 `RunResult` 返回。CLI / 兼容包装负责打印。
7. **`run_to_completion` 返回结构化结果**：`RunResult`，不再用 `None` 同时表示“锁被持有 / 不可认领 / 任务不存在”。
8. **`max_model_calls` 在迭代 4 按“本轮运行”计数**：继续保留 CLI 默认 8；Engine 的 `max_model_calls` 默认也是 8，显式传 `None` 按 8 处理；`tasks.model_calls` 只做累计统计。迭代 5 再改成默认无限、可选配置。
9. **数据库初始化由运行时入口负责**：`PROMISE_HOME`、数据库父目录、锁目录不存在时自动创建；`init_db` 幂等。`--list` / `--resolve` 不要求 LLM，但会确保数据库存在。

## 参考的成熟实践（只借原则）

- **Emperor：模型可见即已记录。** 模型请求由持久化记录推导，不依赖仅存在于内存的状态；崩溃修复只补收尾事件，不重放工具副作用。本代落到：初始快照、`get_messages()`、`finish_step` 保存完整消息、`unknown_effect` 不自动补回执。
- **Emperor：状态根私有限定 + 进程锁。** 锁由操作系统持有，进程崩溃即释放；不以 PID/心跳强行接管，不删除锁文件，不靠锁文件内容判断存活。本代落到：TaskLock、`PROMISE_HOME` 下的 DB/锁目录、锁文件不删除。
- **Pi / Durable：控制状态与展示进度分离。** 决定调度和控制的状态必须随每次提交持久化；可丢失一小段的展示进度才允许延迟写入。本代只做控制状态（phase、tool 状态、回执、lease），不实现流式展示进度。
- **PiDeck：桌面端是外壳。** 桌面应用通过进程/协议调用 Agent 内核，不复制 Agent 循环。本代落到：Engine 不打印、不依赖 CLI；`event_sink` 与 `RunResult` 为后续桌面端/服务端留接口。
- **Emperor：结构化执行结果。** 用可判别结果表达完成、错误、暂停、未消费，而不是只给一个布尔值。本代落到：`RunResult` + `run_task` 的旧 `0/1` 兼容映射。

## 本稿采用的关键决策

- **新增 `fail_task`**：v3 验收要求“无效回复 → failed”，迭代 3 没有终态写入接口，本代补 `fail_task`（只做 running → failed）。
- **`run_task` 增加可选 `workspace` 参数**：旧调用不变，默认 `Path.cwd()`；CLI 传入 `--cwd` 解析后的工作区，保证 `--resume` 能找回工作区。
- **`Engine` 类**：持有 `conn / model / tools_map / db_path / worker_id / redactor / lease_seconds / lock_dir / max_model_calls / event_sink`，run_to_completion 期间还持有当前 `LeaseKeeper`（直接调用 `tick` 时为 None）；方法 `tick`、`run_to_completion`、`recover_on_startup`、`get_messages`、`get_model_messages`。
- **消息模型**：`history_json` 保存本 Task 的初始历史；`messages_json` 保存本 Task 内模型可见的消息；`pending_calls_json` 保存当前批次原始参数；`tool_calls` 保存回执。模型输入 = `history_json` + `get_messages()`。
- **初始快照**：`run_to_completion` 在 claim 成功后、第一次调模型之前创建初始快照（无快照时）；这样崩溃在第一次模型回复之前也能恢复，`--resume` 不会丢失初始历史和用户请求。Engine 不得原地修改调用方传入的 `history` / `initial_history`，写入快照前先复制，并对复制后的 history/messages 应用 redactor。
- **`finish_step` 保存完整消息**：全部工具完成后，同时把 `tasks.phase` 和最新快照的 `phase` 置为 `await_model`，把包含 `ToolMessage` 的完整任务消息写回最新快照，再清空 `pending_calls` / `cursor`；这样 crash 在 `finish_step` 之后也不会丢工具回执消息。只改快照不改 `tasks.phase` 会让下一轮 tick 仍按 `await_tools` 空转。
- **消息重建**：`get_messages()` 在 phase=`await_tools` 时用 `pending_calls_json` + `tool_calls` 回执补出 `ToolMessage`；在 phase=`await_model` / `await_verify` 时直接信任 `messages_json`。同一逻辑供 tick、兼容包装和后续 UI 使用。
- **心跳线程用独立 SQLite 连接**：SQLite 连接默认不能跨线程共用；LeaseKeeper 自己 `connect(db_path)`，自己关闭。
- **LeaseKeeper 失败闭合**：`heartbeat` 返回 False、抛 `LeaseLost`、数据库异常或其他异常都置 `lost` 并退出；主线程在 tick 开头、每次提交前、执行下一个工具前检查 `lost`。
- **Windows 进程存活检查**：Windows 用 `ctypes` 的 `OpenProcess` / `GetExitCodeProcess`，POSIX 才用 `os.kill(pid, 0)`；不能直接在 Windows 上用 `os.kill(pid, 0)`。
- **`exec_pid` 语义**：当前工具都在 Engine 进程内执行，`exec_pid = os.getpid()`；真实 `shell` 子进程树不追踪，留到迭代 10。`shell` 是写入类，恢复时本来就必须暂停为 `unknown_effect`，不依赖子进程 PID 做重试判断。
- **恢复入口语义**：`recover_on_startup` 只做只读/加锁预检和候选列表；真正接管由 `run_to_completion` 完成。`run_to_completion` 在拿不到 running 任务的锁时写 `takeover_skipped`（data 带 lease_expired），claim 成功时写 `lease_taken_over`。
- **崩溃恢复延迟**：接管仍以“租约过期 + 拿到 TaskLock”为准，不在租约有效期内强行接管；因此 `kill -9` 后要等到租约到期（从最后一次心跳起最多 `lease_seconds`，默认 30 秒）才能接管。`--resume` 遇到“锁空闲但 running 租约未过期”时打印剩余秒数，等到 `lease_expires_at` 后再试一次；等待只放在 CLI，`run_to_completion` 仍立即返回 `not_claimable`。`lock_busy` 与 `lease_expires_at` 为空不等待。
- **失败/暂停语义**：无效回复 → `fail_task`；模型请求异常 → `pause_task(interrupted)`；达到本轮 `max_model_calls` → `pause_task(budget)`；无工具调用 → `pause_task(approval_required)` + `verify_pending`（同事务），本代不置 `completed`。本轮最后一次模型调用如果返回工具调用，按旧行为不执行该批工具，直接暂停/停止。用户 KeyboardInterrupt → 尝试 `pause_task(interrupted)`：成功返回 paused(interrupted)；抛 LeaseLost 返回 lease_lost；其他 DB 异常返回 failed(db_error)；三者 `RunResult.interrupted=True`、CLI 返回 130。正在执行的工具保留 running、不补回执，写工具要到下次 `--resume` 才落 unknown_effect。
- **事务**：`claim_task`（连同 turn 事件、初始快照）、`reserve_model_call`、`commit_model_reply`、`mark_tool_started`、`commit_tool_result`、`finish_step`、`pause_task`、`fail_task` 各自放在短事务里；模型调用和工具执行不持有事务。路线图底线 2 已同步为“一次状态提交同一事务”。
- **脱敏**：继承迭代 1 的 `SecretRedactor`；模型消息、会话历史、事件、终端输出、RunResult 的 answer/reason/error 脱敏。执行所需原始工具参数只放在 `pending_calls_json` / `tool_calls.args_json` 等内部状态，不进入模型可见文本和事件；这些内部状态会明文落盘，`PROMISE_HOME` 应视为敏感目录。
- **输出事件**：事件在事务提交成功后交给 `event_sink`；回滚的事件不发布。`event_sink` 不改变任务状态，其抛出的普通 `Exception` 由 Engine 捕获并忽略（不吞 `KeyboardInterrupt`；界面/打印故障不能中断已提交的执行）；CLI 打印 `[tool]` 等进度由它负责，最终回答由包装层从 `RunResult` 打印。
- **通知/事件数据**：事件不写 prompt 正文、完整文件内容、原始 tool args 或完整回执；`tool_started` / `tool_finished` 只带 tool_name、call_id、status 等摘要；`takeover_skipped` 带 reason 与 lease_expired，`lease_taken_over` 带旧 worker_id / lease_epoch，便于排查接管。
- **测试**：`tests/conftest.py` 用 autouse fixture 把 `PROMISE_HOME` 指向 tmp_path；新增 `test_run_task_compat.py`、`test_cli.py`、`test_engine_model.py`、`test_engine_tools.py`、`test_recovery.py`、`test_lock.py`、`test_lease.py`。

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
新增 promise_pi/runtime/engine.py、lease.py、lock.py 与对应测试；补齐 store/repo.py 的 create_initial_snapshot、finish_step、fail_task 和 runtime/events.py 的 verify_pending、takeover_skipped；把 agent.run_task 改成 engine 兼容包装；cli.py 增加 --resume/--resolve/--list。保持 tests/test_smoke.py、test_permission_modes.py、test_redaction.py 通过。

具体要求：
1. 事件与 repo 补齐：
   - runtime/events.py：新增 EventType.verify_pending、EventType.takeover_skipped；事件名只新增，不改名、不删除。
   - store/repo.py 新增并导出：
     * create_initial_snapshot(conn, task_id, worker_id, lease_epoch, *, history, messages, event=None) -> dict：
       要求当前 worker+epoch 且 status=running；如果已有最新快照，直接返回它；
       否则插入 version=1、phase=await_model、history_json=history、messages_json=messages、
       pending_calls_json='[]'、cursor=NULL、candidate_answer=NULL、summary_json=NULL；可选追加事件。
     * finish_step(conn, task_id, worker_id, lease_epoch, *, messages=None, event=None) -> dict：
       要求当前 worker+epoch 且 status=running；tasks.step_count+1、tasks.phase='await_model'；
       若存在最新快照，把该快照的 phase 也置为 'await_model'；若 messages 不为 None，
       再把 messages_json 更新为完整的本任务消息；
       pending_calls_json 置为 '[]'、cursor 置为 NULL；可选追加事件。
     * fail_task(conn, task_id, worker_id, lease_epoch, *, error=None, event=None) -> dict：
       要求当前 worker+epoch 且 status=running；status='failed'、pause_reason=NULL、
       result=error（如提供，脱敏）；可选追加事件。
     * 更新 store/__init__.py 导出；更新 tests/test_store.py 覆盖这三个接口。
   - 所有消息仍用 langchain_core.messages.message_to_dict / messages_from_dict；时间统一 UTC ISO8601。
2. runtime/lock.py：
   - TaskLock(lock_dir, task_id)：锁文件名由 task_id 安全派生（建议 sha256(task_id).hexdigest()，不要直接拼路径）；锁目录不存在则创建。
   - acquire(blocking=False) -> bool、release()、上下文管理器；拿不到锁返回 False，不抛异常；
     POSIX 用 fcntl.flock(LOCK_EX|LOCK_NB)，Windows 用 msvcrt.locking(LK_NBLCK/LK_UNLCK)；
     Windows 上锁冲突/文件被占用的 OSError 也转成 False，不能漏出异常；
     锁文件至少 1 字节；release 不删除锁文件（避免删除竞态）；锁文件内容不作为存活判断，存活只看操作系统锁。
   - 提供 TaskLockHeld 异常；上下文管理器拿不到锁时抛它。
3. runtime/lease.py：
   - LeaseKeeper(task_id, worker_id, lease_epoch, lease_seconds, db_path, *, interval=None)：
     后台守护线程；interval 默认 lease_seconds/3；线程内自己 connect(db_path)，不共用主线程连接；
     每次心跳用 transaction(conn) 调 repo.heartbeat；返回 False 或抛 LeaseLost 时置 lost 并退出线程；
     任何其他异常也置 lost、记录 last_error 并退出（失败闭合）；
     start()、stop()（stop 要 signal + join，可重复调用）、lost 属性；等待间隔用 threading.Event.wait(interval)，不要用 time.sleep，保证 stop/join 及时；线程结束时关闭连接。
4. runtime/engine.py：
   - Engine(conn, model, tools_map, *, db_path=None, worker_id, redactor=None, lease_seconds=None,
     lock_dir=None, max_model_calls=8, event_sink=None)（显式传 max_model_calls=None 按 8）；默认从
     PROMISE_HOME / PROMISE_LEASE_SECONDS 解析
     db_path、lock_dir、lease_seconds；PROMISE_HOME 默认 ~/.promise，DB 为 {PROMISE_HOME}/promise.db，
     锁目录为 {PROMISE_HOME}/locks；lease 默认 30 秒。提供 default_db_path()/default_lock_dir()/
     default_lease_seconds()，均在调用时读取环境；确保 PROMISE_HOME 和锁目录存在；初始化时幂等调用 init_db。
     conn 必须指向 db_path，且为文件型数据库（LeaseKeeper 线程需要独立连接，不支持 :memory:）。
     构造时的 init_db 会另开连接，不能在 session/turn 写事务持有期间构造 Engine。
     event_sink 是可选 Callable[[dict], None]，只在事务提交成功后调用；其抛出的普通 Exception 被捕获并忽略（不吞 KeyboardInterrupt）。
   - RunResult：结构化执行结果，字段至少 kind、task_id、task、reason、answer、error、interrupted（bool，默认 False）。
     kind ∈ completed / paused / failed / lease_lost / lock_busy / not_claimable / not_found。
     paused 时 reason=task.pause_reason；failed 时 reason="invalid_reply" 或 "db_error"；lease_lost 时 reason="lease_lost"；
     answer 取候选回答（若已产生，脱敏）；error 是模型异常/数据库错误的脱敏摘要，成功时为 None；
     interrupted 仅在本次 run 因用户 KeyboardInterrupt 结束时为 True（与暂停原因 interrupted 无关）：
     模型异常导致的 paused(interrupted) 为 False；KeyboardInterrupt 后即使暂停写入失败（lease_lost / db_error）也为 True。
   - Engine 在一次 run 内维护 run_model_calls、failure_reason、last_error、answer；
     tick 负责更新这些值，run_to_completion 结束后按 task 状态和这些值构造 RunResult。
   - 初始快照与消息模型：
     * run_to_completion 在 claim 成功后，同一个事务中按认领前状态写 turn_started / turn_resumed /
       lease_taken_over；若没有快照，创建初始快照：history=initial_history 或 []，
       messages=[HumanMessage(task.prompt)]（已脱敏）。写入前对 history/messages 的副本应用 redactor；
       Engine 不原地修改调用方传入的 initial_history/history。
     * create_initial_snapshot 之后的 commit_model_reply 使用 history=初始历史（快照的 history_json）和
       messages=本任务完整消息（含上一批已重建的 ToolMessage 和本次 AI 回复）。
     * finish_step 必须接收并保存完整 messages（含 ToolMessage）；不能只清 pending。
     * Engine.get_messages(task_id) 返回本 Task 的完整模型消息：
       - 读取最新快照；无快照对旧数据返回 []（或由调用方提供初始快照）。
       - 以 tasks.phase 为准：phase=await_tools 时，在 messages_json 基础上，按 pending_calls_json 的顺序，
         为已有 success/error 回执的调用补出 ToolMessage；不得重复追加已在 messages_json 中的消息。
       - phase=await_model / await_verify：直接返回 messages_json（finish_step 已写入完整工具消息）。
     * Engine.get_model_messages(task_id) = history_json + get_messages(task_id)。
     * tick 调模型时只用 get_model_messages；不得依赖只存在于内存的消息。
     * tick 要求任务已有快照；run_to_completion 在 claim 时创建初始快照，直接调用 tick 的测试需先调用
       create_initial_snapshot。
   - tick(task_id, lease_epoch)：
     * 每次调用只推进一个阶段：await_model 完成一次模型交互后返回；await_tools 处理完当前批次后 finish_step 返回；
       await_verify 暂停后返回；由 run_to_completion 循环调用。直接调用 tick（测试）时没有 LeaseKeeper，
       lost 视为 False；调用方需先 claim 并把 worker_id/lease_epoch 交给 Engine。
     * 开头检查当前 LeaseKeeper.lost；已 lost 就停止。
     * 每次写事务提交前检查 lost；已 lost 不提交、不再执行工具；任一提交抛 LeaseLost 立即停止。
     * await_model：本轮 run_model_calls（每次 run_to_completion 开始时置 0）达到 max_model_calls 时
       pause_task(budget) + turn_paused，停止；随后 reserve_model_call + append model_requested 同事务提交，
       reserve 成功后 run_model_calls += 1；model.invoke（tracing_context(enabled=False)）。
       沿用 finish_reason/invalid_tool_calls/缺失 ID/批内重复 ID 校验：
       无效回复 → fail_task（turn_failed）并停止，failure_reason="invalid_reply"；
       模型请求异常 → pause_task(interrupted)（turn_paused）并停止，last_error=脱敏后的异常摘要
       （保留“模型请求失败（TypeName）”这类旧提示所需的类型名）。
       对 reply 应用 redactor 得到 safe_reply；无工具调用 →
       commit_model_reply(phase=await_verify, candidate_answer=safe_reply.text, messages=full_messages,
       event=model_replied)；有工具调用 →
       本轮 run_model_calls 已达上限时按旧行为：pause_task(budget) + turn_paused，不提交该回复、不执行该批工具；
       否则 commit_model_reply(phase=await_tools, pending_calls=[...], messages=full_messages, event=model_replied)。
       pending_calls 每项含 batch（= 当前 step_count）、call_id、tool_name、args
       （执行所需原始参数；消息/事件里用脱敏后的值）。
     * await_tools：读最新快照 pending_calls，按 batch/call_id 处理：
       已有 success/error 回执 → 复用，不再执行；
       status=unknown 且无回执 → 保持 paused(unknown_effect)，不执行、不补回执；
       running 且无回执 → 按恢复规则：exec_pid 存活或工具为 write/edit/shell → 置 unknown 并 pause(unknown_effect)；
       list_dir/read 且 exec_pid 不存活 → 视为可重试，走下面的 mark_tool_started → 执行 → commit 路径；
       无记录/pending → mark_tool_started（exec_pid=当前 Engine PID；同事务 append tool_started）、
       执行工具（tracing disabled；异常按旧格式 f"{type(exc).__name__}: {exc}" 脱敏后转 error 回执）、
       commit_tool_result（success/error + 脱敏 receipt + cursor + tool_finished 事件）；
       每个工具执行前检查 lost；任一 LeaseLost 立即停止，不再写库、不再执行下一个工具；
       全部完成 → finish_step(messages=完整本任务消息)。
     * await_verify：pause_task(approval_required) + turn_paused + verify_pending 在同一短事务提交；不置 completed；
       RunResult.answer 取候选回答；Engine 不打印（打印由包装层/CLI 用 RunResult 完成）。
   - run_to_completion(task_id, *, initial_history=None) -> RunResult：
     * 先 best-effort 读 task（读不到返回 not_found）；尝试 TaskLock.acquire(blocking=False)；
       拿不到锁：若读到的 task 是 running，写 takeover_skipped（data 带 lease_expired；
       该事件自身用短事务提交；不 claim、不启动心跳），返回 lock_busy。
     * 拿到锁后重新读 task（确认状态与事件类型）；在 claim 事务中 claim_task，
       按本次事务内读到的认领前状态写 turn_started / turn_resumed / lease_taken_over；
       失败则释放锁并返回 not_claimable（task 一并带回，供 CLI 显示 pause_reason）。
     * claim 成功、与 turn 事件及初始快照同事务提交；启动 LeaseKeeper；
       循环 tick 到任务不再 running 或 lease.lost；finally 停止心跳、释放锁。
     * KeyboardInterrupt：拿到 TaskLock 后用 try/except 包住整个 run（claim、初始快照、tick 循环和收尾），
       并记录 claim 是否已成功。若中断发生在 claim 提交之前，claim 事务回滚、释放锁、异常继续抛出
       （由上层 CLI 捕获返回 130），不写任务状态；claim 成功后，在短事务中尝试 pause_task(interrupted)
       + turn_paused：
       - 成功 → 停止心跳、释放锁，返回 paused(interrupted)、interrupted=True；
       - 抛 LeaseLost → 停止心跳、释放锁，返回 lease_lost、interrupted=True；
       - 抛其他 sqlite3.Error → 停止心跳、释放锁，返回 failed(db_error)、interrupted=True，error=脱敏摘要；
       - 任务已不在 running（pause_task 抛 ValueError，例如中断发生在收尾事件回调）→ 不改写状态，按实际 task
         构造 RunResult，interrupted=True。
       工具执行的 try/except 只捕获 Exception，不吞 KeyboardInterrupt；中断时正在执行的工具保留 running、
       不写回执，由恢复规则处理（写工具要到下一次 --resume 才落 unknown_effect）。
     * 捕获 claim/tick 提交阶段的 sqlite3.Error（LeaseLost 除外）：停止心跳、释放锁，返回 failed(db_error)、
       error=脱敏摘要，不尝试把任务再写成 failed；任务状态保持最后一次成功提交的值。
     * 返回 RunResult：completed/paused/failed/lease_lost；lease_lost 时 task 仍可能是 running。
     * model 调用/工具执行不得持有数据库事务；所有 DB 写入用短事务。
   - recover_on_startup() -> list[str]：
     * 只调用 list_expired_leases；对每个任务尝试非阻塞拿 TaskLock：
       拿不到就跳过；拿到就释放锁并加入返回列表。不 claim、不写 lease、不写事件、不执行工具。
     * 真正接管由调用方随后调用 run_to_completion 完成；CLI 本代不自动调用。
   - Windows 上用 ctypes OpenProcess/GetExitCodeProcess 判断 pid（句柄在 finally 中 CloseHandle）；POSIX 才用 os.kill(pid, 0)。
   - 脱敏：模型消息、事件、终端输出、RunResult.answer/reason/error 用 redactor；执行所需原始参数只放
     pending_calls_json / tool_calls.args_json；工具回执存脱敏版本。
   - exec_pid：当前工具在 Engine 进程内执行，exec_pid=os.getpid()；真实 shell 子进程树追踪/回收留到迭代 10。
5. agent.run_task 兼容包装：
   - 签名：run_task(model, tools_map, history, task, max_model_calls, *, redactor=None, workspace=None) -> int。
   - 先确保数据库存在（PROMISE_HOME / init_db / connect），使用同一个 conn；
     在同一事务中创建 session + session_created 事件 + turn + turn_created 事件；workspace 默认 Path.cwd()；
     事务提交后再创建 Engine（同一个 conn；init_db 会另开连接，不能在写事务中构造）。
   - 每次调用新建 Session + Turn（方案 B）：uuid；redactor.text(task) 存 prompt；
     创建 Engine 时传 event_sink=终端打印器；run_to_completion(task_id, initial_history=history)。
   - 运行结束后用 Engine.get_messages(task_id) 取本任务消息：
     只有当消息中存在至少一条 AIMessage/ToolMessage 时才 history.extend(...)；如果只有初始 HumanMessage，
     history 保持不变（匹配旧 run_task 在模型失败/无效回复/上限时保留原历史的语义）。
     不追加 history_json，不重复追加初始历史。
   - 返回 0 当任务最终 completed，或 paused(approval_required) 且 RunResult.answer 不为 None；模型异常、
     无效回复、达到上限、lease_lost、其他暂停/失败返回 1。
   - 若 RunResult.interrupted=True：先打印 task_id 与状态，再重新抛出 KeyboardInterrupt（保持 CLI 以 130 退出）；
     不要把它映射成返回 1。
   - 打印：最终回答从 RunResult.answer 打印（保持“回答: ...”格式）；[tool] 输出来自 event_sink 的
     tool_started/tool_finished；模型失败用 RunResult.error，达到上限/无效回复用 RunResult.reason 打印；
     Engine 内不 print。
   - run_task 在 finally 关闭自己创建的 SQLite 连接；Engine 不关闭调用方传入的 conn；
     LeaseKeeper 只关闭自己的连接。
   - 继续使用 tracing_context(enabled=False) 与 redactor；旧调用方式不变。
6. cli.py：
   - 新增 --resume TASK_ID、--resolve TASK_ID CALL_ID DECISION（DECISION ∈ success|error|retry，可选 --batch N）、
     --list；三者互斥，且与位置参数 task 互斥。
   - --list：不要求 LLM 配置；确保数据库存在；连接默认 DB，打印 task_id / status / phase /
     pause_reason / step_count / model_calls / updated_at。
   - --resolve：不要求 LLM 配置；确保数据库存在；调用 repo.resolve_unknown；可选 --batch 传给 repo；
     打印结果；失败打印原因并返回 1；call_id 不唯一时提示使用 --batch。
   - --resume：要求显式 --permission-mode（argparse 默认 None；普通模式缺省仍为 workspace）；
     使用 task.workspace（忽略 --cwd）、task 的 prompt/快照；构建 tools/system_prompt/model；打印本次生效的权限模式；
     使用 --command-timeout；
     没有快照时把 [SystemMessage(system_prompt)] 作为 initial_history，有快照时不重复注入系统提示
     （系统提示仍来自创建时快照）；
     使用 --max-model-calls（按本轮计数）；传 event_sink=终端打印器；Engine.run_to_completion；
     按 RunResult 打印 task_id/状态/原因/错误；
     锁被持有、不可认领、任务不存在分别提示；
     若 RunResult.kind=not_claimable 且 task.status=running、lease_expires_at 未到期（锁空闲但租约仍有效）：
     打印“租约尚未过期，等待 N 秒后接管”，sleep 到 lease_expires_at + 1 秒后重试一次；仍失败按不可认领返回 1。
     lock_busy 不等待；lease_expires_at 为空不等待；等待期间 Ctrl+C 返回 130。
     RunResult.interrupted=True（无论 kind；或等待中 KeyboardInterrupt）时打印 task_id、返回 130。
   - 普通模式保留现有交互：--cwd、--permission-mode（缺省 workspace）、--command-timeout、
     --max-model-calls（默认 8）、history 仍在内存；run_task 传入 workspace=当前 workspace；
     run_task 因 interrupted 重新抛出 KeyboardInterrupt 时由 main 捕获并返回 130。
   - 不传任务时，不初始化 DB、不创建模型调用；保留 /exit、EOF、BOM 处理；
     保留模型配置错误的中文脱敏提示。
   - CLI 各入口在 finally 关闭自己创建的 SQLite 连接；Engine 不关闭调用方传入的 conn。
7. tests：
   - tests/conftest.py：autouse fixture 把 PROMISE_HOME 指向 tmp_path（隔离旧测试，避免写用户目录）。
   - tests/test_store.py：补 create_initial_snapshot / finish_step（messages 更新）/ fail_task 用例。
   - tests/test_state.py：REQUIRED_EVENTS 补 verify_pending、takeover_skipped。
   - tests/test_engine_model.py：正常回答、无工具调用 → paused(approval_required) + candidate_answer；
     无效回复 → failed；模型异常 → paused(interrupted)；本轮达到 max_model_calls → paused(budget)；
     最后一次返回工具调用时不执行该批工具；初始快照与 get_messages/get_model_messages；
     提交阶段数据库异常 → failed(db_error) 且任务状态保持最后一次成功提交；event_sink 抛异常不影响结果；
     KeyboardInterrupt：pause 成功 → paused(interrupted)/interrupted=True；pause 抛 LeaseLost → lease_lost；
     pause 抛 sqlite3.Error → failed(db_error)；三者 interrupted=True；模型异常导致的 paused(interrupted) 时
     interrupted=False；claim 事务提交前 KeyboardInterrupt → 只释放锁、不写任务状态并继续抛出。
   - tests/test_engine_tools.py：两轮工具调用 → await_tools；同一任务 tick 两次同一工具只执行一次
     （第一次 tick 在工具 1 后 LeaseLost 停止；租约过期后新 worker 接管，第二次 tick 复用工具 1 回执再执行工具 2）；
     工具异常落 error 回执；LeaseLost 后不执行下一个工具；finish_step 后快照含 ToolMessage。
   - tests/test_recovery.py：四个恢复窗口（模型回复已落盘 / 工具回执已落盘 / 写入已发生回执未落盘 →
     paused(unknown_effect) / 进程被杀后 running 过期可接管）；running 租约未过期且锁空闲 →
     run_to_completion 返回 not_claimable、不写 lease；旧进程仍持锁 → run_to_completion 返回
     lock_busy 且写 takeover_skipped；recover_on_startup 只返回候选、不 claim；exec_pid 存活 → unknown
     不重试不补回执；exec_pid 已退出且只读 → 可重试；write/edit/shell → unknown；
     resolve_unknown(retry) 后可 resume，未解除时 resume 被拒；初始快照可恢复初始历史；
     写工具执行中 KeyboardInterrupt → paused(interrupted)、工具 running，下一次 --resume 后 unknown_effect、不重试写入。
   - tests/test_lock.py：两个进程抢同一任务锁仅一个成功；持锁进程被杀后另一个能拿到。
   - tests/test_lease.py：心跳线程会续租；慢工具期间心跳仍续租；旧 epoch/租约失效时 lost；
     心跳抛数据库异常时也置 lost。
   - tests/test_run_task_compat.py：无工具回答 → 返回 0、DB 为 paused(approval_required) 且候选落盘、
     history 恰好追加请求+回答；工具两轮 → 返回 0、history 含工具消息且不重复；模型失败/无效回复 →
     返回 1：本次运行没有任何工具提交时 history 不变，已有工具提交时只追加已完成的那部分（与旧 run_task 一致）；
     最后一次工具调用不执行且返回 1；KeyboardInterrupt（pause 成功）→ 任务 paused(interrupted)、打印 task_id 并重新抛出；
     stdout 含“回答:”/“[tool]”。
   - tests/test_cli.py：--list/--resolve 无 LLM 可用；--resume 要求显式权限模式并打印生效模式；
     --resume 的 lock_busy/not_claimable/not_found 提示；running 租约未过期时打印等待并在到期后接管
     （用短租约，避免慢测试）、lease_expires_at 为空不等待；--resolve --batch；参数互斥；
     Ctrl+C 打印 task_id 并返回 130。
   - 旧 tests/test_smoke.py、test_permission_modes.py、test_redaction.py 必须继续通过；
     run_task 的消息、历史、返回码、脱敏行为不变。
8. 只做本步：不改 tools.py、不改 runtime/state.py、不加数据库列、不做 schema 迁移、不写 sandbox/context/goal；
   不实现流式模型/工具输出、不实现自动启动恢复、不实现多会话服务/桌面端。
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
  - running 租约未过期且锁空闲时 run_to_completion 返回 not_claimable，不立即接管；--resume 打印并等待到租约到期后接管；
  - KeyboardInterrupt → paused(interrupted)/interrupted=True、CLI 返回 130；pause 失败按 lease_lost / failed(db_error) 映射；claim 提交前中断不写状态；写工具执行中 Ctrl+C 在下次 --resume 后落 unknown_effect；
  - 提交阶段数据库异常 → RunResult.failed(db_error)，任务状态保持最后一次成功提交；
  - event_sink 抛异常时任务仍正常完成；
  - run_to_completion 在锁冲突时返回 lock_busy 并写 takeover_skipped；
  - 初始快照存在，崩溃/恢复后初始历史与用户请求不丢失；
  - finish_step 后最新快照包含 ToolMessage；
  - tests/test_smoke.py 的 run_task 成功/失败/历史/脱敏断言仍成立；
  - 无工具回答的 run_task 返回 0，但数据库任务仍是 paused(approval_required)。

手工验证：
- 运行中 `kill -9`，重启后立刻 `--resume <task_id>`：CLI 提示租约尚未过期并等待到期（最多 `lease_seconds`），到期后自动接管并继续；租约未过期时不强行接管；
- 另开终端对同一任务 `--resume`，提示锁被持有；
- 旧工具进程仍存活时任务停在 `paused(unknown_effect)`，无重复写入；
- `--list` 能看到任务和 pause_reason，`--resolve` 后 `--resume` 可继续；
- Ctrl+C（无工具/只读工具执行中）打印 task_id，任务为 `paused(interrupted)`，CLI 返回 130；
- Ctrl+C 落在 write/edit/shell 执行中：任务先为 `paused(interrupted)`、工具保留 running；下一次 `--resume` 后落 `paused(unknown_effect)`，不重复写入；
- 多轮 CLI 对话执行多任务后 history 行为与旧版一致。

## 已知局限与边界

- **启动恢复是手动的**：CLI 不自动调用 `recover_on_startup`；`recover_on_startup` 只返回候选，不 claim。自动续跑留给后续服务/桌面端调度层。
- **崩溃接管有延迟**：必须以租约过期为前提（默认最长 30 秒）；`--resume` 会等待并自动重试一次，不在租约有效期内强行接管。单机锁只证明本机进程已退出，不用来绕过租约。
- **`permission_mode` 不入库**：`--resume` 必须显式传入；系统提示仍来自创建时快照，命令行模式只影响工具权限（CLI 会打印生效模式）。传与创建时不一致的模式会让模型看到的模式说明与实际权限不一致，本代由用户保证；后续加列并迁移。
- **心跳失败闭合的代价**：心跳线程遇到任何数据库异常立即置 `lost` 并停跑，不做瞬时错误重试；任务保持 `running`，由租约到期后的新进程接管。
- **Ctrl+C 与未知副作用延迟一拍**：写工具执行中被 Ctrl+C 时，先 `paused(interrupted)`、工具保留 running；下一次 `--resume` 才落 `paused(unknown_effect)` 并等待 `--resolve`。不会重试写入，但中断当下不显示 unknown_effect；如需即时显示，留到后续 UI/服务层迭代调整。
- **Ctrl+C 的 claim 窗口**：中断发生在 claim 提交之前时事务回滚、释放锁、不写任务状态，异常继续抛出（CLI 返回 130）；该窗口极窄，不额外做补偿暂停。
- **工具参数明文落盘**：`pending_calls_json` / `tool_calls.args_json` 保留执行所需原始参数，`PROMISE_HOME` 需按敏感目录保护。
- **仅支持文件型 SQLite**：LeaseKeeper 使用独立连接，`:memory:` 不适用；测试使用临时文件 DB。
- **`exec_pid` 是 Engine 进程 PID**：真实 `shell` 子进程树的存活判断与回收留到迭代 10；本代用替身执行器验证恢复逻辑。
- **`approval_required` 是占位**：无工具回答在迭代 4 先 `paused(approval_required)`，真正的证据验收在迭代 7；CLI 对这类任务不自动 `--resume`。
- **`max_model_calls` 仍是默认 8 的每轮上限**：迭代 5 才改成默认无限；迭代 4 最后一次返回工具调用时不执行该批工具。
- **没有流式输出**：模型回复与工具输出都是完成后提交；桌面端需要的逐字/实时输出留给后续事件流迭代。
- **没有自动进程树回收**：本代只记录/检查 `exec_pid`，不 kill 旧子进程。
- **没有 schema 迁移框架**：本代只加 repo 接口和事件名，不改表。
- **`--cwd` 在 `--resume` 下被忽略**：恢复以 `task.workspace` 为准。
- **`--resolve` 的 `call_id` 若不唯一**：必须用 `--batch`；不加 batch 时返回明确错误，不猜测。

## 收尾

1. `git commit -m "迭代4 —— Tick 状态机、接管与断点续跑"`；
2. `docs/精简版本设计文档/iterlog.md` 追加迭代 4 一节，冻结新增接口、环境变量、事件名、CLI 参数与已知限制；明确记录事务语义修正：迭代 3 的“一次 Tick 一事务”在接入 Engine 后改为“每次状态提交原子，模型/工具调用不占事务”；
3. 更新路线图「状态」列：迭代 4 → 完成；
4. README 补：PROMISE_HOME、任务/会话落库、`--resume/--resolve/--list`、`--resume` 需显式 `--permission-mode`、Ctrl+C 行为、已知局限。

## 风险与回滚

- **旧测试兼容**：test_smoke 对模型入参、history、返回码和 stdout 有精确断言；test_redaction 对脱敏后的 history 有精确断言。必须按本文档的“兼容包装”实现，不能改变消息顺序和脱敏边界；尤其注意：模型失败/无效回复/上限时不要在 history 中多追加一条 HumanMessage。
- **消息模型**：初始快照、`history_json`、`messages_json`、`pending_calls`、`tool_calls` 的关系容易写错；以 `get_messages()` / `get_model_messages()` 为唯一重建入口，不要在 tick 和包装层各写一套。
- **测试隔离**：run_task 开始写数据库；用 `tests/conftest.py` 的 autouse fixture 把 `PROMISE_HOME` 指到临时目录，避免污染用户主目录。
- **CLI 默认权限模式**：`--permission-mode` 的 argparse 默认改为 `None`，普通任务再回退为 `workspace`，`--resume` 时缺省直接报错；要确认现有 CLI 测试仍走 workspace。
- **Engine 构造时机**：`Engine.__init__` 的 `init_db` 会另开连接；在 `run_task` 的 session/turn 写事务中构造会等锁超时。必须在事务提交后构造。
- **租约等待**：等待只放在 CLI，且不持有 TaskLock；`run_to_completion` 不在内部睡眠。租约未过期时的 `not_claimable` 要按 task 状态与 `lease_expires_at` 区分，不能把 `paused(unknown_effect/approval_required)` 也拿去等。
- **中断与异常**：工具执行的 `try/except` 只捕获 `Exception`，让 `KeyboardInterrupt` 交给外层；pause 成功返回 paused(interrupted)，LeaseLost → lease_lost，其他 DB 异常 → failed(db_error)，三者 interrupted=True；claim 提交前中断只释放锁并继续抛出。数据库异常不要静默或强行写 failed。
- **`permission_mode` 不入库**：恢复时用户若传入与创建时不同的模式，工具权限会变化但快照里的系统提示不会更新；CLI 必须打印生效模式，并在测试中覆盖这一提示。
- **Windows 文件锁/进程检查**：Windows 用 `msvcrt` 与 `ctypes`；不要用 `os.kill(pid, 0)`，不要删除锁文件。
- **数据库首次运行**：PROMISE_HOME 或 lock 目录不存在时必须自动创建；`init_db` 幂等；`--list` / `--resolve` 也不能因空数据库崩溃。
- **回滚**：先实现新模块和 repo/events 小改并跑新测试，最后再切换 `agent.run_task` 与 `cli.py`；切换前旧循环仍可用；失败可只回退 `agent.py` / `cli.py` 两个文件。
