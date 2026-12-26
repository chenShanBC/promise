# 迭代 6 迭代稿：上下文预算与历史摘要

> 来源：`docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` 第 6 行 + v3 手册迭代 6（素材库）+ 迭代 5 iterlog 冻结接口。
> 前置：迭代 5 完成（动态预算、取消、最小停滞；185 项测试通过）。
> 总体设计：`docs/精简版本设计文档/03、Promise-Agent-上下文记忆系统设计.md` 是跨迭代总体设计；本稿是迭代 6 的基础施工稿，落地前应按总体设计的阶段 1 补齐工具结果裁剪、溢出恢复、trigger/target 等强化项。
> 性质：本次迭代的唯一权威稿；细节若与 v3 手册或迭代 5 稿冲突，以本文件为准。收尾后归档，不再回改。
> 设计参考（只借原则，不引入依赖）：长任务工程化手册的分层记忆思路——固定层永远保留、历史压成结构化摘要、原始记录永久保留并按需检索。

## 本稿采用的关键决策

1. **本代压缩范围是当前 Turn 的 `messages_json`**：`history_json`（系统提示、调用方传入的既有会话历史）作为固定初始上下文全额计入预算，不摘要、不裁剪；跨 Turn 的会话历史压缩与统一上下文留给迭代 8 及后续。这样摘要的 `covers_step_range` 只描述本 Task 的 step，不与跨 Turn 历史混在一起。
2. **精确预算**：`可用输入预算 = 模型上下文窗口 − 输出预留 − 工具定义开销 − 固定注入开销 − 安全余量`；若设置了 `PROMISE_CONTEXT_TOKEN_LIMIT`，再取 `min`。结果 ≤ 0 时不再调用主模型，直接 `pause(context_limit)`。
3. **固定注入**：`history_json` 中的全部消息 + 当前 Turn 原始任务（`messages_json` 的第一条 HumanMessage，若存在）。固定注入只出现一次，不在后续“最近消息”中重复。
4. **摘要范围**：只摘要**已完成的 step**，首个摘要从 `[1, to_step]` 起算，之后必须从旧摘要的 `from_step` 接续到新的 `to_step`；当前未完成的工具批次不进入摘要范围。`covers_step_range` 不允许有空洞或回退。
5. **最近轮次按 token 预算保留**：从最新完整 step 往前保留尽可能多的完整 step，至少保留最近一个完整 step；其余更早的完整 step 作为本次摘要范围。不得用固定轮数代替 token 判断。
6. **触发条件**：当前上下文估算超过可用预算的 70%，或 `step_count` 相对旧摘要的 `covers_step_range[1]` 新增达到 `PROMISE_SUMMARY_EVERY`（默认 10）步，且存在尚未覆盖的已完成 step。同一 tick 最多触发一次摘要；摘要失败后同一 run 不重试同一个 `to_step`。
7. **结构化摘要**：调用一次模型，输入必须含旧摘要（若有）和本次要压缩的原始消息；输出只能是 JSON：
   `{"done":[],"decisions":[],"failed_attempts":[],"next_steps":[],"open_questions":[],"covers_step_range":[from_step,to_step]}`。
   新摘要必须合并旧摘要内容；解析失败或 `covers_step_range` 不连续时保留旧摘要，不覆盖。
8. **摘要落库方式**：摘要写入 `task_snapshots.summary_json`，随一个新版本快照落库；`messages_json` / `history_json` 原文永不因摘要改写。`commit_model_reply` 在未显式传 `summary_json` 时继承当前最新快照的摘要，避免下一次模型回复把摘要丢掉。
9. **摘要模型调用也是模型请求**：摘要调用计入 `tasks.model_calls` ／本轮 `run_model_calls` 与 token/cost，计入 `model_requested`（data 增加 `purpose="summary"`），但不增加 `run_steps`、不写 `model_replied`。摘要成功写 `context_summarized` 事件；失败不写摘要、不累计 usage、保留旧摘要。取消仍优先于摘要。
10. **摘要 JSON 中所有字符串在落库前经过 redactor**；事件只记录 `covers_step_range` 等摘要元数据，不把摘要正文或原始消息正文写进事件。
11. **组装顺序**：固定注入 → 摘要消息（若有，带 `covers_step_range`）→ 摘要覆盖范围之后的最近消息。摘要覆盖范围内的原始消息不再进模型；仍超预算时，对较旧的尾消息按“前 800 字符 + `…[已截断]…` + 后 400 字符”截断；当前未完成批次和固定注入不裁剪。必保内容本身超预算则 `overflow=True`。
12. **原始消息检索**：`repo.search_messages` 与 `repo.get_messages` 只查当前任务原始 `messages_json`，不查摘要；`--recall TASK_ID KEYWORD` 是只读人工回溯入口，不需要 LLM。
13. **兼容与边界**：不改 schema、不给 `tool_calls` / `messages` 加列；不改 `tools.py`、`runtime/state.py`；不改 `get_model_messages` 的对外语义。主循环内部改用 `build_context` 生成模型输入，历史追加和原始快照仍走现有 `messages_json`。

