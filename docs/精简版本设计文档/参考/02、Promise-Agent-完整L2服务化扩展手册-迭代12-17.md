# Promise Agent 完整 L2 服务化扩展手册（迭代 12–17 · 可执行版）

> 这份是主手册《Promise Agent 长任务工程化落地手册（可执行版 · v3）》的**续篇**。主手册的迭代 1–11 把 Agent 内核做成了「可持久、可恢复、可自主、可验收、可隔离、可评测」的 CLI 工具；本手册在其上加一层 HTTP 服务与并发调度，把项目从「本地工具」推进到「单机可用、可被外部系统调用的完整 L2 服务」。
>
> 原则同主手册：**只增量封装，不重写内核**；每一步给出目标、改动文件、设计要点、可直接复制给 AI 的提示词、验收标准。共 6 步（迭代 12–17），每步 0.5–1.5 天，可独立验收、可回滚。

---

## 0. 定位、前置条件与边界

### 0.1 前置条件

- 必做：主手册迭代 1–8 已完成（Durable Runtime、事务、租约、文件锁、验收、Goal 自动续跑）。
- 建议：迭代 9–11 已完成或至少迭代 10（子进程沙箱，服务化时 `PROMISE_SANDBOX=required` 才有意义）、迭代 11（`snapshot_metrics()` 给 `/metrics` 用）。
- 若迭代 11 未做：迭代 12 的 `/metrics` 先返回服务层指标即可，等内核指标补齐再合并。

### 0.2 做完了是什么样（完整 L2 标准）

| 能力维度 | 完整 L2 要求 | 落在哪 |
|---|---|---|
| 执行内核 | Tick 状态机、事务一致、崩溃可恢复 | 主手册迭代 3–4 |
| 长任务上下文 | 精确预算、结构化摘要、原文可检索 | 主手册迭代 6 |
| 自主执行 | Goal 跨 Turn 续跑、同会话单未完成 Turn | 主手册迭代 8 |
| 停滞防护 | 单 Turn 最小检测 + 跨 Turn 检测 | 主手册迭代 5、8、9 |
| 验收闭环 | 基线/当前证据分离、Runtime 执行 `--verify` | 主手册迭代 7 |
| 执行隔离 | 子进程沙箱三模式 | 主手册迭代 10 |
| **服务化** | HTTP API、并发 Worker 池、排队、SSE、鉴权 | **本手册迭代 12–17** |
| 可观测 | 全链路事件、指标、评测 | 主手册迭代 11 + 迭代 17 |

### 0.3 明确不做（属于 L3，只在面试/README 里讲演进）

- 多实例分布式调度、跨机队列（Redis / RabbitMQ / Temporal）
- 容器 / MicroVM 级强安全隔离、多租户、配额计费、审计合规
- 模型灰度、AB 测试、弹性伸缩、K8s 部署

---

## 1. 总体架构

```
客户端 / 前端 / 调用方
        │  HTTP (X-API-Key)
        ▼
┌─────────────────────────────────────────┐
│  promise_pi/server  (FastAPI + uvicorn) │
│  auth ─ schemas ─ routes ─ SSE          │
│  TaskPool：内存队列 + N 个 Worker 线程    │
└───────────────┬─────────────────────────┘
                │ 直接调用（不复制逻辑）
                ▼
┌─────────────────────────────────────────┐
│  现有内核：engine.run_to_completion      │
│  goal_runner.run_goal / recover_on_startup│
│  repo（SQLite WAL）/ TaskLock / sandbox  │
└─────────────────────────────────────────┘
```

- **单进程多线程**：SQLite 用 WAL + `busy_timeout`，每个 Worker 线程用自己的连接；同一任务互斥仍由内核的 `TaskLock` + `lease_epoch` 保证，服务层不做第二套锁。
- **事实源是数据库**：API 返回的状态、SSE 推送的事件都直接读 `tasks / task_events / goals`，服务重启不丢，CLI 与服务共用同一份 `PROMISE_HOME`。
- **不引入新依赖存储**：不装 Redis，不做消息中间件。

### 1.1 接口一览（14 个）

| 方法 | 路径 | 说明 | 鉴权 | 哪一步 |
|---|---|---|---|---|
| GET | `/health` | 存活 + DB 可读 | 免 | 12 |
| GET | `/metrics` | `snapshot_metrics()` + 服务层指标 | 要 | 12（17 完善） |
| POST | `/api/v1/tasks` | 提交任务，立即返回 `task_id` | 要 | 13 |
| GET | `/api/v1/tasks/{task_id}` | 任务详情 | 要 | 13 |
| GET | `/api/v1/tasks` | 分页列表，可按 status 筛选 | 要 | 13 |
| POST | `/api/v1/tasks/{task_id}/cancel` | 请求取消 | 要 | 13 |
| POST | `/api/v1/tasks/{task_id}/resume` | 恢复 paused / 重新入队 | 要 | 13（14 完善） |
| GET | `/api/v1/tasks/{task_id}/events` | SSE 事件流，支持续传 | 要 | 15 |
| POST | `/api/v1/goals` | 创建 Goal 并在后台推进 | 要 | 16 |
| GET | `/api/v1/goals/{goal_id}` | Goal 详情 + Turn 列表 | 要 | 16 |
| POST | `/api/v1/goals/{goal_id}/pause` | 暂停 Goal | 要 | 16 |
| POST | `/api/v1/goals/{goal_id}/resume` | 恢复 Goal | 要 | 16 |
| POST | `/api/v1/goals/{goal_id}/cancel` | 取消 Goal | 要 | 16 |
| GET | `/api/v1/queue` | 队列深度、运行中任务、worker 数（运维用） | 要 | 14 |

### 1.2 配置项（环境变量）

| 变量 | 默认 | 说明 |
|---|---|---|
| `PROMISE_SERVER_HOST` | `127.0.0.1` | 监听地址；`0.0.0.0` 且未设 API Key 时拒绝启动 |
| `PROMISE_SERVER_PORT` | `8000` | 端口 |
| `PROMISE_API_KEY` | 空 | 设置后所有接口（除 `/health`）要求 `X-API-Key` |
| `PROMISE_WORKSPACE_ROOT` | 当前工作目录 | 允许的 workspace 根，逗号分隔多个；API 传入的 workspace 必须在其下 |
| `PROMISE_WORKER_COUNT` | `2` | Worker 线程数 = 最大并发任务数 |
| `PROMISE_QUEUE_MAX` | `100` | 队列上限，满了返回 429 |
| `PROMISE_SHUTDOWN_TIMEOUT` | `20` | 优雅停机等待秒数 |
| `PROMISE_SERVER_AUTO_RESUME` | `true` | 服务重启时是否把 `paused(interrupted)` 的任务重新入队 |
| `PROMISE_SSE_POLL_INTERVAL` | `0.3` | SSE 轮询事件表的间隔（秒） |
| `PROMISE_MAX_BODY_BYTES` | `1048576` | 请求体上限 |
| 其余 | — | 复用内核：`PROMISE_HOME`、`PROMISE_SANDBOX`、`PROMISE_MAX_MODEL_CALLS`、`PROMISE_STAGNATION_*` 等 |

