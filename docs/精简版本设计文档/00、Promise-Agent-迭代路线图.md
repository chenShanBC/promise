# Promise Agent 迭代路线图

> 本文件是**唯一活文档**：只写顺序、每代的验收关卡、跨代必须预留的接口。
> 不写 schema、函数签名、公式、测试清单——这些在每代开工时写进 `docs/iterations/iterNN.md`，用完即归档，不再回头改。
> 素材库：`docs/初次尝试设计文档（冗余版）——已废弃/` 下的 v3 手册（迭代 1–11）与 `docs/精简版本设计文档/参考/` 下的 L2 服务化手册（迭代 12–17）、多会话并发模型与容量规划只作参考，不再同步维护；L2 只取关卡，细节同样留到开工时写进 `iterNN.md`。

## 1. 目标与边界

目标：长任务能稳定执行完——崩了能续、长跑不爆窗口、不跑偏不假完成、恢复不重复写入、不失控、跨 Turn 持续推进、出问题能排查。

不做：分布式调度、多 Agent 协作、Temporal、容器编排、真正的安全隔离（Level 2，仅作为演进方向）。

## 2. 八条底线（每代都不能破）

1. **双维度状态 + 三层结构**：执行状态与执行阶段分开建模；层级 `Session（必选）→ Turn（tasks 一行）→ step`；Goal 可选挂在 Session 上。
2. **事务一致性**：一次状态提交的状态、事件、快照、回执在同一 SQLite 事务提交，失败全回滚；模型调用与工具执行不持有数据库事务。
3. **副作用安全优先**：写入类结果未知直接 `paused(unknown_effect)`，绝不盲目重试；只读才自动重试；无法确认旧执行器已停止时保持 unknown。
4. **默认开放、限制可选**：默认不设模型调用硬上限；所有上限按配置开启，触界在安全边界暂停并说明原因；另配停滞检测兜底。
5. **Token 驱动上下文**：预算从模型窗口逐项扣除固定开销；固定注入目标与约束；历史摘要记录覆盖范围；不用固定轮数硬规则。
6. **基于证据验收**：完成任务 = 验收条件 + 足够有效证据；verify 只是证据之一；证据绑定代码状态，改码后旧证据失效。
7. **隔离不静默降级**：required 不可用即暂停；preferred 只在工具未执行时降级；执行中途失联一律按 unknown 暂停。
8. **恢复能接管遗留 running 且不双执行**：独立心跳续租 + 执行权栅栏；单机任务文件锁互斥；unknown 必须有人工核对与解除入口。

## 3. 状态与层级模型（跨代契约，定下不改）

- 层级：Session（持久会话，必选）→ Turn（= tasks 一行）→ step（Turn 内一次模型-工具循环）；Goal 是挂在 Session 上的可选持续目标，一个 Session 至多一个 Goal。
- 任务状态：`pending / running / paused / completed / failed / cancelled`；阶段：`await_model / await_tools / await_verify`。
- 暂停原因：`budget / interrupted / unknown_effect / approval_required / context_limit / stagnation / sandbox_unavailable / lease_lost`。
- Goal 状态：`active / paused / achieved / blocked / abandoned`（paused 为用户主动暂停，blocked 为系统遇阻等人工）。
- 任务迁移：`pending→running`；`running→paused/completed/failed/cancelled`；`paused→running/cancelled`；终态不可迁移。
- Goal 迁移：`active→paused/achieved/blocked/abandoned`；`paused→active/abandoned`；`blocked→active/abandoned`；`achieved/abandoned` 终态。
- 自动恢复判定：`unknown_effect / approval_required / sandbox_unavailable` 不允许自动续跑，其余允许。

## 4. 迭代总览

状态列随进度更新；其余列只在关卡或顺序变化时改。

