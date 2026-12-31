# 09 · Windows CLI 窗口底部输入覆盖及退格异常

[问题索引](README.md) · Windows CLI · **源码已修，待离线包复验**

窗口滚到底部后，继续输入会覆盖行首，退格时整行看似消失。原记录尚未确认原环境与离线包的修复效果。

## 修复前，哪两套代码负责输入？

**切换点在第一条任务结束后。** Windows 交互首屏由 CLI 自己逐键编辑。进入对话循环后，每次追问都交给 Python 内置的 `input()`。这两条路径先后执行，没有证据表明它们同时读取了同一个按键。

### 首屏由 CLI 读取按键并重绘一行

修复前 [app.py](../../promise_pi/clients/cli/app.py) 的 `_start()` 根据终端能力选择首条任务的输入方式。以下为当时的关键语句。

```python
task = first_task(renderer, args, size) if size else _read_task(renderer.prompt)
```

进入 `first_task()` 后，[console_input.py](../../promise_pi/clients/cli/console_input.py) 通过 `ReadConsoleInputW` 读取 Windows 控制台事件。首屏维护完整文本 `text` 和光标索引 `cursor`，用 `_input_line()` 截取光标附近能放下的文字。下面两行保留在当前的 [first_task.draw](../../promise_pi/clients/cli/startup.py#L97) 中。

```python
line, col = _input_line(renderer, size[0], text, cursor)
write(f"{prefix}\x1b[{row};1H\x1b[2K{line}\x1b[{row};{col}H")
```

其中 `\x1b[2K` 会清除当前显示行，紧接着写入 `line` 并恢复光标。长文本在欢迎屏里水平滚动。首条任务提交时，程序退出临时屏幕，回到主屏。

### 追问交给 Python 的 input()

修复前的 `app.py` 在每轮回答后直接调用 `_read_task(renderer.prompt)`。该函数当时只负责接收整行、去掉首尾空白和忽略空输入。

```python
def _read_task(prompt):
    while True:
        task = input(prompt).lstrip("\ufeff").strip()
        if task:
            return task
```

**用户报告的覆盖和退格异常发生在追问阶段。** 此时程序要等到回车后才拿到整行，无法在每次退格后检查文字、换行位置或光标坐标。首屏的清行逻辑此时已结束。现有截图只能确认文字从画面消失，无法证明整段输入已被删除，也无法据此锁定 Python 或 Windows Terminal 的底层原因。

## 修复后，两个画面共用编辑逻辑

[app.py 的 _read_task](../../promise_pi/clients/cli/app.py#L23) 现在接收渲染器。支持交互绘制的 Windows 终端进入 `next_task()`，其他环境保留原来的整行输入方式。

```python
def _read_task(renderer):
    size = interactive_size(renderer)
    if size:
        return next_task(renderer, size)
    while True:
        task = input(renderer.prompt).lstrip("\ufeff").strip()
        if task:
            return task
```

[首屏 first_task](../../promise_pi/clients/cli/startup.py#L81) 和 [追问 next_task](../../promise_pi/clients/cli/startup.py#L130) 都调用 `_edit(renderer, size, draw)`。两者共用按键处理，分别提供单行和多行的 `draw` 函数。

### 退格只修改文本中光标前的一个字符

[共享编辑器](../../promise_pi/clients/cli/startup.py#L69) 对 Delete 和 Backspace 分别处理。即使光标位于下一行开头，也按完整字符串的索引删除。

```python
elif key == "delete":
    text = text[:cursor] + text[cursor + 1:]
elif key == "\b" and cursor:
    text = text[:cursor - 1] + text[cursor:]
    cursor -= 1
```

### 追问按列宽分行，再根据光标重绘

[分行函数](../../promise_pi/clients/cli/startup.py#L110) 给终端留出末列，按 [display_width](../../promise_pi/clients/cli/theme.py) 计算中文和英文占用的列数。下面是 [追问重绘](../../promise_pi/clients/cli/startup.py#L135) 的核心代码。

```python
def rewind():
    return "\r" + (f"\x1b[{offset}A" if offset else "") + "\x1b[J"

def draw(size, text, cursor):
    nonlocal offset
    columns, height = size
    rows, (row, col) = _input_rows(renderer, columns, text, cursor)
    start = max(0, row - height + 1)
    visible = rows[start:start + height]
    frame = rewind() + "\n".join(visible)
    offset = row - start
    up = len(visible) - 1 - offset
    if up:
        frame += f"\x1b[{up}A"
    write(frame + f"\x1b[{col}G")
```

`rewind()` 回到上一帧可见输入区的起点，并从那里清到屏幕末尾。随后用显式换行写入可见行，窗口到底时由换行推动滚动。最后把光标移回目标行和列。即使屏幕只能显示一部分，`text` 仍保存完整输入。

### 用 15 列窗口复验跨行退格

[回归用例](../../tests/clients/test_startup.py#L83) 将终端设为 15 列、3 行。末列预留，提示符 `promise> ` 占 9 列，第一行还可输入 5 列。下表列号从 1 开始，只计算输入区域的行。

| 操作 | 完整文本 | 第一行 | 第二行 | 光标 |
| --- | --- | --- | --- | --- |
| 输入甲乙a | 甲乙a | promise> 甲乙a | 空 | 第 1 行第 15 列 |
| 再输入中 | 甲乙a中 | promise> 甲乙a | 中 | 第 2 行第 3 列 |
| 按一次 Backspace | 甲乙a | promise> 甲乙a | 空 | 第 1 行第 15 列 |

用例还继续输入“文”、左移、退格、Delete、输入“好”并回车，断言最终提交的内容为“甲乙好”。这个检查同时覆盖重绘结果和提交值，能区分画面异常与输入内容丢失。

## 建议复验

在 Windows Terminal 中反复输入 /help 至窗口滚到底，输入超过两行的中英文，在换行处退格、插入、移动光标。预期只删一个字符，前文保留，新行可见。再测试超过窗口高度的输入。

## 此前验证记录

此前全套测试 141 项通过。[输入回归测试](../../tests/clients/test_startup.py)覆盖跨行编辑及超高输入。交互终端已检查中文换行、退格和续写。原启动快捷方式与更新后的离线包仍待复验。

---

## 语雀记录

原题「09、 Windows CLI 窗口底部输入覆盖及退格异常」

| 属性 | 内容 |
| --- | --- |
| 问题编号 | BUG-001 |
| 发现日期 | 2026-12-30 |
| 所属模块 | CLI / 终端交互 |
| 问题类型 | 功能缺陷、终端兼容性 |
| 严重程度 | P1（建议，影响正常使用） |
| 发现环境 | Windows Terminal |
| 发现版本 | v0.1.2 开发阶段 |
| 当前状态 | 源码已修复，待离线包复验 |

### 1. 问题描述
命令行窗口输出内容到达底部后，继续输入文字时出现以下异常。

+ 无法正常向下换行。
+ 新输入的文字从当前行开头覆盖已有内容。
+ 按退格键时，整行输入内容消失。
+ 无法正常编辑较长的输入内容。

### 2. 问题截图
![Windows CLI 窗口底部输入覆盖及退格异常（语雀截图）](assets/09/1.png)

### 3. 复现步骤
1. 启动 Promise Baseline CLI。
2. 发起一次能够产生较长回复的对话。
3. 等待输出内容到达终端窗口底部。
4. 继续输入超过一行的中文或中英文混合内容。
5. 按 Backspace 删除部分文字。
6. 观察光标位置及输入内容变化。

### 4. 预期结果
+ 输入到行尾自动换行。
+ 到达窗口底部自动滚动。
+ 退格只删除光标前一个字符。
+ 已输入的其他内容保持完整。

### 5. 原因分析
代码检查发现，CLI 首屏与后续对话使用了两套输入机制。

+ 首屏使用自定义 Windows 控制台输入逻辑。
+ 后续对话使用 Python 原生 `input()`。

原有后续输入逻辑没有自行管理跨行布局、光标定位和输入区域重绘。具体底层触发原因尚未完全隔离验证。

### 6. 修复方案
+ 统一 Windows 交互模式下的按键处理逻辑。
+ 根据终端实际列宽计算输入布局。
+ 支持中文宽字符计算。
+ 支持跨行编辑、删除和光标移动。
+ 支持超出窗口高度的长文本输入。
+ 保留非交互环境的原有输入方式。

### 7. 涉及文件
```plain
promise_pi/clients/cli/app.py
promise_pi/clients/cli/startup.py
tests/clients/test_startup.py
```

### 8. 回归测试
| 测试场景 | 结果 |
| --- | --- |
| 中文长文本自动换行 | ✅ 通过 |
| 跨行退格 | ✅ 通过 |
| 跨行删除及插入 | ✅ 通过 |
| 超出窗口高度的输入 | ✅ 通过 |
| Windows 交互终端底部输入 | ✅ 通过 |
| 全量自动化测试 | ✅ 141 项通过 |
| 原始用户环境复验 | ⏳ 待验证 |
| 离线发布包复验 | ⏳ 待验证 |

### 9. 后续注意事项
后续修改 CLI 输入、终端渲染、动态进度、窗口缩放等功能时，需要回归验证上述场景，避免问题再次出现。

## V0.1.3 复验 · 2026-12-31

独立解包后在 Windows PTY 连续执行 /help，滚屏后退格修正 /exit，正常退出。当前会话显示普通提示符，仍需在原终端核验横幅模式的底部重绘。工作树及离线包各 168 项通过。