### 1.3 入口方式

- 新增独立入口 `python -m promise_pi.server`（可选参数 `--host` `--port`）。
- **不改**现有 `promise` 的位置参数 CLI 用法（`promise "<task>"` 仍照旧）。

---

## 2. 迭代总览（6 步）

| 迭代 | 构建内容 | 核心验收目标 | 优先级 |
|---|---|---|---|
| 12 | 服务骨架：配置、鉴权、统一错误、`/health`、`/metrics` | 服务能起、密钥生效、错误格式统一 | 必做 |
| 13 | 任务 API（提交/查询/列表/取消/恢复）+ 单 Worker 执行闭环 | 提交任务后台跑完并能查到状态与结果 | 必做 |
| 14 | 并发 Worker 池、排队、幂等、启动接管、优雅停机 | 并发 ≤ N、不重复跑、kill -9 后可接管 | 必做 |
| 15 | SSE 事件流与断点续传 | 实时收到事件，断线重连不丢不重 | 必做 |
| 16 | Goal API 与生命周期 | 创建 Goal 自动跨 Turn，暂停/恢复/取消生效 | 必做 |
| 17 | 安全加固、端到端验收、接口文档与限流 | e2e 全绿、路径越界被拒、docs/api.md 完整 | 必做 |

---

## 3. 逐步实施

---

### 迭代 12：服务骨架与运行底座

**目标**：把服务「立起来」——配置读取、API Key 鉴权、统一错误响应、`/health`、`/metrics`、`python -m promise_pi.server` 入口。这一步**不碰任务执行**。

**改动文件**：新增 `promise_pi/server/__init__.py`、`promise_pi/server/config.py`、`promise_pi/server/auth.py`、`promise_pi/server/errors.py`、`promise_pi/server/app.py`、`promise_pi/server/__main__.py`、`tests/test_server_skeleton.py`；新增 `docs/api.md`（先写总览 + 错误码）。

**设计要点**：
- FastAPI + uvicorn；`promise_pi/server/__main__.py` 作为 `python -m promise_pi.server` 入口，读 config 后 `uvicorn.run(app, host, port)`。
- 配置集中放 `config.py`：`@dataclass Settings` 从环境变量读（见 1.2），启动时校验：`host == 0.0.0.0` 且 `api_key` 为空 → 直接退出并报错「对外监听必须设置 PROMISE_API_KEY」。
- 鉴权依赖 `require_api_key`：从 `X-API-Key` 读，与 `PROMISE_API_KEY` 用 `hmac.compare_digest` 比较；不匹配 401；未配置 key 时只允许本机监听，所有请求放行。
- 统一错误体：`{"error": {"code": "invalid_request | unauthorized | not_found | conflict | too_many_requests | internal", "message": "...", "detail": ...}}`；用异常处理器把 `RequestValidationError`(422)、`HTTPException`、未捕获异常(500) 都转成此格式；500 不泄露堆栈。
- `/health`：免鉴权，返回 `{"status": "ok", "version": "...", "db": "ok"}`（执行一次 `SELECT 1`）。
- `/metrics`：需鉴权；调用 `promise_pi.observability.metrics.snapshot_metrics()`（如未实现先返回 `{}`），外加服务层 `{"requests_total": N}`。
- 不打印 prompt、密钥、请求头原文到日志；只打印 method / path / status / 耗时 / request_id。

**给 AI 的提示词**

```
【项目约束（每次迭代都带上）】
1. 只在现有代码上做增量修改，不重写 agent.py / tools.py / engine.py / goal_runner.py 的核心实现，原有函数签名与 CLI 用法保持兼容。
2. 新增能力放独立文件/目录（promise_pi/server/），尽量不改原有核心文件；旧用法和全部已有测试必须继续通过。
3. 本次只做下面指定的一步，不要顺手实现后续步骤，不要替换框架或无关模块。
4. 配置、密钥、阈值走环境变量，禁止硬编码；密钥、提示词正文、完整文件内容不得写进日志和接口返回。
5. 新增行为配 pytest 单测；单测用 TestClient，不发真实网络请求，不执行破坏性命令。
6. 涉及数据库写入必须事务一致；服务层不直接写业务表，只调用现有 repo 接口。
7. 完成后依次输出：① 改动文件清单 ② 核心实现思路（≤5 条） ③ 测试命令与预期结果 ④ 已知局限与边界。

本次迭代目标：
搭建 HTTP 服务骨架：配置、API Key 鉴权、统一错误格式、/health、/metrics、python -m promise_pi.server 入口。

具体要求：
1. 依赖：在 requirements/pyproject 中增加 fastapi、uvicorn（测试用 httpx / fastapi.testclient）。
2. promise_pi/server/config.py：Settings dataclass，读取 PROMISE_SERVER_HOST(默认 127.0.0.1)、PROMISE_SERVER_PORT(8000)、PROMISE_API_KEY(空)、
   PROMISE_WORKSPACE_ROOT(默认 os.getcwd()，支持逗号分隔多个)、PROMISE_WORKER_COUNT(2)、PROMISE_QUEUE_MAX(100)、
   PROMISE_SHUTDOWN_TIMEOUT(20)、PROMISE_SERVER_AUTO_RESUME(true)、PROMISE_SSE_POLL_INTERVAL(0.3)、PROMISE_MAX_BODY_BYTES(1048576)。
   校验：host 为 0.0.0.0 且 api_key 为空 → 抛 ValueError 并拒绝启动。
3. promise_pi/server/auth.py：require_api_key(request) 依赖；读 X-API-Key 头，用 hmac.compare_digest 与 PROMISE_API_KEY 比较；
   未配置 key 时放行；不匹配抛 401。
4. promise_pi/server/errors.py：统一错误体 {"error":{"code","message","detail"}}；注册 422 / HTTPException / 500 异常处理器；500 返回固定文案不暴露堆栈。
5. promise_pi/server/app.py：create_app(settings=None) 工厂函数（便于测试注入配置）；GET /health 免鉴权（执行 SELECT 1 检查 DB，返回 status/version/db）；
   GET /metrics 需鉴权（调用 snapshot_metrics()，未实现时返回 {}，再加 {"requests_total": N}）；一个简单中间件统计请求数并记请求日志（method/path/status/耗时，不打印 key 与 prompt）。
6. promise_pi/server/__main__.py：python -m promise_pi.server [--host] [--port] 启动 uvicorn。
7. 写 tests/test_server_skeleton.py：
   - 未配置 key：/health 200；/metrics 200
   - 配置 key：/health 仍 200；/metrics 不带 key → 401，带正确 key → 200，带错误 key → 401
   - 404 路由返回统一错误体；非法 JSON / 缺字段请求返回 422 且是统一错误体
   - host=0.0.0.0 且无 key → 启动校验报错
8. 新建 docs/api.md：先写文档头、环境变量表、统一错误体说明与错误码表。
```