## 参考的成熟实践（只借原则）

- **固定层永不压缩**：SystemMessage、原始目标、用户约束每次必带；摘要只压缩步骤历史，不替代目标和约束。
- **摘要可追溯**：摘要不是“模型自由发挥的一段话”，而是固定字段的 JSON，并记录覆盖的 step 区间。
- **原文永久保留**：摘要只影响下一次模型输入，不改原始消息；需要时能按 step 区间或关键词找回原文。
- **Token 驱动**：预算先逐项扣除输出预留、工具定义、固定注入和安全余量，不用“窗口 × 0.6”或固定保留 N 轮来拍脑袋。

## 提示词（整段复制给 AI）

```
【项目约束（每次迭代都带上）】
1. 只增量修改，不重写 agent.py / tools.py 核心实现，原函数签名与 CLI 用法保持兼容。
2. 新能力放独立文件/目录，尽量不改核心文件；旧用法与 tests/test_smoke.py 必须继续通过。
3. 只做指定的一步，不顺手实现后续步骤，不换框架或无关模块。
4. 配置、密钥、阈值走环境变量，禁止硬编码；密钥、提示词正文、完整文件内容不得写进日志和事件。
5. 新增行为配 pytest 单测；用假模型 / 替身执行器，不发真实网络请求，不执行破坏性命令。
6. 数据库写入事务一致：状态、事件、快照/回执同事务提交，失败全回滚。
7. 完成后输出：①改动文件清单 ②核心实现思路（≤5条）③测试命令与预期结果 ④已知局限与边界。

本次迭代目标：
新增上下文预算、结构化历史摘要和原始消息检索。新增 runtime/context.py、runtime/summarizer.py、tests/test_context.py；修改 runtime/engine.py、store/repo.py、store/__init__.py、cli.py 及现有测试。保持迭代 1–5 测试通过。

1. 配置与预算：
   - Engine 构造增加可选参数：model_context_window=None、output_reserve=None、
     context_safety_ratio=None、context_token_limit=None、summary_every=None。
     参数为 None 时读取环境变量；环境变量不存在时使用默认值：
     PROMISE_MODEL_CONTEXT_WINDOW=64000、PROMISE_OUTPUT_RESERVE=4096、
     PROMISE_CONTEXT_SAFETY_RATIO=0.1、PROMISE_SUMMARY_EVERY=10。
     PROMISE_CONTEXT_TOKEN_LIMIT 未设置时表示不额外设上限；设置时必须是正整数。
   - 环境变量缺失/空值表示默认；非法值（非正整数、比例不在 [0,1)）按配置错误处理。
     显式传入值优先于环境变量。
   - 预算公式（context.compute_budget）：
       可用 = model_window − reserve_output − tool_tokens − fixed_tokens
              − int(model_window × safety_ratio)
       若 token_limit 非空再取 min(可用, token_limit)
       结果用 max(0, ...) 截断。
     tool_tokens 来自 estimate_tool_tokens(tools_map)，fixed_tokens 来自固定注入。
   - compute_budget(model_window, reserve_output, tool_tokens, fixed_tokens,
                    safety_ratio=0.1, token_limit=None) -> int
     提供独立纯函数，方便手算测试。
2. runtime/context.py：
   - estimate_text_tokens(text: str) -> int：优先使用已安装的 tiktoken；不可用、
     加载失败或不是 str 时回退 ceil(len(text) / 2.5)。不要为此新增必需依赖。
   - estimate_tokens(messages) -> int：按消息 content、name、tool_calls/args 的文本估算；
     不能只数消息条数。
   - estimate_tool_tokens(tools_map) -> int：把每个工具的名称、描述、参数 schema
     序列化后估算；每轮请求重新估算。
   - messages_with_steps(messages) -> list[tuple[int, BaseMessage]]：
     step 0 为原始任务/第一条 AI 工具调用之前的消息；每遇到一个带非空 tool_calls 的
     AIMessage 就进入下一个 step，该 AIMessage 及其后的 ToolMessage 属于该 step；
     无 tool_calls 的最终 AI 消息沿用当前 step。派生 step 必须与批次/step_count 对齐。
   - build_context(task_id, snapshot, tools_map, *, model_window, reserve_output,
                   safety_ratio=0.1, token_limit=None) -> (messages, overflow, budget)：
     * 固定注入 = snapshot.history_json 的全部消息 + 当前任务第一条 HumanMessage；
       不得重复加入这条 HumanMessage。
     * 从 summary_json 取出 covers_step_range；摘要覆盖范围内的消息不再进模型。
     * 摘要消息（若有）用 SystemMessage，内容明确写“历史摘要（覆盖 step from-to）”
       并附结构化 JSON；它只存在于本次模型输入，不写回 messages_json。
     * 摘要范围之后的最近消息按原顺序保留；当前未完成批次必须完整保留。
     * 仍超预算时，按从旧到新的顺序对尾消息做前 800 / 后 400 截断；固定注入和
       当前未完成批次不裁剪。必保内容本身超预算 -> overflow=True，且不裁剪必保内容。
     * 返回的 budget 是 compute_budget 的结果；budget ≤ 0 时 overflow=True。
3. runtime/summarizer.py：
   - 只做判断、范围选择、模型调用与 JSON 校验；不直接读写数据库、不持有 lease。
   - 提供等价功能：
     * summary_coverage(snapshot) -> (from_step, to_step)，无摘要时为 (0,0)。
     * should_summarize(snapshot, *, step_count, estimated_tokens, budget,
                        summary_every) -> bool：估算超过 budget 的 70%，或
       step_count - 旧 to_step >= summary_every，且存在未覆盖的已完成 step。
     * choose_summary_range(snapshot, *, step_count, estimated_tokens, budget,
                            summary_every) -> (from_step, to_step) | None：
       只覆盖已完成的 step；至少保留最近一个完整 step，不得覆盖当前未完成批次；
       从最新完整 step 往前按 token 预算保留更多完整 step，不能用固定轮数代替。
     * summarize(model, previous_summary, messages, *, from_step, to_step,
                 redactor=None) -> dict | None：
       调用模型一次，输入包含旧摘要（若有）、本次要压缩的原始消息和明确的 JSON 输出
       要求；只接受 JSON 对象，所有字段都必须符合：
       {"done":[],"decisions":[],"failed_attempts":[],"next_steps":[],
        "open_questions":[],"covers_step_range":[from_step,to_step]}。
       新摘要必须合并旧摘要内容；from_step 必须等于旧摘要的 from_step（无旧摘要时为 1），
       to_step 必须等于本次传入的 to_step；校验失败返回 None，不抛异常改变任务状态。
       所有字符串字段在返回前用 redactor 处理。
   - 摘要输入估算超过可用预算时，不调用摘要模型；由 Engine 走 context_limit。
4. 摘要触发与落库：
   - Engine 在 await_model 开头按“取消 → 预算 → 可选的摘要 → 重新检查取消/预算 →
     build_context → 主模型请求”的顺序处理；摘要触发判断使用当前固定注入、现有摘要
     和当前消息的估算 token（可先 build_context 或用同一估算函数）；摘要后预算可能
     刚好触界，必须重新检查，并用新的 summary 重新 build_context。
   - 摘要调用用 reserve_model_call 计入 model_calls，增加本轮 run_model_calls；
     它不增加 run_steps，不写 model_replied。摘要调用也写 model_requested，
     data 增加 purpose="summary"；主模型请求保持原有事件形状。
   - 摘要成功：用新增 repo.save_summary 写新版本快照与 context_summarized 事件，
     usage 按迭代 5 的绝对值累计方式写入 tasks.tokens_in / tokens_out / cost_cents。
   - 摘要失败（模型异常、非 JSON、字段/范围校验失败）：保留旧摘要；不写
     summary_json、不写 context_summarized、不累计 usage；已计入的 model_calls 不回退。
     同一 run 对同一 to_step 不重复重试。
   - 摘要模型调用前后都做取消检查；取消命中时按迭代 5 取消语义停止，不保存摘要。
5. store/repo.py 与 store/__init__.py：
   - 新增并导出 save_summary(conn, task_id, worker_id, lease_epoch, *,
     summary, tokens_in=None, tokens_out=None, cost_cents=None, event=None) -> dict：
     要求当前 worker+epoch 且 status=running；把最新快照的 phase/history/messages/
     pending_calls/cursor/candidate_answer 原样复制到新版本，summary_json 写新摘要，
     按需把 tokens/cost 绝对值写入 tasks；可选追加事件；返回新快照。
   - commit_model_reply 的 summary_json 参数为 None 时，继承当前最新快照的 summary_json；
     显式传入时才覆盖。finish_step 只更新最新快照的 messages/phase/pending/cursor，
     必须保留 summary_json。
   - 新增 search_messages(conn, task_id, keyword, *, limit=20) -> list[dict]：
     只在当前任务的 messages_json 原文中按关键词/子串查找，不查 summary；
     返回按消息顺序排列的 {step, role, snippet}，snippet 控制在约 200 字符内。
   - 新增 get_messages(conn, task_id, step_from=None, step_to=None) -> list[BaseMessage]：
     按 messages_with_steps 派生的 step 过滤；None 表示不限；保持原顺序。
   - 以上函数均导出到 store/__init__.py；不改表、不加列。
6. Engine：
   - 构造注入 context/summarizer 需要的配置；主模型调用改用 build_context 的结果。
     get_model_messages 的既有对外语义保持不变，不删除/不改变旧测试依赖的行为。
   - build_context 报告 overflow=True 或 budget ≤ 0 时，调用 pause_task(context_limit)，
     写 turn_paused（data 含 budget、estimated_tokens、overflow、reason 等说明），
     不调用主模型请求。
   - 摘要、上下文组装和主模型请求都必须尊重迭代 5 的取消/预算检查与 lease 栅栏。
7. CLI：
   - 新增 --recall TASK_ID KEYWORD：不要求 LLM；调用 search_messages 并打印 step、role、
     snippet；与 --resume / --resolve / --list / --log / --cancel / 位置参数 task 互斥；
     与预算参数同用时按现有只读模式规则报错。
   - --recall 不修改任务、不写事件；连接在 finally 关闭。
8. tests/test_context.py（至少）：
   - compute_budget 与手算逐项相减一致：window=64000、reserve=4096、tool_tokens、
     fixed_tokens、safety=0.1；不得是窗口 × 0.6；设置 token_limit 时取 min。
   - 构造 20 轮超长工具输出（配置为只让 token 阈值触发一次）：摘要调用一次；
     压缩后估算用量 ≤ 预算；SystemMessage、原始目标仍在；最近完整 step 仍完整；
     摘要覆盖范围不再进模型。
   - 第二次摘要：输入含旧摘要；输出范围从最早 from_step 接续到最新 to_step，
     不是从本次 from_step 重新起算；多次后仍连续。
   - 摘要后 messages_json 原文不变，search_messages 仍能搜到摘要前的原文。
   - 必保内容超预算 -> overflow=True；budget ≤ 0 -> context_limit 暂停且不调用主模型。
   - 摘要失败/非法 JSON/范围不连续：保留旧摘要、不写事件、不累计 usage；
     摘要调用仍计入 model_calls；取消优先于保存摘要。
   - commit_model_reply 未传 summary_json 时保留摘要；save_summary 原子性；
     context_summarized.data 含 covers_step_range；摘要调用 model_requested 带 purpose。
   - 更新 tests/test_cli.py：--recall 只读、无 LLM、输出字段、互斥与参数校验。
   - 更新 tests/test_store.py：save_summary、摘要继承、search_messages/get_messages 的
     step 归属和范围。
   - 迭代 1–5 原有测试全部通过；测试用 monkeypatch 隔离 PROMISE_* 配置。

只做本步：不改 tools.py、不改 runtime/state.py、不加数据库列、不做 schema 迁移；
不写 verify/evidence/goal/sandbox；不实现流式输出或进程树回收。
```

