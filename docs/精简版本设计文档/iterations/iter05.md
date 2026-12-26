# 迭代 5 迭代稿：动态预算、取消、用户干预、最小停滞检测

> 来源：`docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` 第 5 行 + v3 手册迭代 5（素材库）+ 迭代 4 iterlog 冻结接口。
> 前置：迭代 4 完成（Engine、TaskLock、LeaseKeeper、恢复与 CLI；144 项测试通过）。
> 性质：本次迭代的唯一权威稿；细节若与 v3 手册或迭代 4 稿冲突，以本文件为准。收尾后归档，不再回改。
> 设计参考（只借原则，不引入依赖）：本地 Benchmark 中 `emperor-agent`（控制状态与日志、预算在安全边界处理、UI/内核分离）、`pi/apps/p2`（控制状态与展示进度分离）、`piDesk`（CLI/桌面端是外壳）。

## 本稿采用的关键决策

> 2026-12-25 已确认：预算只在“下一次模型请求前”检查；已经产生的最终回答不因 tokens/cost 越界被丢弃。

1. **预算默认开放**：`max_model_calls` 默认 `None`；CLI `--max-model-calls` 默认 `None`；`Engine` 默认 `None`。旧 `run_task` 的位置参数 `max_model_calls` 保留，显式传整数仍按该值限制，传 `None` 表示不限。迭代 4 的“`None` 按 8、最后一轮工具调用不执行”改为“默认不限、当前工具批次执行完后再在下一次模型请求前检查预算”。
2. **预算在“下一次模型请求前”检查**：一个 step = 一次模型请求 + 该次回复触发的工具批次。`run_model_calls` / `run_steps` / `run_runtime` 按本轮运行重置；`tasks.tokens_in` / `tokens_out` / `cost_cents` 是 Turn 级累计。已经产生的最终回答不会因为 token/cost 越界而被丢弃；预算限制的是下一次模型请求。
3. **预算触界是安全暂停**：`pause_task(budget)`、`turn_paused`、`budget_exceeded` 同一短事务提交；事件 `kind` 区分 `model_calls` / `steps` / `tokens` / `cost_cents` / `runtime`。`RunResult` 增加 `budget_kind`。
4. **取消是协作式的**：`request_cancel` 只置 `cancel_requested=1`，不直接改 running 任务状态；每个检查点都重新从数据库读取 `tasks.cancel_requested`（不得使用 tick 开头缓存的 task 字典），执行者在安全边界调用 `cancel_task`（带 worker+epoch）落 `cancelled`，保留已落盘回执。没有执行者的 paused 任务由用户动作 `cancel_paused_task` 直接落 `cancelled`。不杀正在执行的工具，返回 `RunResult.kind="cancelled"`。
5. **取消优先于预算和停滞**：同一安全边界同时命中取消、预算或停滞时，先取消。
6. **最小停滞只做两条规则**：`repeat_error`（同一错误指纹连续 `repeat` 步）与 `repeat_call`（同一调用指纹连续 `repeat` 步）；`repeat` 由 `PROMISE_STAGNATION_REPEAT` 配置，默认 3。不做“无进展”判断，不做跨 Turn 判断。
7. **停滞在工具结果提交时检查**：工具回执、`tool_finished` 事件、取消检查、停滞检查及命中后的暂停在同一个短事务内完成：先写回执/事件，再按“取消 → 停滞”的顺序检查；取消命中则只落取消，不再写停滞暂停。停滞从本次及此前写入的 `tool_finished` 和 `tool_calls` 回执取最近 `repeat` 条；命中后同一事务追加 `pause_task(stagnation)`、`turn_paused`、`stagnation_detected`，本次运行不执行剩余待跑工具，`--resume` 后从剩余工具继续。
8. **CLI 增加用户入口**：`--log TASK_ID` 按 seq 打印事件；`--cancel TASK_ID` 取消 running/paused/pending；`--max-model-calls / --max-steps / --max-tokens / --max-cost-cents / --max-runtime` 可选设置预算。`--list / --log / --cancel / --resolve` 不要求 LLM。
9. **任务 ID 和统计由兼容包装输出**：CLI 的正常任务路径仍走 `agent.run_task`；包装层在任务创建后打印 `task_id`，结束后打印 `status / model_calls / tokens_in / tokens_out`。Engine 仍不打印。
10. **`run_task` 兼容扩展**：保留原签名与 0/1 语义，增加可选预算关键字参数；旧调用方式不变。
11. **费用可选估算**：`PROMISE_COST_INPUT_CENTS_PER_1K` / `PROMISE_COST_OUTPUT_CENTS_PER_1K` 默认 0；只有配置了费率才累计 `cost_cents`，否则 `PROMISE_MAX_COST_CENTS` 不会触发。费用只在 `commit_model_reply` 提交时累计；被取消、无效回复等未提交的调用不计 tokens/cost（仍计 `model_calls`）；无 usage 不累计。费用是可估算值，不是账单。
12. **不做 schema 迁移**：使用已有的 `tasks.tokens_in / tokens_out / cost_cents / cancel_requested`、`step_count` 等字段；不改表、不改 `runtime/state.py`、不改 `tools.py`。
13. **停滞指纹口径**：使用 SHA-256 对规范化内容计算，必须跨进程稳定（不得使用 Python 内置 `hash()`）；Engine 以 redactor 后的工具回执文本作为 `error_text`，`exit_code` 传 `None`（shell 回执文本已包含 `Exit code`），不新增列、不解析独立退出码。
14. **不新增 `tool_calls` 预算**：保持五个资源维度；`steps` 只统计“模型请求 + 工具批次”轮次，一个 step 可包含多个工具调用。shell 启动子 agent/递归脚本的风险与进程树控制留到迭代 10，本代不设工具调用次数上限。