**验收标准**：`pytest tests/test_server_skeleton.py` 通过；`PROMISE_API_KEY=secret python -m promise_pi.server` 后 `/health` 免密钥可访问、`/metrics` 带 `X-API-Key: secret` 返回 200 不带返回 401；无 key 时监听 `0.0.0.0` 拒绝启动；错误响应统一为 `{"error": {...}}`。

---

### 迭代 13：任务 API 与单 Worker 执行闭环

**目标**：让调用方能通过 HTTP 提交一个任务，后台由服务进程里的一个 Worker 线程复用现有 `run_to_completion` 跑完，并能查询、列表、取消、恢复。**这一步只开 1 个 Worker，先跑通闭环**，并发留到迭代 14。

**改动文件**：新增 `promise_pi/server/schemas.py`、`promise_pi/server/pool.py`（`TaskPool` 先支持 `worker_count=1`）、`promise_pi/server/routes_tasks.py`、`tests/test_server_tasks.py`；改 `app.py`（挂路由、lifespan 启停 pool）；`docs/api.md` 补任务接口。

**设计要点**：
- 请求模型 `TaskCreate`：`prompt`（必填，1–8000 字符）、`workspace`（可选，缺省用 `PROMISE_WORKSPACE_ROOT` 第一个根）、`task_type`、`verify_command`、`max_model_calls`、`max_runtime_seconds`、`sandbox_mode`、`title`。参数与现有建任务能力一一对应，**校验后原样落库**。
- workspace 安全校验：`Path(workspace).resolve()` 必须是指定存在的目录，且 `os.path.commonpath([root, target]) == root`（对每个允许根检查）；越界返回 400 `invalid_request`。
- 建任务复用现有 `create_session` / `create_turn(session_id, prompt, workspace, ...)`（或现有 `create_task` 封装，以仓库实际函数为准）：API 层生成一个 session（title 取 `title` 或 prompt 前 30 字），写入 `session_id` 到响应；**不新造任务表、不改 schema**。
- 响应模型 `TaskResponse`：`task_id`、`session_id`、`status`、`phase`、`step_count`、`model_calls`、`tokens_in`、`tokens_out`、`pause_reason`、`result`、`error`、`created_at`、`updated_at`（字段从 `repo.get_task` 取，缺失的返回 null/0）。状态码：创建 201（或 200），重复/非法 4xx。
- `TaskPool.submit(task_id)`：`queue.Queue` 入队；Worker 线程循环 `task_id = q.get()` → 核对 DB 中状态可执行 → 调 `run_to_completion(task_id, worker_id=f"server-{pid}-1")`；异常捕获记录日志并写一条 `server_worker_error` 事件（不改任务终态，以库为准）。
- `POST /cancel`：调 `request_cancel(task_id)`；任务不存在 404；已是终态返回 409 `conflict`；成功返回 202 `{"status": "accepted"}`。
- `POST /resume`：查任务；仅 `paused` 且 `pause_reason` 可自动恢复（复用内核 `can_auto_resume` 之类的判定；`unknown_effect` / `approval_required` / `sandbox_unavailable` 等需先人工处理 → 409 并说明）；通过则按内核现有 resume 逻辑转 `pending` 并入队，返回 202。终态任务 409。
- `GET /tasks`：`limit`（默认 20，最大 100）、`offset`、`status` 过滤，返回 `{"items": [...], "total": n}`。
- lifespan：启动时 `pool.start()`，关闭时 `pool.stop()`（迭代 14 再细化优雅）。

**给 AI 的提示词**

```
【项目约束（每次迭代都带上）】
1. 只在现有代码上做增量修改，不重写 agent.py / tools.py / engine.py / goal_runner.py 的核心实现，原有函数签名与 CLI 用法保持兼容。
2. 新增能力放独立文件/目录（promise_pi/server/），尽量不改原有核心文件；旧用法和全部已有测试必须继续通过。
3. 本次只做下面指定的一步，不要顺手实现后续步骤（并发多 worker、SSE、Goal 都不做），不要替换框架或无关模块。
4. 配置、密钥、阈值走环境变量，禁止硬编码；密钥、提示词正文、完整文件内容不得写进日志。
5. 新增行为配 pytest 单测；单测用 TestClient + 假模型 / 替身执行器，不发真实网络请求。
6. 涉及数据库写入必须事务一致；服务层不直接写业务表，只调用现有 repo 与 engine 接口。
7. 完成后依次输出：① 改动文件清单 ② 核心实现思路（≤5 条） ③ 测试命令与预期结果 ④ 已知局限与边界。

本次迭代目标：
实现任务 API 与单 Worker 执行闭环：POST /api/v1/tasks、GET 详情、GET 列表、cancel、resume；后台一个 Worker 线程调用现有 run_to_completion 执行任务。

具体要求：
1. promise_pi/server/schemas.py：Pydantic 模型 TaskCreate(prompt, workspace=None, task_type=None, verify_command=None, max_model_calls=None, max_runtime_seconds=None, sandbox_mode=None, title=None)、TaskResponse、TaskListResponse、AcceptedResponse。
2. 校验：workspace resolve 后必须在 PROMISE_WORKSPACE_ROOT（逗号分隔多个根）之内且是已存在目录，否则 400；越界、含 .. 逃逸一律拒绝。
3. promise_pi/server/pool.py：TaskPool(worker_count=1) —— queue.Queue + 1 个 daemon 线程，worker_id=f"server-{os.getpid()}-{i}"；
   submit(task_id) 入队；Worker 取到后先查 DB 状态是否仍可执行（pending，或可恢复的 paused），再调 engine.run_to_completion(task_id, worker_id)；
   捕获异常写日志与 task_events(kind="server_worker_error")，不吞异常导致线程退出；start()/stop() 方法。
4. 路由 promise_pi/server/routes_tasks.py（前缀 /api/v1）：
   - POST /tasks → 用现有 repo 创建 session 与 turn/task（create_session + create_turn，参数按现有签名），把 workspace/task_type/verify_command/max_model_calls 等写入任务行；pool.submit(task_id)；返回 201 + TaskResponse
   - GET /tasks/{task_id} → TaskResponse；不存在 404
   - GET /tasks?status=&limit=20&offset=0 → 列表 + total
   - POST /tasks/{task_id}/cancel → request_cancel(task_id)；终态 409；返回 202
   - POST /tasks/{task_id}/resume → 仅 paused 且可自动恢复时允许（复用内核判定），转 pending 并入队；否则 409 并说明原因
5. app.py 用 lifespan 启动/关闭 TaskPool；挂载路由；所有业务路由依赖 require_api_key。
6. 写 tests/test_server_tasks.py（假模型，1 个简单任务）：
   - POST /tasks 返回 201 和 task_id；轮询 GET /tasks/{id} 最终 completed，result 非空
   - POST /tasks 传越界 workspace（如 /etc 或 ../../）→ 400
   - GET /tasks 分页与 status 过滤正确；不存在的 task_id → 404
   - cancel：长任务运行中调用 → 最终 cancelled；终态再 cancel → 409
   - resume：paused(budget) 任务调 resume → 202 且被再次执行；paused(unknown_effect) 调 resume → 409
7. docs/api.md 补这 5 个接口的请求/响应示例与错误码。
```