## 验收（自己跑，不看 AI 自述）

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

- 全量测试通过（迭代 1–5 的 185 项 + 迭代 6 新增）。
- 重点抽查：
  - `compute_budget` 与手算逐项相减一致；`PROMISE_CONTEXT_TOKEN_LIMIT` 生效；
  - 构造超长工具输出的任务，摘要后入模估算不超过预算，SystemMessage、原始目标、
    最近完整 step 仍在；
  - 摘要覆盖范围内的原始消息不再进入模型输入，但 `messages_json` 原文未改，
    `search_messages` 仍能搜到；
  - 第二次摘要的输入包含旧摘要，`covers_step_range` 从 `[1, ...]` 连续累积；
  - 摘要调用只发生一次/每个触发 tick，失败不无限重试；
  - `overflow` 或预算 ≤ 0 时任务进入 `paused(context_limit)`，不发起主模型请求；
  - `summary_json` 在下一次正常模型回复后仍保留；
  - `--recall` 不要求模型配置，按 step/role/snippet 输出，不修改任务；
  - 迭代 1–5 的预算、取消、停滞、恢复、CLI 兼容测试全部通过。

手工验证：
- 在临时工作区构造一个多轮长任务（或直接注入超长工具输出），观察
  `context_summarized` 事件和 `summary_json`；