## 参考的成熟实践（只借原则）

- **控制状态先持久化，展示进度可后补**：预算、取消请求、工具状态和回执先落库；终端/界面只读这些事实。对应 Pi/Durable 的控制状态与 progress 分离。
- **取消/预算是安全边界操作**：不因为用户取消或预算触界而杀掉正在执行的工具；先保留已落盘回执，再在下一次模型请求或阶段边界处理。对应 Emperor 的中断/修复思路。
- **停滞判定是确定性的**：用工具名、参数、错误指纹和回执判断，不让模型自报“我卡住了”。对应 Emperor 的证据与可观测性思路。
- **CLI 是外壳**：查看事件、取消、恢复都走持久化事实；Engine 不打印。对应 PiDeck 的薄壳思路。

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
预算从“默认硬上限”改为“默认开放、按需配置”；补齐取消、用户干预入口和最小停滞检测。新增 runtime/stagnation.py 与 tests/test_budget.py、tests/test_stagnation_min.py；修改 runtime/engine.py、store/repo.py、agent.py、cli.py；保持迭代 1–4 测试通过。

具体要求：
1. 配置与预算：
   - Engine 构造增加可选参数：max_model_calls=None、max_steps=None、max_tokens=None、
     max_cost_cents=None、max_runtime=None、stagnation_repeat=None、
     cost_input_cents_per_1k=None、cost_output_cents_per_1k=None。
     参数为 None 时读取对应环境变量；环境变量也不存在时表示不限（stagnation_repeat 读取后默认 3；
     费率默认 0）。CLI 显式传入的值优先于环境变量。
   - 环境变量：PROMISE_MAX_MODEL_CALLS、PROMISE_MAX_STEPS、PROMISE_MAX_TOKENS、
     PROMISE_MAX_COST_CENTS、PROMISE_MAX_RUNTIME、PROMISE_STAGNATION_REPEAT、
     PROMISE_COST_INPUT_CENTS_PER_1K、PROMISE_COST_OUTPUT_CENTS_PER_1K。
     PROMISE_MAX_MODEL_CALLS 是单次运行模型请求数；PROMISE_MAX_STEPS 是单次运行完成的 step 数；
     PROMISE_MAX_TOKENS / PROMISE_MAX_COST_CENTS 是 Turn 累计；PROMISE_MAX_RUNTIME 是单次运行秒数，续跑重新计时。
   - CLI 增加 --max-model-calls（默认 None）、--max-steps、--max-tokens、--max-cost-cents、--max-runtime；
     未显式传或传 None 时由 Engine 读取环境变量；显式值必须为正整数。
   - 本轮运行状态：run_model_calls=0、run_steps=0、run_started_at 在成功 claim 并启动心跳后记录；
     reserve_model_call 成功后 run_model_calls += 1；finish_step 成功后 run_steps += 1；
     tasks.model_calls 始终由 reserve_model_call 累计，仅作统计。
   - 预算检查只在 await_model 开头、reserve_model_call 之前执行，并重新读取最新 tasks 行
     （含 tokens/cost，不使用 tick 开头缓存的旧值）；按固定顺序
     model_calls → steps → tokens → cost_cents → runtime 返回第一个触界项。
     run_model_calls >= max_model_calls、run_steps >= max_steps、
     tasks.tokens_in + tasks.tokens_out >= max_tokens、tasks.cost_cents >= max_cost_cents、
     当前本轮已运行秒数 >= max_runtime 时触界。
     达到 max_model_calls 时，当前已经开始的工具批次先执行完；下一次 await_model 再暂停，
     不再沿用迭代 4“最后一次工具调用不执行”的行为。
   - 触界时在同一个短事务中 pause_task(budget) + turn_paused + budget_exceeded；
     budget_exceeded.data 至少含 kind、used、limit；设置 RunResult.budget_kind 后停止。
     已经产生的最终回答不被预算检查丢弃；只有当还需要下一次模型请求时才检查。
   - 模型使用量：从 reply.usage_metadata 读取 input_tokens/output_tokens，缺失时兼容
     reply.response_metadata["token_usage"] 的 prompt_tokens/completion_tokens；没有 usage 则不累计。
     只有成功提交的模型回复才累计：取消或无效回复不调用 commit_model_reply，不累计 tokens/cost
     （model_calls 已在 reserve 时累计）；已有 usage 但未提交的调用会在费用统计里少算。
     commit_model_reply 仍写绝对值：Engine 先读取 tasks 当前 tokens_in / tokens_out / cost_cents，
     加上本次 reply 的增量后传入，不能只传本次 usage 覆盖累计值。
     费率按“分 / 1K tokens”解析为非负十进制数（从字符串构造 Decimal，不先经过 float）；
     本次费用增量为 input_tokens × input_rate / 1000 + output_tokens × output_rate / 1000，
     输入与输出费用合并后只按 ROUND_HALF_UP 舍入一次到整数分，再加到 tasks.cost_cents；
     非法或负费率按配置错误处理。
     model_replied 事件可带 usage 摘要。