**验收标准**：`test_server_tasks.py` 通过；手工：起服务 → `curl -X POST /api/v1/tasks -d '{"prompt":"写一个 hello.txt"}'` 拿到 `task_id` → 轮询 `GET /tasks/{id}` 看到 `running → completed`，workspace 里文件确实生成；越界 workspace 返回 400；`pytest -q` 全绿。

---

### 迭代 14：并发 Worker 池、幂等与优雅停机

**目标**：把单 Worker 升级成 **N 个 Worker 线程 + 排队**，保证「同一任务不会被两个 Worker 同时执行」「重复 resume 不会双跑」「服务被 kill 后重启能接管 running 任务」「SIGTERM 能安全停」。

**改动文件**：改 `promise_pi/server/pool.py`（`TaskPool` 多线程、去重、恢复、停机）、`promise_pi/server/routes_tasks.py`（加 `GET /api/v1/queue`）、`promise_pi/server/app.py`（lifespan 传 settings）、`promise_pi/engine.py`（加协作式中断标志 `request_interrupt`）、`tests/test_server_pool.py`。

**设计要点**：
- `TaskPool(worker_count=N)`：N 个 Worker 线程，`worker_id=f"server-{pid}-{i}"`；队列 `queue.Queue(maxsize=PROMISE_QUEUE_MAX)`，满则 `submit` 失败返回 429 `too_many_requests`。
- **入队去重**：内存 `_inflight: set[str]` + `threading.Lock`，同一 `task_id` 已在队或在跑时 `submit` 直接返回「已存在」不重复入队；出队执行完 `finally` 移除。这只是优化，**最终互斥靠内核**：每个任务进入 `run_to_completion` 会先拿 `TaskLock` 再 `claim_task`，拿不到锁的 Worker 直接跳过（记录 `takeover_skipped` 或 debug 日志），不会双跑。
- **每个线程独立 sqlite 连接**（或 repo 提供线程局部连接）；DB 连接设 `PRAGMA journal_mode=WAL; PRAGMA busy_timeout=5000`；禁止跨线程共享 connection。
- **启动接管**：`pool.start()` 依次做两件事（只做一次，由主线程完成后再启动 Worker）：
  1. `recover_on_startup(worker_id)` 接管过期租约的 `running` 任务（沿用内核语义：接管成功后把该 task_id 交给 pool 执行；若内核实现为接管后自行执行，则直接调用）；
  2. 若 `PROMISE_SERVER_AUTO_RESUME=true`，把 DB 中 `status=paused AND pause_reason='interrupted'` 的任务转 `pending` 并入队（服务重启续跑；`unknown_effect` / `approval_required` 等绝不自动恢复）。
  3. 把 DB 中 `status=pending` 且不在队里的任务入队（上次停机前没开始的）。
- **协作式中断**（服务层调内核的唯一小改动）：`engine` 增加进程内 `_interrupt_events: dict[task_id, threading.Event]` 与 `request_interrupt(task_id)`；tick 循环开头检查该标志 → 走 `pause_task(interrupted)` 安全边界暂停（保留断点，可 `resume`）。CLI 的 Ctrl+C 未来也可复用同一入口。**不改变任何已有函数签名与默认行为**。
- **优雅停机** `pool.stop(timeout=PROMISE_SHUTDOWN_TIMEOUT)`：置 `stopping=True` 不再接新任务（HTTP 层对新建/恢复返回 503）→ 对所有运行中 task_id 调 `request_interrupt` → 等线程 join(timeout) → 仍未结束的线程不强杀（daemon），进程退出后锁由 OS 释放、租约过期可被下次接管。
- `GET /api/v1/queue`：`{"workers": N, "running": [task_id...], "queued": q, "queue_max": m}`。
- 幂等语义：重复 `POST /resume` 对同一 paused 任务 → 第一次 202，第二次 202 但不重复入队（`_inflight` 或 DB 状态已非 paused 返回 409 明确说明）。

**给 AI 的提示词**

