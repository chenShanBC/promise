# Promise Agent 多会话并发模型与容量规划

> 配套文档：《Promise Agent 长任务工程化落地手册（可执行版 · v3）》与《Promise Agent 完整 L2 服务化扩展手册（迭代 12–17）》。本文讲清楚一件事：服务化之后，**多会话能并行到什么程度、哪些东西必须串行、并发开多大合适、要额外补哪些测试和配置**。

---

## 1. 先给结论

| 问题 | 答案 | 原因 |
|---|---|---|
| 不同 Session 能否同时跑？ | **能**，默认能力 | 每个任务（Turn）自带 `session_id`，Worker 池里不同线程各跑各的 |
| 同一 Session 能否同时跑两个 Turn？ | **不能，也不应该** | 部分唯一索引 `uq_one_open_turn` 只允许一个未完成 Turn；同一会话的消息、快照、摘要连续，并行会互相覆盖 |
| 同一个任务能否被两个 Worker 同时跑？ | **不能** | 内核 `TaskLock` 文件锁 + `lease_epoch` 执行权栅栏，第二个 Worker 拿不到锁直接跳过 |
| 多个 Goal 能否并行？ | **能**，但每个 Goal 占一个 Worker 槽 | `run_goal` 在 Worker 里阻塞跨 Turn 推进，直到达成 / blocked / 返回 |
| 并发上限由什么决定？ | `PROMISE_WORKER_COUNT`（默认 2） | 不是会话数；超出进入有界队列（`PROMISE_QUEUE_MAX`，默认 100），再满返回 429 |
| 会话之间隔离什么？ | `task_id`、租约、文件锁、SQLite 连接、workspace（只要传不同目录） | 见第 3 节 |

一句话：**多会话并行 = 多 Worker 并发，已经覆盖；会话内串行、任务级互斥是刻意设计。**

---

## 2. 并发模型：三层结构

### 2.1 层级

```
Session（会话，上下文与摘要的归属）
  └── Goal（可选，持续目标，跨 Turn 推进）
        └── Turn = tasks 行（task_id，一次 run_to_completion 执行单元）
              └── step / tick（模型调用 + 工具批，单个事务）
```

- **并行发生在 Turn 这一层**：Worker 池按 task_id 领取，不同 task 属于不同 session 就并行。
- **Session 层是串行点**：同一 session 的 Turn 必须前一个结束后一个（`next_turn` 幂等 + 唯一索引）。
- **单个任务在 tick 内串行**：一步模型调用、一批工具、一次提交，事务粒度不变。

### 2.2 一次「多会话并行」的真实路径

```
POST /api/v1/tasks (会话 A) ─┐
POST /api/v1/tasks (会话 B) ─┼─→ 有界队列 [A, B, C, D, E]
POST /api/v1/tasks (会话 C) ─┘        │
POST /api/v1/tasks (会话 D)          │  WORKER_COUNT=2
POST /api/v1/tasks (会话 E)          ▼
                              Worker-0 拿 A：TaskLock(A) → claim_task(A) → run_to_completion(A, "server-pid-0")
                              Worker-1 拿 B：TaskLock(B) → claim_task(B) → run_to_completion(B, "server-pid-1")
                              C/D/E 排队；A 完成后 Worker-0 取 C
```

- `GET /api/v1/queue` 返回 `{"workers": N, "running": [task_id...], "queued": q, "queue_max": m}`，这是观察并发的唯一入口；
- `/metrics` 的 `queue_depth`、`workers`、`tasks_submitted_total`、`tasks_completed_total` 用于容量判断。

### 2.3 同一会话内再提交一个任务会怎样

- 如果会话 A 当前 Turn 还在运行（`pending / running / paused`），`next_turn` 不会新建，而是**返回已有的未完成 Turn**；API 层应明确返回 409 `conflict`（「会话已有未完成 Turn，请等待或对该 Turn 操作」）而不是假装新建了一个。
- 会话 A 的 Turn 到达终态（completed / failed / cancelled）后，才能对会话 A 再发起新 Turn；`paused`（budget / interrupted）需要先 `resume`。
- 同一个 Session 挂的 Goal 也是同样语义：`run_goal` 循环内部逐 Turn 推进，外部不要并发调两次 `run_goal`。

---

## 3. 隔离边界：什么共享、什么独立