2. 取消：
   - 保留 request_cancel(conn, task_id)（只置 cancel_requested=1，不带租约）。
   - 新增并导出：
     * cancel_task(conn, task_id, worker_id, lease_epoch, *, event=None) -> dict：
       要求当前 worker+epoch 且 status=running；status='cancelled'、pause_reason=NULL、
       cancel_requested=1；可选追加事件。
     * cancel_paused_task(conn, task_id, *, event=None) -> dict：
       要求 status=paused；status='cancelled'、pause_reason=NULL、cancel_requested=1；用户动作，不带 worker/epoch。
   - Engine 在 tick 开头、reserve_model_call 前、每个工具执行前、模型回复提交前、
     每个工具结果提交时、finish_step 前检查 tasks.cancel_requested；每次检查都重新查询数据库，
     不得使用 tick 开头缓存的 task 字典。为真则调用 cancel_task（带当前 worker+epoch），
     写入 turn_cancelled 事件并停止。检查顺序优先于预算和停滞。
   - 工具结果提交时的取消检查与回执、tool_finished 事件、停滞判定在同一个短事务内完成；
     先写回执/事件，再检查取消；取消命中时只落取消，不再写停滞暂停。
   - 正在执行的工具不强制终止；已经发生的回执继续落盘；尚未开始的下一个工具不再执行。
     取消请求在模型调用期间到达时，模型回复提交前取消；该模型调用仍计入 model_calls。
   - RunResult 增加 kind="cancelled"（reason="cancelled"）；run_task 对取消返回 1。
   - CLI --cancel TASK_ID：
     * running：调用 request_cancel，打印“已请求取消，执行者将在安全边界停止”；不等待、不直接改状态。
     * paused：若 pause_reason=unknown_effect，先打印明确警告“取消将放弃未确认的副作用；
       如需保留请先用 --resolve 核对”，再调用 cancel_paused_task；其余 paused 直接调用；
       最终打印 cancelled。不新增交互确认。
     * pending：调用 request_cancel，打印“已请求取消；任务启动后将在第一个安全边界取消”。
     * terminal：打印当前终态，不报错。
     * --cancel 不要求 LLM 配置，不修改其他字段。
