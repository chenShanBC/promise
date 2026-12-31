# 08 · Shell 命令参数隐藏，执行期间看不到耗时

[问题索引](README.md) · Shell 与 CLI · **源码已修，Windows 交互终端已验证**

## 1. 问题现场

[原截图](assets/08/1.png) 中，安装项目依赖的多次调用都显示 `Shell([命令参数已隐藏])`。两条命令分别用时 10.6 秒和 14.1 秒，用户要等到结束才能看到耗时和退出码。截图没有保留原始命令，无法反推出每条被隐藏的参数。

## 2. 两个原因

**命令在进入 CLI 前就被替换了。** 旧版 [event_data.py](../../promise_pi/core/event_data.py) 只允许少量简单命令完整显示。即使没有敏感信息，`python -m venv .venv` 和 `python -m pip install -r requirements.txt` 也不匹配旧规则。

```python
if key == "command" and (not _COMMAND.fullmatch(value) or _SENSITIVE.search(value)):
    value = "[命令参数已隐藏]"
```

**两次事件之间没有进度通知。** 旧版 [shell.py](../../promise_pi/component_03_tools/shell.py) 同步等待 `subprocess.run(..., stdout=subprocess.PIPE, stderr=subprocess.STDOUT)` 返回。客户端在 `tool.started` 和 `tool.completed` 之间只保留静态占位，无法得知已收到多少输出。

## 3. 修复方案

### 3.1 根据命令内容决定展示范围

扩展常用开发命令的允许列表，增加虚拟环境、pip 和项目内 Python 解释器等形式。遇到复杂参数或敏感内容时，只提取能识别的操作前缀。该处理只影响展示，执行时仍使用原始调用。

```python
def _command_label(value, redact):
    value = value.strip(" ")
    if (not _SENSITIVE.search(value) and redact(value) == value
            and (_COMMAND.fullmatch(value) or _SETUP.fullmatch(value))):
        return value
    match = _OPERATION.match(value)
    return (match[0] + " " if match else "") + "[命令参数已隐藏]"
```

| 示例输入 | 事件中的命令摘要 |
| --- | --- |
| `python -m pip install -r requirements.txt` | `python -m pip install -r requirements.txt` |
| `git status && echo demo` | `git status [命令参数已隐藏]` |
| `python -c 'print(123)'` | `python -c [命令参数已隐藏]` |
| 未识别的程序 | `[命令参数已隐藏]` |

### 3.2 每秒原位更新已运行时间

[CLI 渲染器](../../promise_pi/clients/cli/renderer.py) 收到 Shell 的 `tool.started` 后立即显示“已运行 0 秒”。交互模式下，计时线程使用单调时钟计算实际经过的秒数，按下一个整秒安排刷新。即使命令一直没有输出，计时也会继续。长命令会被截短，为计时留出空间。

```python
def _start_timer(self, title):
    stop = Event()
    started = monotonic()
    self._busy(title, "已运行 0 秒")

    def refresh():
        seconds = 0
        while not stop.wait(max(0, started + seconds + 1 - monotonic())):
            seconds = int(monotonic() - started)
            self._clear()
            self._busy(title, f"已运行 {seconds} 秒")

    thread = Thread(target=refresh, name="shell-timer", daemon=True)
    thread.start()
    self._timer = stop, thread
```

当前工具同步执行。[事件层](../../promise_pi/core/events.py) 在派发结束时通过 finally 通知客户端。渲染器先唤醒并等待计时线程退出，再清除临时行、显示退出结果，避免计时覆盖下一条输入。重定向、管道及 TERM=dumb 保持纯文本记录。计时仅表示已经等待了多久，无法判断子进程是否卡住。

```python
if self._timer is not None:
    stop, thread = self._timer
    stop.set()
    thread.join()
    self._timer = None
self._clear()
```

## 4. 验证记录 · 2026-12-30

在 Windows 交互终端使用已配置的 DeepSeek，限制模型仅调用一次 `python timer.py`。样例在临时目录中静默等待 3.4 秒。下方前四行是同一状态行在不同时刻的内容，最后两行是最终结果。

```text
✻ Shell(python timer.py) · 已运行 0 秒
✻ Shell(python timer.py) · 已运行 1 秒
✻ Shell(python timer.py) · 已运行 2 秒
✻ Shell(python timer.py) · 已运行 3 秒
⏺ Shell(python timer.py)
  ⎿  exit 0 · 3.7s
```

本次模型调用 2 次，Shell 调用 1 次，整轮耗时 4.8 秒。Shell 的耗时单独统计，包含进程启动开销。

[新增测试](../../tests/integration/test_shell_progress.py) 覆盖命令摘要、敏感参数、静默计时、非零退出、超时清理和重定向。运行 `.venv\Scripts\python -m pytest -q --tb=short`，152 项通过。未重跑截图中的依赖安装，未重打或复验离线包。

## 5. 复验步骤

在临时工作区保存以下 `timer.py`，重启源码版 CLI 后让 Agent 用 Shell 执行 `python timer.py`。检查计时是否逐秒更新、结束后是否停止刷新，以及后续输入是否正常。

```python
import time

time.sleep(3.4)
print("done")
```

---

## 语雀记录

原题「08、shell命令的参数隐藏了、并且看不到运行进度，最好有个百分数」

![Shell 命令参数隐藏，执行进度不可见（语雀截图）](assets/08/1.png)

## V0.1.3 复验 · 2026-12-31

shell.py 加入有界缓冲。test_shell_progress.py 和命令超时回归通过，未重新调用 DeepSeek。工作树及离线包各 168 项通过。