```
【项目约束（每次迭代都带上）】
1. 只在现有代码上做增量修改，不重写 agent.py / tools.py / engine.py / goal_runner.py 的核心实现，原有函数签名与 CLI 用法保持兼容。
2. 新增能力放独立文件/目录（promise_pi/server/），对核心文件只做必要的最小改动并说明；全部已有测试必须继续通过。
3. 本次只做下面指定的一步，不要顺手实现 SSE 与 Goal API，不要替换框架或无关模块。
4. 配置、密钥、阈值走环境变量，禁止硬编码；密钥、提示词正文不得写进日志。
5. 新增行为配 pytest 单测；单测用假模型 / 替身执行器，不发真实网络请求。
6. 涉及数据库写入必须事务一致；并发下同一任务互斥必须依赖内核 TaskLock + lease_epoch，不另写第二套锁。
7. 完成后依次输出：① 改动文件清单 ② 核心实现思路（≤5 条） ③ 测试命令与预期结果 ④ 已知局限与边界。

本次迭代目标：
把 TaskPool 升级为 N 个 Worker 并发 + 有界队列 + 入队去重；服务启动自动接管遗留 running 任务与 interrupted 任务；支持优雅停机；提供队列状态接口。

具体要求：
1. promise_pi/server/pool.py：
   - TaskPool(worker_count=PROMISE_WORKER_COUNT, queue_max=PROMISE_QUEUE_MAX)，N 个 daemon 线程，worker_id=f"server-{os.getpid()}-{i}"
   - submit(task_id)：若 task_id 已在 _inflight 集合（带锁）直接返回 False，不重复入队；队列满返回 QueueFull（上层转 429）
   - Worker：task_id 出队 → 查 DB 状态（pending 或可恢复 paused）→ engine.run_to_completion(task_id, worker_id)；finally 移除 _inflight
   - 每线程独立数据库连接（或使用 repo 的线程局部连接）；SQLite 连接设置 WAL 与 busy_timeout=5000
   - start()：主线程先做启动恢复（只做一次）：
       a) 调 recover_on_startup(worker_id) 接管过期租约的 running 任务并交给 pool 执行
       b) 若 PROMISE_SERVER_AUTO_RESUME=true：把 paused(interrupted) 转 pending 并入队
       c) 把 DB 中 pending 的任务入队
     然后启动 N 个 Worker 线程
   - stop(timeout=PROMISE_SHUTDOWN_TIMEOUT)：置 stopping 标志 → 对运行中 task_id 调 engine.request_interrupt(task_id) → join 等待；不强制杀线程
   - status() -> dict(workers, running, queued, queue_max)
2. promise_pi/engine.py：新增进程内协作式中断：request_interrupt(task_id) 置位；tick 循环开头检查到置位 → pause_task(interrupted) 安全边界退出（断点保留，可 resume）。不改变已有函数签名与默认行为。
3. promise_pi/server/routes_tasks.py：stopping 时 POST /tasks 与 /resume 返回 503；新增 GET /api/v1/queue 返回 pool.status()；resume 重复调用不重复入队。
4. 写 tests/test_server_pool.py：
   - 并发：worker_count=2，同时提交 5 个用假执行器 sleep 0.3s 的任务 → 任一时刻 running ≤ 2，其余排队，最终 5 个都 completed
   - 去重：同一 task_id 连续 submit 两次只执行一次（执行计数 == 1）
   - 双跑防护：两个 Worker 同时拿到同一 pending task 时只有一个能拿 TaskLock 并执行（另一个跳过），任务只完成一次
   - 启动接管：手工构造 status=running 且租约过期的任务 → 新 TaskPool.start() 后该任务被接管并完成
   - auto_resume：构造 paused(interrupted) → 启动后自动续跑完成；构造 paused(unknown_effect) → 启动后不被自动续跑
   - 优雅停机：运行中任务调 pool.stop() → 任务停在 paused(interrupted)，新提交返回 503（HTTP 层）
   - 队列满：queue_max=1 且 worker 被占满时提交返回 429
```

**验收标准**：`test_server_pool.py` 通过；手工：`PROMISE_WORKER_COUNT=2` 起服务，同时 `curl` 提交 5 个任务，`GET /api/v1/queue` 看到 2 running + 3 queued；执行中 `kill -9` 服务进程再重启，重启后该任务被自动接管并跑完；`Ctrl+C` 停服务后任务为 `paused(interrupted)`；`pytest -q` 全绿。

---

### 迭代 15：SSE 事件流与断点续传

**目标**：`GET /api/v1/tasks/{task_id}/events` 以 SSE 实时推送任务事件，支持先回放历史再实时推送，支持 `Last-Event-ID` 断线续传，任务终态后正常结束流。

**改动文件**：新增 `promise_pi/server/sse.py`、`tests/test_server_sse.py`；改 `routes_tasks.py`、`docs/api.md`。

**设计要点**：
- **事实源是 `task_events` 表**，服务层不自己做事件总线：连接循环里按 `seq > last_seq` 调 `repo.list_events(task_id, since=last_seq)` 轮询（间隔 `PROMISE_SSE_POLL_INTERVAL`，默认 0.3s）。好处：多 Worker、甚至 CLI 进程跑的任务都能被 SSE 看到，不丢事件。
- 断点续传：`last_seq` 优先取请求头 `Last-Event-ID`，其次查询参数 `?after_seq=`，都没有则 0。每条消息写 `id: <seq>`。
- SSE 格式：`id: 12\nevent: <event_type>\ndata: <json: {seq, event_type, summary, created_at}>\n\n`；无新事件时每 15s 发一行注释心跳 `: ping\n\n`。
- 结束条件：查到任务处于终态（completed / failed / cancelled / abandoned）且本轮没有新事件 → 再查一次 DB 确认没有滞后事件 → 发 `event: stream_end\ndata: {"task_id": "...", "status": "..."}` 后关闭。任务不存在 → 先返回 404（普通 JSON，不是 SSE）。
- 鉴权：EventSource 浏览器端不能自定义请求头，因此 SSE 接口额外支持查询参数 `?api_key=`（仅此接口允许），仍需 `require_api_key` 逻辑；文档注明优先用 header。
- 单连接回放上限：首次连接最多回放最近 1000 条（`since=0` 时从 `max(0, total-1000)` 开始），避免超长任务一次性吐几万条；文档注明完整事件可用 `GET /api/v1/tasks/{id}/events?after_seq=0` 分段取（通过 `Last-Event-ID` 控制）。
- 响应头 `Cache-Control: no-cache`、`X-Accel-Buffering: no`；每个连接是普通 sync generator / async generator，注意不阻塞事件循环（用 `anyio.to_thread` 或同步 def 路由 + `StreamingResponse`）。

**给 AI 的提示词**

```
【项目约束（每次迭代都带上）】
1. 只在现有代码上做增量修改，不重写 agent.py / tools.py / engine.py / goal_runner.py 的核心实现，原有函数签名与 CLI 用法保持兼容。
2. 新增能力放独立文件/目录（promise_pi/server/），尽量不改原有核心文件；全部已有测试必须继续通过。
3. 本次只做 SSE 事件流这一步，不要顺手做 Goal API。
4. 配置、密钥、阈值走环境变量，禁止硬编码；日志不打印密钥与 prompt 正文。
5. 新增行为配 pytest 单测；单测用 TestClient / 假模型，不发真实网络请求。
6. 事件只读 task_events 表，不在服务层另建事件总线或改内核事件写入逻辑。
7. 完成后依次输出：① 改动文件清单 ② 核心实现思路（≤5 条） ③ 测试命令与预期结果 ④ 已知局限与边界。

本次迭代目标：
实现 GET /api/v1/tasks/{task_id}/events 的 SSE 流：历史回放 + 实时推送 + Last-Event-ID 续传 + 终态关闭。

具体要求：
1. promise_pi/server/sse.py：事件流生成器 stream_task_events(task_id, last_seq, poll_interval)：
   - 循环：调 repo.list_events(task_id, since=last_seq) 取 seq > last_seq 的事件，逐条按 SSE 格式 id/event/data 输出（data 为 {seq, event_type, summary, created_at} 的 JSON）；更新 last_seq
   - 无新事件时每 15 秒输出一行注释心跳 ": ping\n\n"
   - 若任务已终态且本轮无新事件 → 再查一次确认无滞后 → 输出 event: stream_end 后结束
   - 轮询间隔默认 0.3s（PROMISE_SSE_POLL_INTERVAL），不阻塞事件循环（同步生成器 + StreamingResponse 或用线程池）
2. 路由 GET /api/v1/tasks/{task_id}/events：
   - 任务不存在先返回 404（普通 JSON 错误体）
   - last_seq 取请求头 Last-Event-ID，其次查询参数 after_seq，否则 0；若 after_seq=0 且事件总数 > 1000，只回放最近 1000 条
   - 鉴权：除 require_api_key 外，此接口额外接受 ?api_key= 查询参数（浏览器 EventSource 不能设置 header）
   - 响应头 Cache-Control: no-cache、X-Accel-Buffering: no，media_type="text/event-stream"
3. 写 tests/test_server_sse.py：
   - 提交一个简单任务并等完成 → 连 /events 能读到历史事件，包含 task_started 与 task_completed（或实际事件名），最后收到 stream_end
   - 带 Last-Event-ID: <中间 seq> → 只收到 seq 更大的事件，不重不漏
   - 不存在的 task_id → 404
   - 失败/取消的任务 → 流在终态后正确关闭
   - ?api_key= 与 X-API-Key 两种方式都能通过鉴权；错误 key 401
4. docs/api.md 补 SSE 接口：curl -N 示例、事件类型表、Last-Event-ID 说明、心跳与 stream_end 说明、1000 条回放上限。
```