3. 最小停滞检测：
   - 新增 runtime/stagnation.py：
     * ToolStep(tool_name, args, status, receipt, exit_code=None)（或等价的 dataclass）。
     * error_signature(tool_name, error_text, exit_code=None) -> str：
       仅对 status=error 的工具结果生成稳定指纹（哈希；不把原文写入事件）。
       Engine 以 redactor 后的工具回执文本作为 error_text，exit_code 传 None
       （shell 工具的报错文本已包含 Exit code）；不解析独立退出码字段。
     * call_signature(tool_name, args) -> str：对规范化 JSON 做稳定哈希。
     * 两个签名都必须使用 SHA-256 或等价稳定哈希（hashlib），不得使用 Python 内置 hash()；
       跨进程、跨恢复必须得到相同签名。
     * check_stagnation(recent_steps, repeat=3)：
       - 最近 repeat 条均为 error 且 error_signature 相同 → StagnationHit(kind="repeat_error", signature, count=repeat)；
       - 否则最近 repeat 条 call_signature 相同 → StagnationHit(kind="repeat_call", signature, count=repeat)；
       - 否则 None。错误规则优先。
     * recent_steps 必须按事件顺序取最近 repeat 条 tool_finished；每条从 tool_finished 的 batch/call_id
       关联 tool_calls 的 args_json、receipt_json、status、tool_name。
   - Engine 在每次工具结果落盘时检查：在写入回执和 tool_finished 事件的同一个短事务内，
     先写回执/事件，再检查取消（取消优先），若未取消再取最近 repeat 条做停滞判定；
     命中时在同一事务内追加 pause_task(stagnation) + turn_paused + stagnation_detected。
     stagnation_detected.data 含 kind、signature、count。设置 RunResult.stagnation_kind 后停止，
     本次运行不执行该批剩余工具，已落盘回执保留；--resume 后从剩余工具继续。
   - 停滞检查只在新工具结果落盘时触发；恢复时复用已有 success/error 回执不重复判定，
     避免从 paused(stagnation) --resume 时旧窗口立刻再次命中。
   - 停滞检查只看两条规则，不做无进展/跨 Turn 判断；本代不自动重规划。
   - PROMISE_STAGNATION_REPEAT 默认 3；该值只影响窗口长度。
4. RunResult 与统计：
   - RunResult 增加字段：budget_kind、stagnation_kind；kind 增加 cancelled。
   - 预算暂停：kind=paused、reason=budget、budget_kind=kind；
     停滞暂停：kind=paused、reason=stagnation、stagnation_kind=kind；
     取消：kind=cancelled、reason=cancelled。
   - 任务统计：run_to_completion 结束后 CLI/包装层可从 tasks 读取 model_calls、tokens_in、tokens_out、cost_cents；
     Engine 不打印。
5. CLI：
   - 新增 --log TASK_ID：不要求 LLM；按 events.seq 顺序打印 task 事件
     （seq、event_type、summary、data_json、created_at；缺失值用 -）。
   - 新增 --cancel TASK_ID：按上面取消语义；不要求 LLM。
   - --log / --cancel 与 --resume / --resolve / --list / 位置参数 task 互斥。
   - --list 保持现有列，并补 tokens_in、tokens_out、cost_cents；--log 不打印 prompt 正文或完整文件内容。
   - 正常任务交互保留 promise>：任务创建后打印 task_id，任务结束后打印状态、model_calls、
     tokens_in、tokens_out；由 agent.run_task 兼容包装输出，Engine 不 print。
   - --resume 与位置参数 task 互斥；预算参数对 --resume 生效；--max-model-calls 默认 None。
   - 只读/人工模式（--list / --log / --resolve / --cancel）不初始化模型、不要求 LLM 配置；
     预算参数与这些模式同用时统一报错，避免误解。
   - 所有 CLI 入口 finally 关闭自己创建的 SQLite 连接。
