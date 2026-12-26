# Promise-Agent 上下文记忆系统设计

> 定位：跨迭代总体设计 v1（2026-12-26）。本文不是某一代的施工稿；`iterations/iter06.md` 是“会话内上下文压缩”的第一个可执行切片，长期记忆和更强的压缩能力在后续阶段落地。
> 设计参考：[wish 上下文压缩](D:/study/myself/Benchmark/wish/core/src/session/context/compaction.rs)、[Emperor 记忆文档](D:/study/myself/Benchmark/emperor-agent/docs/user/models-memory-attachments.md)、[Harness 压缩实现](D:/study/myself/Benchmark/Deepseek-Harness/packages/compaction/compaction-basic/README.md)、[Codex compact](https://github.com/openai/codex/blob/main/codex-rs/core/src/compact.rs)、[PiDeck agent-memory](D:/study/myself/Benchmark/piDesk/docs/agent-memory.md)。

![Promise-Agent 上下文记忆系统三层平面图](assets/context-memory-system.png)

*图 1：上下文平面、执行与原始日志平面、长期记忆平面，以及检查点、核心记忆和 episode 的流向。*

## 0. 一页结论

**不要试图用一个“最近 N 条 + 摘要”的机制同时解决所有问题。** 把系统拆成三个互相配合、但各自有真相源的平面：

1. **上下文平面**：模型这一次请求实际看到什么。用 token 预算、工具结果裁剪、压缩 checkpoint 和最近原文控制，目标是“不爆窗口、不丢当前任务”。
2. **原始日志平面**：发生过什么。append-only 事件/消息/工具回执，是证据和回溯来源；压缩和摘要都不能改写它。
3. **长期记忆平面**：哪些知识和偏好值得跨会话保留。结构化、带作用域、带来源、带版本，写入保守，按需检索；不能靠把历史全塞进 MEMORY.md。

`iter06` 目前只覆盖了上下文平面的一部分。v1 应该先把上下文平面做扎实，再单独做长期记忆；不要现在把五层个人助理记忆整套塞进迭代 6。

**v1 “足够用”的边界：**

- 上下文：精确 token 预算；工具结果先裁剪；结构化 checkpoint；溢出恢复；边界校验；原始消息可检索。
- 长期记忆：`user` / `project` / `global` 三种作用域；`preference` / `fact` / `decision` / `lesson` / `episode` 五类条目；精确增删改、版本、墓碑、去重、FTS 检索、记忆工具。
- 暂不做：向量检索、自动把摘要提升为长期记忆、模型整份重写 USER/MEMORY 文件、跨设备同步、记忆整理员自动改用户画像。

## 1. 参考实现给出的共同结论

| 实现 | 最值得借鉴的结论 |
|---|---|
| wish | 压缩是受控的上下文变换，不是“覆盖历史”；摘要是一等消息，有覆盖游标（compaction cursor）；token 估算要用真实用量校准；原始历史要可检索、可裁剪 |
| Emperor | 长期记忆和会话压缩是两套东西；记忆文件有版本快照；压缩先裁剪超长工具结果再摘要；支持溢出恢复、分段摘要、失败重试；摘要只改变模型看到的会话，不改长期记忆和原始日志 |
| Harness | 一个统一的 token meter 给所有决策报价；触发阈值、保留比例、headroom、摘要输出上限分开配置；先 prune 再 compress；摘要必须确实变小；保留 system/tool 边界；有日志锁和失败恢复 |
| Codex | 自动压缩以 checkpoint 形式替换旧历史，保留最近上下文和 pending 输入；同时说明了自动压缩的风险：历史丢失、重复计 token、摘要链过长 |
| PiDeck agent-memory | 长期记忆要条目化、可去重、可追溯、可导入导出；Markdown 和 SQLite 只能有一个真值源；写入必须经过统一闸门；记忆需要工具化检索，而不是每轮全量注入 |

共同原则可以压成八条：

1. **原始日志永远是证据，摘要/记忆只是派生视图。**
2. **按 token 预算，不按消息条数。**
3. **先裁剪工具结果，再摘要，最后才考虑暂停或丢弃。**
4. **压缩必须事务化、可校验、可回滚；摘要必须比被替换内容小。**
5. **固定内容、工具定义、待执行工具批次和工具调用对不能被破坏。**
6. **长期记忆写入比上下文压缩更保守；模型不能无审核地改写全部长期记忆。**
7. **记忆只有被检索/激活才生效；能按需检索的不要每轮全量注入。**
8. **先做确定性检索和版本化，向量、自动提炼、跨设备同步放到后面。**

## 2. 分层模型

| 层 | 内容 | 是否进模型 | 写入策略 | 生命周期 |
|---|---|---|---|---|
| L0 固定上下文 | 系统提示、项目说明、用户约束、当前目标 | 每次必带 | 任务创建/配置 | 当前请求 |
| L1 工作上下文 | 最近完整 step 的原文、当前未完成批次 | 每次必带 | 自动追加 | 当前任务 |
| L2 压缩检查点 | 覆盖一段已完成 step 的结构化摘要 | 命中后注入 | 压缩器生成，带来源范围 | 当前任务，可被新检查点取代 |
| L3 原始日志 | 全部事件、消息、工具调用和回执 | 默认不注入 | append-only | 长期保留/按策略归档 |
| L4 长期记忆 | USER / PROJECT / GLOBAL 的稳定事实、偏好、决策、教训 | 小核心常驻，其余按需 | 用户明确或审核后写入 | 跨会话，版本化 |
| L5 情景记忆 | 会话/任务级 episode，可按日期、项目、任务检索 | 默认不注入 | 任务结束后自动生成 | 长期保留，可归档 |
| L6 检索/激活 | `--recall`、`memory_search`、`memory_get`、自动核心注入 | 检索结果按需 | 只读 | 按查询 |

关键分割：

- **检查点（L2）**描述“当前任务做到哪一步”，面向继续执行。
- **情景记忆（L5）**描述“那次会话发生了什么”，面向以后回看。
- **长期记忆（L4）**描述“以后都应该知道的稳定事实/偏好/决策”，面向跨会话复用。
- **原始日志（L3）**是证据，任何摘要和记忆都能回指它。

## 3. 上下文平面

### 3.1 固定注入

每次模型请求必须包含，且不能被压缩：

- SystemMessage / 项目说明 / 工作区规则；
- 当前任务的原始目标与用户约束；
- 当前未完成工具批次（assistant tool call + 已产生的 ToolMessage）；
- 工具定义和协议本身。

固定内容只出现一次。原始任务目标不能既在固定注入里，又在“最近消息”里重复。

### 3.2 Token 预算

预算不能是“窗口 × 0.6”。建议按模型路由分别计算：

```text
usable = W - O - H - T - F - S

W = 模型上下文窗口
O = 为本次输出预留的 token
H = 压缩 headroom，建议默认 8192，可按模型覆盖
T = 工具定义开销
F = 固定注入开销
S = 安全余量
```

- `W` 来自模型配置；不能只知道全局 env，至少要支持“模型路由 → 窗口/输出上限”的映射。
- `T`、`F` 每轮重新估算；工具定义变化后不能复用旧值。
- `S` 用较小比例或整数余量；估算器不精确时宁可保守。
- 如果 `usable <= 0`，直接暂停为 `context_limit`；不要调用主模型，也不要把固定内容裁掉。
- **估算优先用真实用量校准**：每次模型回复的 `usage_metadata` 可以校准下一轮估算；没有真实用量时用字符/token 启发式。

### 3.3 触发、保留与目标

参考 Harness/Emperor 的参数化方式，不要只留一个 70%：

- **trigger**：上下文达到该值就触发裁剪/压缩。建议 `min(0.8W, W - O - H)`，并对小窗口配置降级。
- **retain**：压缩后至少保留多少最近原文。建议按 `W - O` 的 16% 计算，或配置绝对 token 数。
- **target**：压缩后希望降到 trigger 以下的目标值；建议 `target < trigger`，否则会反复触发。
- **summary 输出上限**：摘要模型一次最多输出多少 token，防止摘要本身变成新的膨胀源。
- **最大重试**：同一次压力事件允许多少次裁剪/摘要/溢出重试；建议有限次数（例如 1 次摘要重试 + 1 次溢出重试），失败后暂停或提示。

触发依据应是“当前请求的估算 + 最近真实用量”，不是 `step_count` 或固定轮数。每 N 步打一次 checkpoint 可以作为辅助触发器。

### 3.4 先裁剪工具结果

压缩前先做无模型调用的裁剪：

- 只针对已经完成、已经进入历史的大工具结果；
- 保留头部 + 中间标记 + 尾部，例如默认阈值 8192 字符、头部 4096、尾部 1024（可按项目配置）；
- 原始工具结果仍保存在 L3 日志，模型只看到裁剪版本；
- **当前未完成批次、刚产生但模型还没看过的工具结果不裁剪**；
- 裁剪不改变工具调用/结果配对；
- 裁剪后重新估算；如果已经低于 trigger，就不必调用摘要模型。

这是编码 Agent 性价比最高的一步：很多长任务不需要摘要，只需要把 `shell` / `read` 的巨大输出裁掉。

### 3.5 压缩检查点

压缩只针对**已完成且可安全切分**的区间：

- 按 step / turn 组织，不拆开 assistant tool call 和它的 ToolMessage；
- 不压缩固定内容、工具定义、当前未完成批次、刚提交的 pending 用户输入；
- 摘要输入包含旧摘要（如果有）+ 本次要压缩的原始消息；
- 输出固定 JSON，必须容易校验；
- `covers_step_range` 连续累积，不能从本次区间重新起算；
- 摘要必须比原区间小；否则回退；
- 摘要写入后，原始 `messages_json` / L3 日志不改；
- 摘要作为一条带明确标记的 checkpoint 消息进入模型上下文，例如：

```text
[历史检查点 | 覆盖 step 1-12 | 来源 event 100-420]
{结构化摘要 JSON}
```

推荐摘要字段：

```json
{
  "goal": "当前目标和约束",
  "done": ["已完成的事项"],
  "decisions": ["关键决策及原因"],
  "files": ["改动或检查过的文件及当前状态"],
  "failed_attempts": ["失败尝试与结论"],
  "next_steps": ["下一步"],
  "open_questions": ["尚未确定的问题"],
  "critical_context": ["命令、环境、分支、关键数据引用"],
  "covers_step_range": [1, 12],
  "covers_turn_range": [1, 1],
  "source_event_range": [100, 420]
}
```

`goal` 建议短小，详细信息仍由固定目标承载。`files`、`failed_attempts` 等字段是给续跑模型看的“导航”，不是证据；需要时回查原始日志。

### 3.6 分段摘要

如果“待压缩区间 + 旧摘要 + 指令”本身超过摘要模型窗口，不能直接把它发出去：

- 按 step 和工具调用边界切块；
- 每块分别摘要；
- 最后合并成新的累计 checkpoint；
- 任何一段失败都保留旧 checkpoint，不半写；
- 记录使用的是单次还是 map-reduce 摘要。

这一点在工具输出非常长的任务里不是可选项；否则会出现“需要压缩时摘要请求自己先超限”。

### 3.7 溢出恢复

估算终究不是账单。模型服务返回 context window 超限时：

1. 先做一轮最大程度的安全裁剪；
2. 再做一次最大压缩（可以 temporarily retain 降到最低）；
3. 只有确认 surface 确实变小才重试主请求；
4. 最多重试有限次数；
5. 仍失败则暂停 `context_limit`，保留现场，不能循环烧钱。

溢出恢复要记录事件，便于区分“估算触发”和“provider 确认触发”。

### 3.8 失败、退避和手动入口

- 摘要失败（模型异常、非法 JSON、范围不连续、摘要没有变小）：保留旧 checkpoint，不覆盖，不累计 usage；已消耗的 model_calls 保留。
- 连续失败 N 次后提示用户；不要每一步都重试。
- 提供手动压缩入口，例如 `--compact TASK_ID`：
  - running 任务由执行者在安全边界处理，或拒绝直接抢执行权；
  - paused/pending 任务可以直接做维护性压缩；
  - 手动压缩同样受取消、预算、lease 和事务约束。
- 自动压缩失败不应改变任务状态，除非明确进入 `paused(context_limit)`。

### 3.9 事件

建议事件（名称可最终再定，但 data 必须可审计）：

- `context_pruned`：裁剪数量、释放 token、原始 event 范围；
- `context_compacted`：原因（pressure/overflow/manual/every_n）、覆盖范围、来源范围、摘要 token、是否缩小；
- `context_limit`：预算/估算/固定开销/触发原因；
- `context_overflow_retry`：provider 错误、重试次数、是否成功。

事件只放元数据和范围，不放摘要正文或原始文件内容；摘要正文进 checkpoint 存储。

## 4. 原始日志平面

### 4.1 唯一真相源

Promise 现有的 SQLite：

- `events`：append-only 事件；
- `task_snapshots.messages_json`：任务消息视图；
- `tool_calls`：工具调用和回执；
- `tasks` / `sessions` / `task_snapshots`：控制状态。

继续以这些为内部真相源。**不要再引入一套 `history.jsonl` 作为内部主存储**；需要跨工具/跨机器导出时，生成 JSONL 包即可，和 PiDeck 的导出思路一致。

### 4.2 检索

- `--recall TASK_ID KEYWORD`：当前任务原文检索；
- 后续提供跨 task/session 的 `search_events` / `session_search`；
- 支持按 task/session/project、时间、角色、step、工具名过滤；
- 返回 `{scope, task_id, step, role, snippet, event_id, timestamp}` 或等价结构；
- 默认只返回 snippet，不自动把全文注入模型；
- 原始日志的搜索索引可重建，日志本身不可被摘要覆盖。

### 4.3 保留与归档

- 原始日志默认长期保留；按项目配置到期归档，但归档不是删除；
- 导出包包含：事件、任务、checkpoint、记忆条目、版本、墓碑；
- 导入前预览；导入不覆盖本地未确认的冲突。

## 5. 长期记忆平面

### 5.1 作用域与种类

作用域：

- `user`：稳定的用户偏好和个人上下文；
- `project`：某个工作区/项目的约定、决策、代码事实；
- `global`：跨项目可复用的通用事实/教训。

种类：

- `preference`：用户明确偏好；
- `fact`：稳定事实；
- `decision`：做过的技术/产品决策及理由；
- `lesson`：失败尝试、踩坑、恢复办法；
- `episode`：一次会话/任务级的经历摘要（自动生成，不等同于长期事实）；
- `procedure`（可选）：可复用步骤/技能说明。

v1 不把 `episode` 自动提升为 `preference` 或 `fact`；需要用户确认或审核。

### 5.2 存储

建议 v1 用 SQLite 做结构化真相源，而不是让模型直接整份改写 Markdown：

- `memory_entries`：当前有效条目、作用域、种类、内容、来源、版本、状态；
- `memory_versions`：每次写入/修改/删除的版本快照；
- `memory_fts`（FTS5）：内容、标签的全文索引；
- `memory_embeddings`（后续）：向量索引，版本与模型绑定。

Markdown（`USER.md` / `MEMORY.md` / 项目记忆）作为**只读导出或人工查看视图**，由系统生成；不要同时让文件和数据库都可写，避免双真相源。若以后确实要人工直接编辑文件，整体切换成 PiDeck 的“Markdown 真值 + SQLite 可重建索引”模式，并统一走原子写、版本和校验；不要双向混用。

### 5.3 写入策略

| 来源 | 是否自动写入 | 规则 |
|---|---|---|
| 用户明确说“记住/以后都…” | 可以 | 记为 `user_explicit`，但 USER 之外的作用域仍要标明来源和范围 |
| 模型从对话中推断 | 不可以直接写 USER/GLOBAL | 只能生成 `pending_proposal`，用户确认或审核后生效 |
| 项目记忆/技术决策 | 项目内显式或审核后写 | 绑定 project scope、git/workspace、来源 session/event |
| 任务完成后的 episode | 自动写 episode | 只保存摘要和来源，不自动把其中内容提升为 fact/preference |
| 导入 | 先预览 | 校验、去重、冲突、墓碑；不直接覆盖本地 |
| 删除 | 写墓碑 | 保留历史版本，可恢复/可解释 |
| 密钥、提示注入、不可信内容 | 拒绝 | 写入闸门统一扫描 |

每条记忆至少带：

```text
entry_id, scope, scope_key, kind, content, tags,
source_kind, source_session_id, source_event_id,
confidence, created_at, updated_at, version,
status, supersedes_entry_id
```

版本化和冲突处理：

- 同一内容规范化后去重；
- 同 key 不同内容不静默覆盖，标记 conflict 或生成新版本；
- 每条修改都有版本、操作者（用户/模型/导入）和来源；
- 定期让“记忆整理员”只提合并/过期/冲突提案，不直接重写 USER 或 GLOBAL；
- 项目 memory 可带 `source_commit` / `state_hash`，代码变了要标记“可能过期”，使用前回查代码。

### 5.4 激活与检索

**每轮常驻核心要小：**

- 用户画像的小摘要（明确偏好，不能超过固定 token 预算）；
- 项目规则和关键约束（优先复用现有 `AGENTS.md` / 项目文档，避免重复）；
- 当前目标不放进长期记忆，它在 L0。

其余内容按需检索：

- `memory_search(keyword, scope, kind, tags, time_range)`；
- `memory_get(entry_id)`；
- 结果带 snippet、来源、时间、作用域、版本；敏感内容只在用户明确查看时返回；
- 模型工具拿到的记忆只作为背景，涉及代码事实必须用文件/命令重新验证；
- 不把“每日全部 episode”“全局全部 MEMORY”每轮注入。

v1 检索先用 SQLite FTS5 + 元数据过滤；向量检索留到条目量和跨项目检索确实需要时再加。向量版必须保留关键词检索和来源引用，不能只返回相似度。

### 5.5 记忆整理与情景记忆

- 每个任务结束或每 N 步，从 checkpoint 生成 session/task episode；按 session/task 存，日期只是元数据/查看维度，不按天作为唯一真相文件；
- episode 自动生成但默认只可检索，不自动影响用户画像或长期事实；
- 可选的“记忆整理员”是独立角色：输入旧记忆 + 新 episode，输出结构化候选（新增/合并/过期/冲突），不直接改 USER/GLOBAL；
- 用户确认后执行精确 add/replace/remove；有版本、有墓碑、可撤销；
- 任务结束不自动改写 MEMORY.md；避免一次模型幻觉污染所有后续会话。

### 5.6 安全与隔离

- 写入扫描：密钥、令牌、私钥、零宽字符、提示注入句式；
- 工具输出和外部文件默认不可信；不能自动从工具输出提炼并写 USER/GLOBAL；
- 项目作用域按 workspace 路径哈希隔离；跨项目检索要显式授权；
- 导入包先预览、校验、去重、墓碑；不覆盖本地未知版本；
- 记忆写入与读取走统一 `MemoryStore`，不能绕过阈值、版本、安全扫描；
- 并发写入使用 SQLite 事务 + 单写者/租约或乐观版本校验；文件导出用临时文件 + 原子替换，失败不留下半截；幂等写入，不丢更新；
- 记忆变更事件记录来源、操作者和版本，便于审计。

## 6. 三者如何协作

### 6.1 一次长任务的闭环

```text
用户输入
  → 固定注入 + 核心记忆 + 当前检查点 + 最近完整 step
  → 模型调用
  → 工具执行 / 工具结果落 L3 日志
  → 工具结果过长 → prune（只改模型可见视图）
  → 达到 trigger → 裁剪 / 摘要 / 写新 checkpoint
  → 压缩失败或溢出 → 重试 / context_limit 暂停
  → 任务结束
       → 保留完整 L3 日志
       → 生成 session episode（可选）
       → 候选长期记忆需要用户确认才写入
```

### 6.2 三个平面不能混

- **不要把长期记忆当成当前上下文**：长期记忆可能过时、冲突、不可信；它是背景，不是事实源。
- **不要把 episode 当成长期事实**：一次会话的摘要可能包含特定任务的临时选择，不能自动变成用户偏好。
- **不要把摘要当证据**：检查点是导航，真正验证代码/行为仍靠工具、文件和原始日志。
- **不要用原始日志填满上下文**：原始日志是可检索的，不应全量注入。

## 7. 数据模型草案

### 7.1 上下文检查点

```text
context_checkpoints(
    checkpoint_id      TEXT PRIMARY KEY,
    task_id            TEXT NOT NULL,
    session_id         TEXT NOT NULL,
    turn_index         INTEGER,
    from_step          INTEGER,
    to_step            INTEGER,
    summary_json       TEXT NOT NULL,
    source_event_start INTEGER,
    source_event_end   INTEGER,
    source_tokens      INTEGER,
    summary_tokens     INTEGER,
    strategy           TEXT,          -- single | map_reduce
    model              TEXT,
    parent_checkpoint  TEXT,
    created_at         TEXT NOT NULL
)
```

迭代 6 可以先把同结构 JSON 存到现有 `task_snapshots.summary_json`；真正跨 Turn 查询/收敛时再迁移到独立表。字段先定好，避免后续反复改形状。

### 7.2 长期记忆条目

```text
memory_entries(
    entry_id           TEXT PRIMARY KEY,
    scope              TEXT NOT NULL,       -- user | project | global
    scope_key          TEXT NOT NULL,       -- user 固定 local；project 用路径哈希
    kind               TEXT NOT NULL,       -- preference/fact/decision/lesson/episode
    content            TEXT NOT NULL,
    tags_json          TEXT,
    normalized_hash    TEXT NOT NULL,
    source_kind        TEXT NOT NULL,       -- user_explicit/agent_proposed/imported/episode
    source_session_id  TEXT,
    source_event_id    TEXT,
    confidence         REAL,
    status             TEXT NOT NULL,       -- active/conflict/archived/deleted
    supersedes_entry_id TEXT,
    version            INTEGER NOT NULL DEFAULT 1,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL
)
```

配合：

- `memory_versions`：每次写入存完整快照；
- `memory_fts`：FTS5 虚表；
- `memory_embeddings`：后续按需启用；
- `memory_events` 或统一 `events`：写入、修改、删除、检索等事件。

索引建议：`(scope, scope_key, kind, status)`、`normalized_hash`、`tags`（可用 JSON 过滤/附加表）、时间字段。

## 8. 接口与 CLI 草案

### 8.1 上下文

- `estimate_text_tokens` / `estimate_messages` / `estimate_tool_tokens`
- `compute_budget(model_window, output_reserve, tool_tokens, fixed_tokens, headroom, safety_ratio)`
- `prune_tool_results(messages, limits) -> messages`（纯函数，不改日志）
- `plan_compaction(...)` / `summarize_checkpoint(...)` / `validate_checkpoint(...)`
- `build_context(snapshot, checkpoints, memory_core, tools) -> (messages, budget, overflow)`
- Engine 在 `await_model` 的安全边界调用这些函数。

### 8.2 长期记忆

```text
memory_add(scope, scope_key, kind, content, tags=None) -> entry
memory_replace(entry_id, content, reason) -> entry
memory_remove(entry_id) -> tombstone
memory_search(keyword, scope=None, scope_key=None, kind=None, limit=20) -> hits
memory_get(entry_id) -> entry + versions
memory_status() -> usage, counts, conflicts, index state
```

### 8.3 CLI

- `--recall TASK_ID KEYWORD`：任务原文回溯；
- `--compact TASK_ID`：手动压缩（按运行状态限制）；
- `--memory-search KEYWORD` / `--memory-get ENTRY_ID` / `--memory-status`：人工查看；
- 后续可加 `--memory-add` / `--memory-remove` 或统一交互入口。

### 8.4 事件

- `context_pruned`
- `context_compacted`
- `context_limit`
- `context_overflow_retry`
- `memory_written` / `memory_updated` / `memory_deleted`
- `memory_recalled`（可选，只记关键词和结果数量，不记正文）

## 9. 实施顺序

| 阶段 | 内容 | 依赖 | 目的 |
|---|---|---|---|
| 阶段 1（迭代 6） | 精确 token 预算；工具结果裁剪；结构化 checkpoint；溢出恢复；摘要校验；手动 compact；原始消息 recall | 迭代 5 | 当前 Turn 长任务不爆、不失忆 |
| 阶段 2（迭代 8 前后） | 跨 Turn checkpoint/episode；Goal 续跑使用检查点 | 迭代 7/8 | 多 Turn 长任务不断档 |
| 阶段 3（新增长期记忆迭代） | `user`/`project`/`global` 记忆条目；版本、墓碑、FTS、记忆工具、写入策略 | 现有日志/任务系统 | 跨会话稳定偏好、项目决策、教训 |
| 阶段 4 | 记忆整理员提案、审核和精确合并；可选自动 episode | 阶段 3 | 提升记忆质量，但不自动污染 |
| 阶段 5 | 向量检索、跨项目检索、导入导出、跨设备同步 | 阶段 3/4 | 规模化后的增强 |

建议把“长期记忆”作为独立迭代，而不是塞进迭代 6；它和上下文压缩的写入代价、生命周期、验收标准都不同。如果继续沿用路线图，可以在迭代 8 完成后插入一个“记忆系统”迭代，再继续 9/10/11。

## 10. 验收与评测

### 10.1 上下文

- 20 轮以上超长工具输出：裁剪/摘要后估算不超过预算；
- 触发、target、retain、headroom 的边界测试；
- 摘要后仍超限会重试/溢出恢复，失败则 `context_limit` 暂停；
- 摘要比原区间小；不破坏工具调用对；不重复原始目标；
- 原始 `messages_json`、事件、工具回执不被改写；
- 手工 `--recall` 能找回摘要前原文；
- 摘要失败/取消/数据库失败时不半写；
- 真实模型 `usage` 能校准估算。

### 10.2 长期记忆

- 用户明确偏好可写入 USER；模型推断不能直接写入 USER/GLOBAL；
- 项目记忆有 project scope 和来源；跨项目不泄漏；
- 同内容去重；冲突有记录；版本可恢复；删除有墓碑；
- FTS 检索有来源、时间、作用域和 snippet；
- 密钥/提示注入/不可信导入被拒绝；
- 记忆整理员只能提案，不能直接覆盖；
- 记忆的 token 成本有上限，核心注入不随记忆条目线性增长。

### 10.3 端到端

- 一个长任务跨多个 step/turn：压缩、恢复、取消、预算、停滞、续跑都正常；
- 任务结束后 episode 可检索，但不会自动变成 USER 偏好；
- 用户确认后写入的项目决策在后续任务中被正确召回；
- 导入导出不破坏版本、墓碑和项目隔离。

## 11. 还需明确的取舍

1. **存储真值源**：本设计选择“SQLite 结构化真相 + Markdown 导出”；若更重视人工直接编辑，需整体切换到 Markdown 真值 + SQLite 索引，不做双写。
2. **核心记忆注入范围**：建议只常驻 USER 小摘要 + 项目规则；GLOBAL 和 episode 默认按需检索。
3. **摘要模型**：是否允许单独配置更便宜的摘要模型；若使用同一模型，摘要调用必须计入模型预算和用量。
4. **自动 episode**：可以先自动生成但只检索；是否允许“记忆整理员”自动提议并等待审核，是后续产品决策。
5. **向量检索**：v1 不做；等 FTS + 作用域 + 版本化稳定后，再评估 SQLite-vec/其他方案。

## 12. 最小可用版本（MVV）

如果要“先能用”，只做这些：

- 上下文：token 预算 + 工具结果裁剪 + 单次/分段摘要 + 溢出恢复 + 原始日志 recall。
- 记忆：`user` / `project` / `global` 条目表 + 版本/墓碑 + FTS + `memory_search`/`memory_get` + USER 小摘要常驻。
- 不做的先明确不做：向量检索、跨设备同步、模型整份重写文件、自动把 episode 变成长久事实。

这个 MVV 能覆盖：

- 长编码任务不爆窗口；
- 用户偏好跨会话保留；
- 项目决策/失败教训可检索；
- 原始记录可回溯、可审计；
- 记忆写入可纠正、可回滚、不会因一次模型幻觉永久污染。

之后再扩展向量检索、自动整理、更多作用域和跨设备能力。