**验收标准**：`test_server_sse.py` 通过；手工：`curl -N -H "X-API-Key: secret" http://127.0.0.1:8000/api/v1/tasks/<id>/events` 能逐条滚出事件直到 `stream_end`；带上一次最后一条的 `id` 作为 `Last-Event-ID` 重新连接，不会重复收到旧事件也不会漏掉新事件。

---

### 迭代 16：Goal API 与生命周期

**目标**：提供 Goal 的 HTTP 管理：创建后后台由 Worker 跑现有 `run_goal` 自动跨 Turn 推进；查询 Goal 状态与 Turns；暂停 / 恢复 / 取消与内核的 `pause_goal` / `resume_goal` / `cancel_goal` 对齐。

**改动文件**：改 `promise_pi/server/schemas.py`、`promise_pi/server/pool.py`（支持 goal 任务项）、`promise_pi/server/routes_goals.py`（新增）、`app.py`（挂路由）；新增 `tests/test_server_goals.py`；`docs/api.md` 补 Goal 接口。

**设计要点**：
- 请求模型 `GoalCreate`：`title`（必填）、`description`、`done_criteria`、`workspace`（校验同迭代 13）、`task_type`、`verify_command`、`max_model_calls`、`max_turns`。每个 Goal 对应一个新 session（复用 `create_session` + `create_goal(session_id, title, description, done_criteria, max_turns)`）。workspace/verify 等 Turn 级配置随 Goal 一起保存：若 `goals` 表没有配置列，**加一列 `config_json TEXT`**（只做加列，不动其他表结构），`next_turn` 新建 Turn 时读取它；若不改表，则记在 session 上，二选一以仓库实际结构为准，并在输出里说明。
- **一个 Goal 占一个 Worker 槽**：`pool.submit_goal(goal_id)` 入同一个队列（元素带 `kind: "task" | "goal"`），Worker 取到 goal 就调 `goal_runner.run_goal(goal_id, worker_id)`。`run_goal` 会阻塞到 Goal 达成 / blocked / 返回（如 budget / interrupted），期间占一个 worker 槽位；因此并发 Goal 数 ≤ `PROMISE_WORKER_COUNT`，在 `docs/api.md` 与 `/queue` 接口里写明。
- `GET /api/v1/goals/{goal_id}` 返回：`goal_id`、`session_id`、`status`、`turns_used`、`max_turns`、`title`、`done_criteria`、`turns`（每个 Turn 的 `task_id`、`turn_index`、`status`、`pause_reason`）。
- `POST /goals/{id}/pause`：查 Goal → 取当前未完成 Turn（`get_open_turn(session_id)`）→ 若存在则 `engine.request_interrupt(turn_id)`（迭代 14 的协作式中断，让运行中的 Turn 在安全边界置 `paused(interrupted)`）→ `pause_goal(goal_id)`；已在 paused → 返回 200 幂等；终态（achieved / abandoned）→ 409。注意：若 Goal 跑在别的进程（如 CLI），本进程只能改 DB 状态，文档注明服务管理的 Goal 请统一经服务操作。
- `POST /goals/{id}/resume`：仅 `paused` → `resume_goal(goal_id)` → 若当前 agent 未在跑，则 `pool.submit_goal(goal_id)` 重新入队（若它还在 Worker 里跑着，则只改状态、由原 worker 的 run_goal 循环继续，不重复入队）；`blocked` 需阻塞原因已解除（复用内核 `resume_goal` 校验）否则 409 并返回原因。`POST /cancel`：`cancel_goal(goal_id)` + 对当前 Turn 调 `request_cancel`（或中断），终态返回 409 幂等处理。
- Goal 的 status 取值与内核一致：`active / paused / blocked / achieved / abandoned`。`achieved` 的回调不需要 SSE（事件表里已有 `goal_evaluated`/`goal_achieved`，调用方可用 Task 的 SSE 看 Turn 事件，Goal 级事件在 `docs/api.md` 注明来自 events 表扩展查询，可后补）。

**给 AI 的提示词**