| 资源 | 是否共享 | 说明与注意点 |
|---|---|---|
| `tasks / task_events / goals / messages`（SQLite） | 共享 | 必须 WAL 模式 + `busy_timeout=5000`；**每个 Worker 线程独立连接**，禁止跨线程复用 connection；SQLite 同一时刻只允许一个写者，事务要短（现有单 Tick 事务已满足） |
| `PROMISE_HOME`（DB、锁目录） | 共享 | 锁目录 `{PROMISE_HOME}/locks/{task_id}.lock`，按任务分文件，不同任务互不干扰 |
| `TaskLock` | 按任务独立 | 只有持有对应 task 锁的 Worker 才能执行该任务；进程崩溃时 OS 自动释放 |
| 租约 / `lease_epoch` / `worker_id` | 按任务独立 | 每个 Worker 有自己的 `worker_id`（`server-{pid}-{i}`），每次认领 epoch 递增，旧 Worker 迟到写入抛 `LeaseLost` |
| workspace 目录 | **看调用方** | API 支持按请求传 `workspace`，不同会话传不同目录即完全隔离；多个会话写同一目录属于业务冲突，内核不协调（见 4.4） |
| 模型客户端 / API 限流 | 共享 | 所有 Worker 共用同一份模型配置和供应商配额，并发调大要先确认配额 |
| CPU / 内存 / 子进程 | 共享 | 每个任务执行 shell 会起子进程；`PROMISE_SANDBOX=required` 时每个任务有独立沙箱 worker 进程，内存 ≈ 常驻 + N × 单 worker 峰值 |
| 进程内中断标志 `_interrupt_events` | 进程内共享 | 只对**本进程内**的 Worker 有效；跨进程（CLI 与服务同时）无法中断，只能改 DB 状态 |
| `_inflight` 入队去重集合 | 进程内共享 | 防止同进程重复入队；跨进程的互斥仍靠 `TaskLock` + DB 状态 |

---

## 4. 容量规划

### 4.1 并发数不是拍脑袋，取四个上限的最小值

```
有效并发 = min( PROMISE_WORKER_COUNT ,
               模型 API 并发配额（RPM/TPM/账号并发）,
               CPU 核数 × 每核可承载的任务数,
               内存预算 ÷ 单任务峰值内存 )
```

经验值（单机、单进程、单 SQLite）：

| 场景 | `PROMISE_WORKER_COUNT` | 说明 |
|---|---|---|
| 本机演示 / 个人使用 | 2–4 | 默认 2 足够展示「2 running + 若干 queued」 |
| 小团队内部服务（单机） | 4–8 | 瓶颈通常在模型 API 配额；再往上 SQLite 单写者与 GIL 下 Python 线程调度边际收益下降 |
| 更大吞吐 | 不靠加 Worker | 需要多进程 / 多机 / 分布式队列，属于 L3，不在 L2 范围 |

进程结构参考：SQLite 单库能稳撑「十几个并发只读 + 单个写事务排队」，但每个 tick 都要写事件和状态，并发到 10 以上时 `busy_timeout` 会开始等锁，所以 **L2 建议不超过 8**，并把 `PROMISE_QUEUE_MAX` 设成 `WORKER_COUNT × 10` 左右，让突发请求排队而不是直接 429。

### 4.2 单任务资源估算（规划内存/进程数用）

- 主进程：Python + FastAPI + 假模型之外无额外重依赖，约 80–150 MB。
- 每个 Worker 线程：不额外起进程，只多一份线程栈与模型客户端，几 MB 级。
- 每个正在执行 shell 的任务：起 1 个（`off/preferred` 直接子进程）或 1 个沙箱 worker 进程（`required`）；按「同时执行 shell 的任务数 ≈ Worker 数」估算峰值内存 ≈ 子进程峰值 × Worker 数。
- Goal 任务：一个 Goal 可能连续跑多个 Turn、每个 Turn 多次模型调用，**耗时远大于普通任务，但占的槽位始终只有 1 个**。

### 4.3 队列与背压

- `PROMISE_QUEUE_MAX`：队列上限。满时 `POST /tasks`、`POST /goals`、可恢复的 `POST /resume` 返回 **429 `too_many_requests`**；调用方应退避重试。
- 不要设置无限队列：长 Goal 会把 Worker 长期占住，队列只会越积越长，客户端超时比 429 更难处理。
- 限流（迭代 17 可选）：`PROMISE_RATE_LIMIT_PER_MIN`（默认 120），在入口先挡一层，保护队列。

### 4.4 一个容易踩的坑：Goal 饥饿

`run_goal` 在 Worker 里会一直跑，直到 Goal 达成 / blocked / 返回。如果 `WORKER_COUNT=2` 且同时来了 2 个长 Goal，普通任务会全部排队饿死。

处理建议（按性价比排序）：

1. **运维约定**：演示 / 小团队场景限制同时活跃的 Goal 数 ≤ `WORKER_COUNT - 1`，至少留 1 个槽给普通任务；在 `docs/api.md` 写明。
2. **应用层排队**：提交 Goal 前先查 `GET /api/v1/queue`，`queued` 或 `running` 达到阈值时调用方稍后再提。
3. **增强（可选项，不属 L2 必做）**：队列按 `kind` 拆成 `task` 与 `goal` 两个，给 Goal 单独设 `PROMISE_GOAL_WORKER_COUNT`（默认 1），TaskPool 里 Goal Worker 只消费 goal 队列——改动约 30 行，接口不变。

### 4.5 workspace 冲突

