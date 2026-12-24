# 迭代 2 迭代稿：Session / Turn / Task 状态与事件机制

> 来源：`docs/精简版本设计文档/00、Promise-Agent-迭代路线图.md` 第 2 行 + 当前代码（`promise_pi/` 尚无 `runtime/` 包）。
> 前置：迭代 1 收尾（`test_smoke.py` 落地、`pytest -q` 全绿）。本代只新增文件，不改 `agent.py` / `cli.py` / `tools.py`，因此迭代 1 的具体实现不影响本代开工。
> 性质：本次迭代的唯一权威稿；细节若与 v3 手册冲突，以本文件为准。收尾后归档，不再回改。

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
新增 promise_pi/runtime/__init__.py、state.py、events.py 与 tests/test_state.py，定义 Session / Goal / Turn(Task) 的状态、执行阶段、暂停原因、事件类型与合法迁移表。本代只做数据语义与纯函数，不接持久化、不改主循环。

具体要求：
1. runtime/state.py 模块 docstring 写清层级：Session（持久会话，必选）→ Turn（= tasks 一行）→ step（Turn 内一次模型-工具循环）；Goal 是挂在 Session 上的可选持续目标，一个 Session 至多一个；普通任务不挂 Goal。
2. 枚举（继承 str + Enum，便于落库与日志）：
   - TaskStatus：pending / running / paused / completed / failed / cancelled
   - TaskPhase：await_model / await_tools / await_verify
   - PauseReason：budget / interrupted / unknown_effect / approval_required / context_limit / stagnation / sandbox_unavailable / lease_lost
   - SessionStatus：active / paused / closed
   - GoalStatus：active / paused / achieved / blocked / abandoned（paused 是用户主动暂停，blocked 是系统遇阻等人工）
3. 迁移表与辅助函数：
   - Task 合法迁移：pending→running；running→paused/completed/failed/cancelled；paused→running/cancelled；completed/failed/cancelled 为终态，不可迁出。
   - Goal 合法迁移：active→paused/achieved/blocked/abandoned；paused→active/abandoned；blocked→active/abandoned；achieved/abandoned 为终态。
   - 实现 assert_transition(old, new)（非法抛 ValueError）、assert_goal_transition(old, new)、is_terminal(status)、can_auto_resume(reason)（unknown_effect / approval_required / sandbox_unavailable 返回 False，其余 True）。
   - TERMINAL 等集合明确导出，避免调用方散落硬编码字符串。
4. runtime/events.py：
   - EventType 至少包含：goal_created、goal_evaluated、goal_achieved、goal_blocked、goal_paused、goal_resumed、goal_cancelled、session_created、turn_created、turn_started、turn_paused、turn_resumed、turn_completed、turn_failed、turn_cancelled、model_requested、model_replied、tool_started、tool_finished、tool_blocked、verify_passed、verify_failed、context_summarized、plan_updated、stagnation_detected、lease_taken_over、worker_heartbeat、budget_exceeded。
   - make_event(type, **data) -> dict，返回字段 type、ts（UTC ISO8601）、data；type 接受 EventType 或其字符串值。
   - 后续迭代只会新增事件名，本代不允许改名或删除。
5. runtime/__init__.py 只做轻量导出（state 与 events 的公开名称），不写业务逻辑。
6. tests/test_state.py 覆盖：终态不可迁移；非法迁移抛 ValueError；Task 全部合法迁移；Goal 迁移（active↔paused、blocked→active、终态不可迁）；can_auto_resume 对 8 种暂停原因的判定；事件构造器字段完整且 ts 可解析为 UTC ISO8601；所有事件名唯一。
7. 只做本步：不写 engine.py、store/、不改 cli.py / agent.py / tools.py；不提前实现 Goal 生命周期函数。
```

## 验收（自己跑，不看 AI 自述）

```powershell
.\.venv\Scripts\python.exe -m pytest -q tests/test_state.py
.\.venv\Scripts\python.exe -m pytest -q
```

- 新测试和迭代 1 的 29 项回归测试全部通过。
- 迁移表、终态、Goal 生命周期迁移、`can_auto_resume`、事件类型覆盖完整；
- 抽查：`assert_transition("completed", "running")` 抛 `ValueError`；`can_auto_resume("unknown_effect") is False`；`make_event(EventType.turn_started, task_id="t1")` 含 `type/ts/data`。

## 收尾

1. `git commit -m "iter2: runtime state and event semantics"`；
2. `docs/精简版本设计文档/iterlog.md` 追加迭代 2 一节，冻结以下接口（后一代只依赖这里）：
   - 文件：`promise_pi/runtime/__init__.py`、`state.py`、`events.py`、`tests/test_state.py`；
   - 公开名称：5 个枚举、`assert_transition`、`assert_goal_transition`、`is_terminal`、`can_auto_resume`、`make_event`；
   - 事件名清单（全量抄入 iterlog，后一代直接用）；
   - 明确「无数据库、无环境变量」；
   - 遗留问题（如果有）。
3. 更新路线图「状态」列：迭代 2 → 完成。