| 迭代 | 目标（一句话） | 验收关卡（满足即过） | 开工前才定 | 状态 |
|---|---|---|---|---|
| 1 | 回归基线：锁定现有 Agent Loop 与工具行为 | `pytest -q` 全绿（含 smoke）；`run_task` 签名与返回语义写入 iterlog | 无 | 完成 |
| 2 | 状态与事件语义：枚举、迁移表、事件类型 | 非法/终态迁移抛错；Goal 生命周期迁移；事件构造字段完整；不改持久化与主循环 | 无（严格只加枚举与纯函数） | 完成 |
| 3 | SQLite 持久化与执行权基础 | 五类数据落盘；单 Tick 事务；旧执行权写入被拒；租约接管测试通过 | 表字段、租约接口、`resolve_unknown` 语义 | 完成 |
| 4 | Tick 状态机、接管、断点续跑 | 进程被杀后新进程能接管且不双写；旧工具进程存活时停 `unknown_effect`；人工解除后可续跑 | 锁实现、心跳默认值、恢复分支、CLI 参数 | 完成 |
| 5 | 预算默认开放、取消、用户干预、最小停滞 | 不设限能跑完；触界暂停保留游标；重复错误/同参调用可被拦 | 配置项清单、事件 data 字段 | 完成 |
| 6 | 上下文预算与历史摘要 | 预算为窗口逐项扣减；摘要可追溯覆盖范围；原始消息仍可检索 | tokenizer、摘要 JSON 结构、触发阈值 | 待开工 |
| 7 | 基于证据的验收 | 无有效证据不完成；改码后旧证据失效；verify 由 Runtime 执行且模型不可改 | 证据类型与策略表、state_hash 范围 | 待开工 |
| 8 | Goal 持久化与自动续跑 | 同会话至多一个未完成 Turn；空闲且未达成自动开下一 Turn；连续无进展转 blocked | Goal 表、Turn 唯一索引、阻塞判定 | 待开工 |
| 9 | 按需规划与增强停滞/恢复 | 只读排查不误判；停滞先重规划再暂停；写入已生效可自动续跑 | 进展信号清单、文件指纹口径 | 待开工 |
| 10 | 工具执行隔离（执行控制级） | required 失败不降级；preferred 仅未执行时降级；超时/取消/退出能回收进程树；高输出命令的采集缓冲有上限 | 协议、三模式、安全边界说明 | 待开工 |
| 11 | 自动化评测与可观测性 | 15 条用例可一键跑；指标与造数一致 | 用例集、指标口径 | 待开工 |

### 4.1 阶段二：L2 服务化（迭代 12–17）

前置：1–8 必做；9–11 建议完成（10 沙箱、11 指标对服务化最有意义）。只在 L1 上增量封装，不重写内核。L3（分布式调度、容器/MicroVM 隔离、多租户、配额计费）明确不做。

| 迭代 | 目标（一句话） | 验收关卡（满足即过） | 开工前才定 | 状态 |
|---|---|---|---|---|
| 12 | 服务骨架：配置、鉴权、统一错误、`/health`、`/metrics`、独立启动入口 | 服务能起；密钥生效；对外监听无密钥拒绝启动；错误体统一 | 依赖与框架版本、配置项、错误码表 | 待开工 |
| 13 | 任务 API + 单 Worker 执行闭环 | HTTP 提交后后台跑完，可查状态/结果/列表，可取消与恢复；越界 workspace 被拒 | 请求/响应模型、路由、workspace 校验 | 待开工 |
| 14 | N Worker 池、排队、幂等、启动接管、优雅停机 | 并发 ≤ N；同任务不双跑；kill -9 后重启能接管；SIGTERM 安全停 | 队列实现、worker_id 规则、停机语义 | 待开工 |
| 15 | SSE 事件流与断点续传 | 实时推送；`Last-Event-ID` 重连不丢不重；终态正常结束 | 推送方式、事件序列化、轮询间隔 | 待开工 |
| 16 | Goal API 与生命周期 | 创建后自动跨 Turn，查询到 `turns_used` 递增至达成；暂停/恢复/取消生效 | Goal 路由、提交语义、与内核接口对齐 | 待开工 |
| 17 | 安全加固、端到端验收、接口文档与限流 | e2e 全绿；请求体上限 413；日志不泄密钥；接口文档覆盖全部端点 | 限流策略、文档范围、冒烟脚本 | 待开工 |

### 4.2 L2 并发契约（不变量，来自《多会话并发模型与容量规划》）