```
【项目约束（每次迭代都带上）】
1. 只在现有代码上做增量修改，不重写 agent.py / tools.py / engine.py / goal_runner.py 的核心实现，原有函数签名与 CLI 用法保持兼容。
2. 新增能力放独立文件/目录（promise_pi/server/），对核心/存储的最小改动需说明；全部已有测试必须继续通过。
3. 本次只做 Goal API 这一步，不要顺手做别的；Goal 执行完全复用 goal_runner.run_goal，不复制逻辑。
4. 配置、密钥、阈值走环境变量，禁止硬编码；日志不打印密钥与 prompt 正文。
5. 新增行为配 pytest 单测；单测用假模型 + TestClient，不发真实网络请求。
6. 涉及数据库写入必须事务一致；同一会话单未完成 Turn 的唯一索引等已有约束必须继续生效。
7. 完成后依次输出：① 改动文件清单 ② 核心实现思路（≤5 条） ③ 测试命令与预期结果 ④ 已知局限与边界。

本次迭代目标：
实现 Goal API：创建 Goal 并在后台 Worker 中调用 run_goal 自动跨 Turn 推进；查询 Goal 与 Turns；pause / resume / cancel。

具体要求：
1. schemas.py 增加 GoalCreate(title, description=None, done_criteria=None, workspace=None, task_type=None, verify_command=None, max_model_calls=None, max_turns=None)、
   GoalResponse(goal_id, session_id, status, turns_used, max_turns, title, done_criteria, turns=[{task_id, turn_index, status, pause_reason}]); Goal 的 workspace/verify 等配置存入 goals.config_json（加列，默认 NULL），next_turn 建 Turn 时读取。
2. pool.py：队列元素区分 kind="task" / kind="goal"；submit_goal(goal_id) 入同一个有界队列并纳入去重；Worker 遇到 goal 调 goal_runner.run_goal(goal_id, worker_id)。
3. routes_goals.py（前缀 /api/v1, require_api_key）：
   - POST /goals → 校验 workspace → create_session → create_goal → submit_goal → 201 + GoalResponse
   - GET /goals/{goal_id} → 404 若无；否则返回 GoalResponse（turns 来自该 session 下所有 Turn）
   - POST /goals/{goal_id}/pause → 取当前未完成 Turn 调 engine.request_interrupt(turn_id)；调 pause_goal(goal_id)；已 paused 返回 200；终态 409
   - POST /goals/{goal_id}/resume → 仅 paused 允许：调 resume_goal；若该 goal 不在本进程执行且不在队列中 → submit_goal 入队；blocked 且原因未解除 → 409
   - POST /goals/{goal_id}/cancel → 调 cancel_goal；对当前未完成 Turn 调 request_cancel；终态 409
4. app.py 挂载路由。
5. 写 tests/test_server_goals.py（假模型）：
   - POST /goals → 返回 goal_id；等待后 GET → status=achieved，turns_used>=2，turns 列表至少有 2 个 Turn 且第二个 turn_index=2
   - pause：Goal 运行中调用 → status=paused，当前 Turn paused(interrupted)，之后不再新建 Turn；再次 pause 幂等 200
   - resume：paused → active 并继续推进直到 achieved
   - cancel：→ abandoned 且当前 Turn cancelled
   - blocked 的 Goal 调 resume → 409；不存在的 goal_id → 404
6. docs/api.md 补 Goal 接口、状态机、并发说明（一个 Goal 占一个 worker 槽，并发 Goal 数 ≤ PROMISE_WORKER_COUNT）。
```

**验收标准**：`test_server_goals.py` 通过；手工：`POST /api/v1/goals` 返回 `goal_id`，轮询 `GET /api/v1/goals/{id}` 看到 `turns_used` 递增至 `achieved`；运行中调用 `pause` 后 Goal 为 `paused` 且不再新增 Turn；`resume` 后继续；`cancel` 后为 `abandoned`；`pytest -q` 全绿。

---

### 迭代 17：安全加固、端到端验收与接口文档

**目标**：把散落在各步的安全边界统一收紧，补一套端到端冒烟脚本与完整接口文档，完成完整 L2 的收官验收。

**改动文件**：改 `promise_pi/server/app.py`、`promise_pi/server/routes_tasks.py`、`promise_pi/server/config.py`（中间件与校验）；新增 `scripts/smoke_server.py`、`tests/test_server_e2e.py`；完善 `docs/api.md`、`README.md`。

**设计要点**：
- 请求体大小：中间件检查 `Content-Length` / 实际读入字节 > `PROMISE_MAX_BODY_BYTES` → 413 `invalid_request`。
- 路径安全复查：所有接收 `workspace` 的接口走同一个 `validate_workspace()`（resolve → 存在目录 → 在允许根下 → 检查 `commonpath`），统一 400；`prompt`/`title` 长度上限、`limit` ≤ 100、`max_turns` 合理范围（1–50）做 Pydantic 约束（越界 422）。
- 日志：结构化一行一条（request_id、method、path、status、耗时、task_id），不记录 API key、Authorization、prompt 全文、verify_command 参数细节（只记长度）。
- 简单限流（可选但建议）：进程内按 API key / 客户端 IP 的令牌桶，默认 `PROMISE_RATE_LIMIT_PER_MIN=120`，超限 429；设 0 关闭。
- `/metrics` 完善：在 `snapshot_metrics()` 之外补 `queue_depth`、`workers`、`tasks_submitted_total`、`tasks_completed_total`、`requests_total`、`sse_connections`。仍返回 JSON。
- 端到端脚本 `scripts/smoke_server.py`（用标准库 `urllib`/`http.client`，不额外引依赖）：
  1. 启动 `python -m promise_pi.server --port <随机>`（子进程，临时 `PROMISE_HOME`）；
  2. `GET /health` → 200；
  3. 无 key 调 `/api/v1/tasks` → 401；带 key 提交一个 docs 类任务（`--task-type docs`、`PROMISE_FAKE_MODEL=1` 或脚本内注入假模型；若内核没有假模型开关，则提供一个 `PROMISE_FAKE_MODEL` 环境变量在 CLI/服务共用，让模型客户端返回固定脚本，见下注）；
  4. 连接 SSE 读到 `stream_end`；
  5. `GET /tasks/{id}` → `completed`；
  6. 提交 Goal → 轮询到 `achieved`；
  7. 不存在的路径/越界 workspace → 4xx 且是统一错误体；
  8. 输出 PASS/FAIL 与耗时。
  （注：如果主手册迭代 11 的评测里已经有「假模型/替身」的注入方式，直接复用它；没有则在 `promise_pi/llm`（或现有模型客户端封装处）增加 `PROMISE_FAKE_MODEL=1` 时返回脚本化回复的开关，供测试与冒烟共用。）
- `docs/api.md` 定稿：概览、环境变量、鉴权、统一错误体与错误码表、14 个接口逐个 curl 示例（成功 + 典型失败）、SSE 说明、Goal 状态机、并发与限制（`PROMISE_WORKER_COUNT`、队列上限、Goal 占槽、1000 条回放上限、限流）、安全说明（workspace 白名单、`0.0.0.0` 必须配 key、沙箱建议 `PROMISE_SANDBOX=required`）、与 CLI 的关系（共用 `PROMISE_HOME`，不要同时在 CLI 与服务里跑同一个任务——内核锁会拦，但会报锁被持有）。
- `README.md` 增加「服务化运行」一节：启动命令、3 行 curl、演示流程（提交 → SSE → Goal）。

**给 AI 的提示词**