6. agent.run_task：
   - 签名保留：run_task(model, tools_map, history, task, max_model_calls, *, redactor=None,
     workspace=None, max_steps=None, max_tokens=None, max_cost_cents=None, max_runtime=None) -> int。
   - max_model_calls 可为 None；显式整数保持旧调用限制。新增预算参数传给 Engine。
   - 任务创建后打印 task_id；结束后打印 status/model_calls/tokens 统计；最终回答/错误/预算/停滞/
     取消提示沿用迭代 4 的 0/1 映射；取消返回 1。
   - 兼容包装仍负责 history 追加、event_sink 的 [tool] 输出和 0/1 语义；不修改 Engine 的打印边界。
7. tests：
   - 新增 tests/test_budget.py：默认不限（假模型连续 20 次工具请求后给最终回答能跑完）、
     max_model_calls=3 时第 3 次调用及其工具批执行完、下一次模型请求前 paused(budget) 且
     budget_exceeded.kind=model_calls；PROMISE_MAX_TOKENS 很小且需要下一次模型请求时 kind=tokens；
     steps/runtime/cost 各一条；到达上限后的 --resume 不重置 tasks.model_calls；
     取消 running（request_cancel + 执行者安全边界）落 cancelled 并保留已落盘回执；
     取消 paused 直接 cancelled；取消 pending 只请求；RunResult.cancelled/budget_kind。
     两次模型回复的 tokens/cost 累计（commit_model_reply 写绝对值）；无 usage 不累计；
     取消/无效回复不提交 usage；费率小数；输入/输出费用合并后按 ROUND_HALF_UP 单次舍入（含 .5 边界）；
     取消请求在模型/工具调用期间从另一数据库连接写入；下一个安全边界生效且已落盘回执保留；
     预算/取消检查读取最新 DB 状态。
   - 新增 tests/test_stagnation_min.py：同一工具同参数连续 3 次 → repeat_call；
     同一错误指纹连续 3 次 → repeat_error；连续 3 次 read 不同文件不误判；
     第 3 次后暂停且不执行剩余工具；事件 data 含 kind/signature/count；repeat 可配置。
     停滞命中时回执/暂停同事务（事务失败两者都回滚）；从 paused(stagnation) resume
     不重判旧窗口、剩余工具继续执行；取消与停滞同时成立时取消优先；
     两个签名在子进程不同 PYTHONHASHSEED 下稳定；error_signature 使用回执文本并支持可选 exit_code。
   - tests/test_engine_model.py、test_engine_tools.py：默认无上限；max 行为按新语义；
     预算/停滞/取消与 LeaseKeeper、恢复、事务的交互；取消标志跨连接可见；
     停滞/取消检查与工具回执同事务；从 paused(stagnation) resume。
   - tests/test_cli.py：--max-* 默认/显式/环境；--log/--cancel 无 LLM；--cancel 的 running/paused/
     pending/terminal 分支；--cancel 遇 paused(unknown_effect) 打印警告；--list/--log 输出；
     参数互斥；任务 ID/统计输出。
   - tests/test_run_task_compat.py：原有用例的 max 行为更新；“最后一次工具调用不执行”改为
     “执行完该批工具后暂停”；history 结果和 0/1 语义保持；取消返回 1。
   - tests/test_store.py：cancel_task / cancel_paused_task；commit_model_reply 对 tokens/cost 仍按传入绝对值写入（累计由 Engine 负责）；test_smoke/permission/redaction 全绿。
   - 测试必须用 monkeypatch 隔离 PROMISE_MAX_*、PROMISE_STAGNATION_REPEAT 和费率环境变量；
     不访问真实网络、不执行破坏性命令。
8. 只做本步：不改 tools.py、不改 runtime/state.py、不加数据库列、不做 schema 迁移；
   不写 context/verify/goal/sandbox；不实现流式输出、进程树回收、多会话服务或桌面端。