- 并行粒度是 Turn：不同 Session 可并行；同 Session 的 Turn 串行（`uq_one_open_turn`）；同一 task 只允许一个执行者（`TaskLock` + `lease_epoch`）。
- 服务层是薄壳：只调用现有 repo / engine / goal_runner，不复制逻辑、不新造锁；状态事实源是 DB，重启不丢，CLI 与服务共用 `PROMISE_HOME`。
- 单进程多线程：SQLite WAL + `busy_timeout`；每个 Worker 线程独立连接，禁止跨线程复用；事务保持短小。
- 并发上限：`PROMISE_WORKER_COUNT` 默认 2，实际取「worker 数、模型配额、CPU、内存」四者最小；L2 建议 ≤8；有界队列 `PROMISE_QUEUE_MAX` 满则 429。
- 隔离边界：任务级锁/租约/连接独立；workspace 由调用方隔离（同目录并发写是业务冲突，内核不协调）；模型配额与 CPU/内存共享。
- Goal 占一个 Worker 槽，长 Goal 可能饿死普通任务：先用运维约定或应用层排队，可选按 kind 拆队列，改造成本约 30 行、接口不变。
- 明确不做：同 Session 多 Turn 并行、单任务分片并行、跨进程中断（跨进程只能改 DB 状态）。

## 5. 跨代接口预留清单

只预留「后代会用、现在建几乎零成本」的字段；只保证可空或默认值，**不在本代使用**。目的是避免写库后改表。

- 迭代 2：`state.py` / `events.py` **一次定义全量枚举与事件名**（含后续代才用的 goal_*、verify_*、context_*、plan_updated、stagnation_detected、lease_taken_over、worker_heartbeat、budget_exceeded）。后续只允许新增，不得改名或删除。
- 迭代 3：
  - `sessions` 预留 `goal_id`、`pending_user_input`、`no_progress_turns`；
  - `tasks` 预留 `session_id`、`goal_id`、`turn_index`、`verify_command`、`task_type`、`worker_id`、`lease_epoch`、`heartbeat_at`、`lease_expires_at`；
  - `tool_calls` 预留 `pre_state`、`exec_pid`；
  - `task_snapshots` 预留 `summary_json`、`candidate_answer`。
- 新增表（`task_evidence`、`goals`、`task_subtasks`）和新增索引（如 Turn 部分唯一索引）后建即可，不预留。
- 允许的后续变化：新增表、新增列（需迁移）、新增索引、新增 CLI 参数、新增事件名；**不允许**改已有列含义、改枚举成员、改已公开函数签名。

## 6. 每代工作流

**开工前**：

1. 读本文件对应行 + 上代 `docs/精简版本设计文档/iterlog.md` 冻结的接口 + 当前代码；
2. 生成 `docs/精简版本设计文档/iterations/iterNN.md`：前置约束块 + 本代目标 + 改动文件 + 本代契约 + 验收断言 + 收尾清单；
3. 涉及主循环/进程/恢复/并发的迭代（4、8、10、14），先出方案确认，再发实现提示词。

**收尾时**：

1. 每代用一个实现提示词，依次完成 `pytest -q`、手动验证关卡和 `git commit`；
2. 在 `docs/精简版本设计文档/iterlog.md` 记：迭代号 / 日期 / 改动摘要 / **冻结接口（新增表与字段、公开函数签名、事件名、环境变量）** / 遗留问题；
3. 更新本文件「状态」列。下一代的输入只依赖 iterlog 冻结接口与本文件，不再翻老手册。

**维护规则**：本文件只在迭代顺序、验收关卡、预留清单变化时修改；其余一切实现细节只进当次迭代稿。改本文件时不改历史，只在 iterlog 记一行变更原因。

## 7. 文档地图

| 文件 | 作用 | 是否维护 |
|---|---|---|
| `docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` | 唯一活文档：顺序、关卡、预留 | 是 |
| `docs/精简版本设计文档/03、Promise-Agent-上下文记忆系统设计.md` | 跨迭代总体设计：上下文压缩、原始日志、长期记忆、检索与写入策略 | 是 |
| `docs/精简版本设计文档/iterations/iterNN.md` | 当代迭代稿，开工时生成、收尾后归档 | 只在当代有效 |
| `docs/精简版本设计文档/iterlog.md` | 每代结果与冻结接口 | 每代追加 |
| `docs/初次尝试设计文档（冗余版）——已废弃/` 下 v3 手册（含 `.full.md`、`changelog-v3.md`） | 迭代 1–11 细节素材库 | 否 |
| `docs/精简版本设计文档/参考/02、Promise-Agent-完整L2服务化扩展手册-迭代12-17.md` | 迭代 12–17 细节素材库 | 否 |
| `docs/精简版本设计文档/参考/02、Promise-Agent-多会话并发模型与容量规划.md` | L2 并发模型、隔离边界、容量与面试速记参考；其不变量已抽到本文件 4.2 | 否 |