```
【项目约束（每次迭代都带上）】
1. 只在现有代码上做增量修改，不重写 agent.py / tools.py / engine.py / goal_runner.py 的核心实现，原有函数签名与 CLI 用法保持兼容。
2. 改动集中在 promise_pi/server/；对模型客户端的假模型开关只做最小增量，不影响真实调用路径。
3. 本次只做安全加固、端到端脚本与文档，不新增业务接口。
4. 配置、密钥、阈值走环境变量，禁止硬编码；日志不得出现密钥、Authorization、prompt 全文。
5. 新增行为配 pytest 单测；端到端脚本不访问真实网络（用 PROMISE_FAKE_MODEL=1）。
6. 涉及数据库写入必须事务一致，服务层只调用现有 repo 接口。
7. 完成后依次输出：① 改动文件清单 ② 核心实现思路（≤5 条） ③ 测试命令与预期结果 ④ 已知局限与边界。

本次迭代目标：
完成服务层安全加固、端到端冒烟脚本、完整接口文档与 README 服务化说明。

具体要求：
1. app.py：请求体大小中间件（超过 PROMISE_MAX_BODY_BYTES 返回 413 统一错误体）；结构化请求日志（request_id、method、path、status、耗时、task_id，不打印密钥与 prompt）；可选进程内限流（PROMISE_RATE_LIMIT_PER_MIN 默认 120，0 关闭，超限 429）。
2. 统一 validate_workspace() 给所有接收 workspace 的接口复用；schemas 加长度/范围约束：prompt 1..8000，title ≤200，limit 1..100，max_turns 1..50，越界 422。
3. /metrics 补充 queue_depth、workers、tasks_submitted_total、tasks_completed_total、requests_total、sse_connections（在 snapshot_metrics() 结果上合并，仍返回 JSON）。
4. 假模型开关（若主手册迭代 11 已有替身注入则复用）：环境变量 PROMISE_FAKE_MODEL=1 时模型客户端返回脚本化的固定回复，供测试与冒烟使用，不影响默认路径。
5. scripts/smoke_server.py：仅用标准库，起子进程服务（临时 PROMISE_HOME、随机端口、设置 PROMISE_API_KEY 与 PROMISE_FAKE_MODEL=1）→ /health 200 → 无 key 401 → 带 key 提交 docs 任务 → SSE 读到 stream_end → 任务 completed → 提交 Goal 并轮询到 achieved → 越界 workspace 4xx → 打印每步 PASS/FAIL 与耗时，有失败则非零退出。
6. tests/test_server_e2e.py：覆盖冒烟的核心路径（不起子进程，用 TestClient + 假模型 + 临时 PROMISE_HOME），断言全流程通过、日志不含 API key。
7. 定稿 docs/api.md：概览、环境变量表、鉴权、统一错误体与错误码表、全部 14 个接口 curl 示例（含典型错误）、SSE 说明、Goal 状态机、并发与限制、安全说明、与 CLI 共用 PROMISE_HOME 的注意事项。
8. README.md 增加「服务化运行」一节：启动命令、3 行 curl、演示流程、指向 docs/api.md。
```

**验收标准**：`pytest -q` 全绿（含 `test_server_e2e.py`）；`python scripts/smoke_server.py` 全部 PASS 且退出码 0；`docs/api.md` 覆盖 14 个接口且每个有 curl 示例；超限请求体返回 413；带 key 的请求日志中搜不到 key 字符串；README 服务化一节可直接照做跑通。

---

## 4. 服务验收用例（故障注入 / 边界）

| 场景 | 注入方式 | 预期 |
|---|---|---|
| 无 key 访问业务接口 | 配置 `PROMISE_API_KEY` 后不带头 | 401 统一错误体 |
| 对外监听无密钥 | `PROMISE_SERVER_HOST=0.0.0.0` 且不设 key | 启动失败并提示必须设 key |
| workspace 越界 | POST `/tasks` 传 `/etc` 或 `../../` | 400，不创建任务 |
| 并发上限 | `WORKER_COUNT=2`，同时提交 5 个任务 | 同时至多 2 个 running，其余排队，最终全部完成 |
| 队列满 | `QUEUE_MAX=1`，worker 被占满时再提交 | 429 `too_many_requests` |
| 重复 resume / 重复入队 | 对同一 paused 任务并发两次 resume | 只执行一次，无重复写入 |
| 双 Worker 争抢同一任务 | 两个 worker 同时拿到同一 pending task | 只有一个拿到 TaskLock 执行，另一个跳过 |
| 服务进程 kill -9 | 任务 running 时 `kill -9` 服务进程再启动 | 租约过期后新进程 `recover_on_startup` 接管，任务续跑完成 |
| 重启时 interrupted 任务 | 优雅停机留下 `paused(interrupted)` 后重启 | `AUTO_RESUME=true` 自动入队续跑；`unknown_effect` 不自动续跑 |
| 优雅停机 | 运行中发 SIGTERM | 不再收新任务（503），运行中任务到安全边界 `paused(interrupted)` |
| SSE 断线续传 | 读到中间断开，带 `Last-Event-ID` 重连 | 不重复、不丢事件，终态收到 `stream_end` |
| SSE 长任务回放上限 | 任务事件 > 1000 条 | 首次只回放最近 1000 条，可按 `after_seq` 追溯更早 |
| Goal 重复创建 / 暂停恢复取消 | 运行中分别调 pause / resume / cancel | paused 不开新 Turn；resume 继续；cancel → abandoned 且 Turn cancelled；终态再操作 409 |
| 并发 Goal 超过 worker 数 | 同时创建 3 个 Goal，`WORKER_COUNT=2` | 2 个执行，1 个排队，全部按时完成 |
| 模型尝试改 verify | 任务带 `verify_command`，模型输出尝试改它 | 无接口可改；Runtime 仍按建任务时的命令执行 |
| 大请求体 | 提交 2MB 请求体 | 413，统一错误体 |
| 日志泄露检查 | 抓服务日志搜 API key、prompt 关键字 | 搜不到 |

---

## 5. 最终交付与演示

做完迭代 12–17，按下面顺序演示一遍即可作为完整 L2 的证据：

1. `PROMISE_API_KEY=secret PROMISE_WORKER_COUNT=2 PROMISE_SANDBOX=required python -m promise_pi.server` 启动；
2. `curl /health` → ok；无 key 调 `/api/v1/tasks` → 401；
3. 提交一个带 `verify_command` 的 bugfix 任务 → 立刻拿到 `task_id` → `curl -N /events` 看到 `task_started … verify_pass … task_completed`；
4. 提交 5 个任务展示排队与并发（`GET /api/v1/queue`）；
5. 任务运行中 `kill -9` 服务 → 重启 → 任务被接管跑完；
6. 提交一个 Goal → 轮询到 `achieved`，`turns_used >= 2`；中途 `pause` / `resume` 一次；
7. 打开 `docs/api.md` 给面试官看接口与错误码。

**简历/面试一句话**：在持久化 Agent Runtime 之上封装了 FastAPI 服务层与 N 并发 Worker 池，SQLite WAL + 每线程独立连接 + 内核文件锁/租约双保险，支持任务排队、SSE 增量推送与断点续传、Goal 异步跨 Turn 推进、服务重启自动接管与优雅停机。

**与主手册的关系**：主手册迭代 1–11 是内核（不改）；本手册 6 步只是外壳与验收，所有状态、事件、锁、租约、沙箱、验收都直接复用。若只想快速演示，可先做 12–14（骨架 + 任务 API + 并发池），15–17 补齐 SSE、Goal API 与文档。
> （注：部分内容由豆包 AI 生成）