```

## 验收（自己跑，不看 AI 自述）

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

- 全量测试通过（迭代 1–4 的 144 项 + 迭代 5 新增）。
- 重点抽查：
  - 不设任何上限时，假模型连续 20 次工具请求后给最终回答可以跑完；
  - `max_model_calls=3`：第 3 次模型请求及其整批工具执行完成后，在下一次模型请求前
    `paused(budget)`，`budget_exceeded` 的 `kind=model_calls`；
  - `PROMISE_MAX_TOKENS` 很小且需要下一次模型请求时，`kind=tokens`；
  - `PROMISE_MAX_STEPS` / `PROMISE_MAX_RUNTIME` / `PROMISE_MAX_COST_CENTS` 各自触界；
  - 取消 running 任务：在工具/模型调用期间从另一数据库连接写入请求，任务在下一个安全边界落
    `cancelled`，已落盘回执保留；
  - `--cancel` 对 paused 直接落 `cancelled`（`unknown_effect` 先警告）；对 pending 只请求，不直接改状态；
  - 同一个工具同参数连续 3 次 → `stagnation`，`stagnation_detected.kind=repeat_call`；
  - 同一个错误指纹连续 3 次 → `kind=repeat_error`；连续 3 次 read 不同文件不触发；
  - 第 3 次命中 stagnation 后，本次运行不执行该批剩余工具；`--resume` 后从剩余工具继续，
    且不因旧窗口立刻再次暂停；取消与停滞同时成立时取消优先；
  - 停滞命中时回执与暂停同事务；模拟写入失败时两者都不落盘；
  - 两次模型回复的 tokens/cost 累计；无 usage 不累计；取消/无效回复只计 model_calls；费率按 ROUND_HALF_UP 单次舍入正确；
  - `--log` 能按 seq 展示预算/停滞/取消事件；`--list` 能看到任务终态；
  - `--max-model-calls` 缺省不再默认 8；`--resume` 保留 tasks.model_calls 累计值；
  - 迭代 4 的锁、租约、恢复、`run_task` 兼容、脱敏测试仍通过。

手工验证：
- 不设上限运行一个多轮任务；
- 设 `--max-model-calls 3`，任务暂停后用 `--resume` 继续；
- 另一终端 `--cancel <task_id>` 取消运行中任务；在慢工具执行中发起时，观察工具不被打断、
  回执落盘后任务才落到 `cancelled`；
- `--cancel` 一个 paused(approval_required/unknown_effect) 任务；unknown_effect 应先出现警告；
- `--log <task_id>` 查看 tool_finished、budget_exceeded、stagnation_detected、turn_cancelled；
- 同一工具同参数连续执行 3 次，任务停在 `paused(stagnation)`；`--resume` 后剩余工具继续，
  不立刻因旧窗口再次暂停；
- `--resume` 后 tasks.model_calls 仍为累计值；多次模型调用后 tokens/cost 累计；
  `--list` 可见 tokens 和终态；
- Ctrl+C 仍是 `paused(interrupted)`，不是 `cancelled`。

## 已知局限与边界

- **预算检查点是下一次模型请求前**：已经产生的最终回答不会因为 tokens/cost 越界被丢弃；触界后只阻止继续调用模型。
- **统计口径**：`model_calls` / `steps` / `runtime` 按单次运行重置；`tokens_in` / `tokens_out` / `cost_cents` 按 Turn 累计；`--resume` 保留累计统计。
- **费用是估算**：只有在设置 `PROMISE_COST_*_CENTS_PER_1K` 后才累计；不配置费率时 cost 永远为 0，`PROMISE_MAX_COST_CENTS` 不生效；费率按“分 / 1K tokens”，每次调用把输入与输出费用合并后按 ROUND_HALF_UP 一次性舍入到整数分。
- **无 usage 不累计**：模型不返回 usage 时，tokens/cost 不增长；配置的 `max_tokens` / `max_cost_cents` 在这些调用上不会触发。
- **未提交的模型回复不计 usage**：取消或无效回复导致未调用 `commit_model_reply` 时，只计 `model_calls`，不计 tokens/cost；费用统计会少算这些调用。
- **停滞只是最小检测**：只做同错误/同调用的连续规则；不做无进展判断，不做跨 Turn 判断，不是语义级“卡死”检测。
- **取消是协作式的**：不杀正在执行的工具；running 任务的取消依赖执行者在安全边界检查。`--cancel` 对 running 只请求，不等待；没有执行者时需要等租约过期后由下一次 `--resume` 处理。
- **paused 的取消是用户动作**：`cancel_paused_task` 不校验 worker/lease，只允许 paused；它放弃未处理的未知副作用，用户需自行确认；`unknown_effect` 上 CLI 会先打印警告。
- **pending 的取消**：只置 `cancel_requested=1`，必须等任务启动时才会在第一个安全边界落 cancelled。
- **Ctrl+C 与取消不同**：Ctrl+C 暂停为 `interrupted`，可由 `--resume` 继续；`--cancel` 是终态 `cancelled`。
- **`max_model_calls` 只作本轮运行限制**：旧的 `run_task` 调用方显式传整数仍有限制；传 None 由环境变量或无限决定。
- **没有 `tool_calls` 预算**：`steps` 只统计“模型请求 + 工具批次”轮次，一个 step 可含多个工具调用；本代不限制单批工具数量。
- **工具递归只在进程层出现**：内置工具之间不递归调用；`shell` 可启动子 agent/递归脚本，父任务预算不覆盖子任务，进程树回收/执行隔离在迭代 10。
- **没有手动安全暂停入口**：用户主动暂停只有 Ctrl+C（可能中断当前工具）；预算/停滞暂停在安全边界生效；本代不新增 `--pause`。
- **`PROMISE_HOME` 中仍有原始工具参数**：`pending_calls_json` / `tool_calls.args_json` 为执行所需明文；目录应按敏感数据保护。
- **`exec_pid` 仍是 Engine 进程 PID**：真实 shell 子进程树不追踪，进程树回收留到迭代 10。
- **没有流式模型/工具输出**：显示进度仍靠已提交事件，实时性留给后续事件流迭代。
- **没有 schema 迁移**：`tokens_in` / `tokens_out` / `cost_cents` / `cancel_requested` 复用既有列。
- **`permission_mode` 仍不入库**：恢复时由用户显式传入；系统提示仍来自创建时快照。
- **`approval_required` 仍是占位**：真正的证据验收在迭代 7。
- **`--log` 输出事件摘要**：不写 prompt 正文、完整文件内容或原始 tool args；大型事件可能被截断/省略。

## 收尾

1. `git commit -m "迭代5 —— 动态预算、取消、用户干预与最小停滞检测"`；
2. `docs/精简版本设计文档/iterlog.md` 追加迭代 5 一节，冻结新增接口、环境变量、事件 data 字段、
   预算/取消/停滞语义与已知限制；
3. 更新路线图「状态」列：迭代 5 → 完成；
4. README 补：默认不限模型调用、预算环境变量/CLI、`--cancel`/`--log`、任务统计输出、取消与 Ctrl+C 的区别、已知局限。

## 风险与回滚

- **迭代 4 兼容**：默认 `max_model_calls` 从 8 改为 None；最后一轮工具调用的行为从“不执行”变为“执行完后暂停”。这是迭代 5 的明确变更，必须同步更新 `test_engine_model.py` 和 `test_run_task_compat.py`，并保留旧调用方显式传整数的能力。
- **预算触界与最终回答**：不要在模型回复提交后追罚最终回答；预算检查在下一模型请求前；测试要覆盖“最终回答超过 token 但不误暂停”。
- **取消竞态**：取消请求可能在模型调用/工具执行中到达；只在安全边界改状态；每个检查点重新读取 DB；工具回执提交时与取消/停滞检查同事务；不要杀正在执行的工具；不得覆盖已落盘回执；`cancel_task` 必须带 worker+epoch。
- **停滞误判**：`read` 不同文件不能算重复调用；错误指纹用工具名 + 脱敏回执文本的哈希（shell 文本已含 `Exit code`），`exit_code` 传 None；必须用 SHA-256 等稳定哈希；`repeat` 可配置；不要把签名原文写入事件。
- **测试环境隔离**：预算/费率/停滞环境变量会污染其他测试；用 monkeypatch；conftest 只隔离 `PROMISE_HOME`。
- **任务 ID/统计输出**：`run_task` 是旧接口，新增任务 ID/统计输出要确认 `test_smoke`、`test_redaction` 的 stdout 断言仍成立；不要把统计写成会泄露原始内容。
- **费用估算**：默认费率为 0；未配置费率时不要声称 cost 预算有效。
- **回滚**：先实现 `stagnation.py`、repo cancel 和 Engine 预算/取消，再切换 CLI/`run_task`；失败可回退 `agent.py`/`cli.py`，Engine 的接口改动按需保留/回退。