- 用 `--recall <task_id> <keyword>` 找回摘要之前的原文；
- 将 `PROMISE_MODEL_CONTEXT_WINDOW` 设得很小，观察 `context_limit` 暂停与恢复；
- 配置很低的 `--max-model-calls`，确认摘要调用也会占用模型调用预算。

## 已知局限与边界

- **只压缩当前 Turn**：`history_json`（系统提示和既有会话历史）按固定上下文计入预算，
  不摘要、不裁剪；如果初始历史本身超过预算，会 `paused(context_limit)`。跨 Turn
  历史的统一压缩留给迭代 8 及后续。
- **摘要调用是真实模型调用**：会计入 `model_calls`、tokens/cost；预算只够一次时，
  摘要可能先消耗掉这次额度，随后主模型请求按 `budget` 暂停。失败/非法 JSON 的摘要
  不累计 usage，但已计入的 model_calls 不回退。
- **单次摘要、无分块**：一次摘要只调用模型一次；摘要输入本身超过可用预算时不发送，
  直接 `context_limit`。摘要质量取决于模型，冲突或遗漏无法由本代自动判定。
- **Token 估算不是账单**：优先 tiktoken，缺失时按字符数/2.5 估算；工具定义、协议开销
  和 tokenizer 差异可能导致实际用量与估算不同，预算应留安全余量。