- 同一 workspace 被两个并行任务同时写：`write` 用 `xb` 独占创建、`edit` 原子替换不会写坏文件，但**语义上后写的覆盖先写的**，内核不会跨任务协调。这是业务问题不是并发 bug。
- 约定：**一个 Session 一个 workspace，或至少一个并行任务一个独立子目录**；API 的 `workspace` 白名单（`PROMISE_WORKSPACE_ROOT`）保证只能落在允许根下。
- 如果确实要让多个任务改同一仓库，串行提交或者拆成不同分支 / 目录。

---

## 5. 哪些能力目前没有（别在面试里说错）

| 能力 | 现状 | 说明 |
|---|---|---|
| 同一 Session 内多 Turn 并行 | ❌ 刻意禁止 | 上下文连续性与单 Turn 唯一索引约束 |
| 同一任务分片并行（多 Worker 协作一个任务） | ❌ 不做 | 单任务单执行者是恢复语义的前提 |
| 队列优先级 / 抢占 | ❌ 未做 | 目前 FIFO；Goal 占槽问题见 4.4 |
| 跨进程取消 / 中断 | ⚠️ 只改 DB 状态 | `request_interrupt` 是本进程内标志；CLI 和服务不要同时操作同一任务 |
| 分布式多实例 | ❌ L3 | 内存队列 + 单机 SQLite 锁；多实例需换队列与分布式锁 |
| 多租户配额 / 按会话限流 | ❌ L3 | 现有限流是进程级全局 |

---

## 6. 落地时在服务化手册里要补的测试

在迭代 14（并发 Worker 池）与迭代 16（Goal API）的测试里各加下面几条，其余不变：

1. **跨会话并行**：`WORKER_COUNT=2`，提交会话 A、B 两个任务（假执行器 `sleep 0.3s`），断言 A、B 在执行时间上有重叠（记录各自开始/结束时间戳，`max(start) < min(end)`），且都 completed。
2. **同会话串行**：对同一 `session_id` 在 Turn 运行期间再 `POST /tasks`（带同一 session_id），断言返回 409 或复用同一未完成 Turn，**不会**出现两个 running 的 Turn；`SELECT COUNT(*) FROM tasks WHERE session_id=? AND status IN ('pending','running','paused')` 始终 ≤ 1。
3. **Goal 占槽不越界**：`WORKER_COUNT=2` 同时提交 3 个 Goal，任一时刻 running 的 Turn 数 ≤ 2，第 3 个 Goal 在排队，最终全部 achieved。
4. **Goal 不双跑**：同一 `goal_id` 连续两次 `POST /goals/{id}/resume` 或重复 `run_goal` 调用，断言每个 Turn 只被执行一次（事件/计数检查）。
5. **workspace 隔离**：两个并行任务分别写各自 workspace 的 `a.txt`，互不覆盖。
6. **队列背压**：`QUEUE_MAX=1` + `WORKER_COUNT=1`，在跑 1 个、排满 1 个后第 3 个提交返回 429，且已入队的任务完成后能正常出队。
7. **跨会话 SSE 互不干扰**：同时订阅两个会话的 `/events`，各自只收到自己 task 的事件。

---

## 7. 面试问答速记

- **问：多会话并行怎么做的？** 答：服务层是 `N = PROMISE_WORKER_COUNT` 个 Worker 线程 + 有界队列，按 task_id 领取；任务与 Session 是 N:1，不同 Session 的 Turn 天然落到不同 Worker。互斥靠内核对每个任务的 `TaskLock` 文件锁 + `lease_epoch` 执行权栅栏，不另写第二套锁；SQLite WAL + 每线程独立连接保证并发读不互相阻塞。
- **问：同一个会话为什么不能并行？** 答：会话的消息历史、快照、摘要和「当前 Turn」是一份连续状态，并行会覆盖上下文；所以用部分唯一索引 `WHERE status IN ('pending','running','paused')` 在库层保证同一会话同时只有一个未完成 Turn，`next_turn` 幂等。
- **问：并发开 8 个，SQLite 扛得住吗？** 答：单库 WAL 读写并发够用，每个 tick 的事务很短；写事务仍是单写者，8 个并发时 `busy_timeout=5000` 下会有短暂等锁但不失败。实测瓶颈通常先出现在模型 API 配额而不是 SQLite；再往上要到多进程/多机，那是 L3。
- **问：长 Goal 会不会把 Worker 占满？** 答：会。一个 Goal 在 Worker 里阻塞跨 Turn 推进，占 1 个槽。我们把这点写进了文档：并发 Goal 数 ≤ Worker 数，小团队场景给普通任务留 1 个槽；代码上可把队列按 task / goal 拆开给 Goal 单独配额，这是后续增强。
- **问：两个任务改同一个仓库怎么办？** 答：文件工具本身不会写坏（`write` 用 `xb` 独占、`edit` 原子替换），但语义冲突内核不协调，属于业务约定：一个 Session 一个 workspace，或串行提交。
> （注：部分内容由豆包 AI 生成）