- **摘要可能丢失细节**：结构字段固定，但模型可能漏记；原始消息仍可检索，不能把摘要
  当作完整证据。`--recall` 只查当前 Turn 的原始 messages_json，不查摘要和 history。
- **`covers_step_range` 以本 Task 的已完成 step 为准**：当前未完成批次、固定注入和
  history 不在摘要范围内；摘要范围不能替代真实的 step/批次记录。
- **`approval_required` 仍是占位**：正常答完仍暂停，证据验收在迭代 7；本代不实现
  completed 语义。
- **无 schema 迁移**：仍使用现有 `task_snapshots.summary_json`；不改 `tools.py`、
  `runtime/state.py`，不新增表或列。

## 收尾

1. `git commit -m "迭代6 —— 上下文预算与历史摘要"`；
2. `docs/精简版本设计文档/iterlog.md` 追加迭代 6 一节，冻结新增接口、环境变量、
   `summary_json` 结构、`context_summarized` / `context_limit` 事件 data、摘要调用
   预算口径与已知限制；
3. 更新路线图「状态」列：迭代 6 → 完成；
4. README 补：上下文预算环境变量、摘要/检索入口 `--recall`、原始消息保留与已知局限。

## 风险与回滚

- **摘要丢失**：优先保证 `commit_model_reply` / `finish_step` 不覆盖已有 `summary_json`；
  先用测试锁定“摘要后下一次正常回复仍保留摘要”，再接入主循环。
- **无限摘要**：必须记录本次 run 已尝试的 `to_step`，失败或已覆盖时不重复；摘要后
  仍超预算走截断或 `context_limit`，不能在同一 tick 循环调用模型。
- **上下文与原始状态混淆**：摘要、截断只作用于 build_context 的返回值，不改
  `messages_json` / `history_json`；检索必须继续能命中原文。
- **预算回归**：摘要调用会计入 model_calls 和 usage；同步更新迭代 5 预算测试，
  确保默认不限、显式上限、取消/停滞优先级不被破坏。
- **顺序回归**：build_context 不得重复原始 HumanMessage，不得把摘要覆盖范围内的消息
  再次放进尾消息；摘要消息使用独立 SystemMessage，不写回快照。
- **回滚**：先实现 context.py、summarizer.py 和 repo 查询/摘要接口，再接入 Engine；
  失败可回退 Engine 的上下文组装，保留独立的预算计算与摘要纯函数。
