# Promise Coding Agent V0.1.3 · Baseline

在一个 CLI 会话内连续完成检索、编辑和验证。先读 [Component 00 · Core](core/README.md)，再沿着一次工具调用看 Loop、模型和工具如何协作。

## 启动

Windows x64 + Python 3.12 可使用[离线开发包](../OFFLINE.md)，解压后运行 `scripts\setup.cmd`。以下是联网安装方式。

交互启动时，参数和模型配置检查通过后即可在 `promise>` 输入。后台同时加载模型和工具，首条任务会等待初始化完成，再交给同一个 Runtime 串行执行。预加载不会调用模型 API。直接传入任务时同步初始化。

在工作树根目录使用 Python 3.12。依赖装在项目内的 `.venv`，该目录已由 `.gitignore` 排除，不进版本库。运行依赖写在 `promise_pi/requirements.txt`，`pytest` 在 `requirements-dev.txt` 中单独声明。

```cmd
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.venv\Scripts\python.exe -m pytest -q
```

在环境变量或本工作树根目录的 `.env` 中提供 `LLM_API_KEY`、`LLM_MODEL` 和可选的 `LLM_BASE_URL`。已有环境变量优先。模型需要支持 Chat Completions 工具调用。

```cmd
.venv\Scripts\python.exe -m promise_pi --cwd D:\work\example "运行单元测试，修复失败项并复测"
```

如果本工作树与已配置的 `promise` 主工作树并列，可在 Windows cmd 中直接复用它的虚拟环境和配置，不用复制密钥。

```cmd
..\promise\.venv\Scripts\python.exe -m dotenv -f ..\promise\.env run --no-override -- ..\promise\.venv\Scripts\python.exe -m promise_pi
```

| 参数 | 默认与用途 |
| --- | --- |
| `--cwd` | 当前目录。工具从这里工作，项目说明也从这里向上查找到 Git 根目录 |
| `--permission-mode` | 默认 `workspace`。`full` 允许 list_dir、read、write、edit、glob、grep 按当前系统用户权限访问工作区外 |
| `--command-timeout` | 单次 shell 命令 30 秒，必须为正整数 |
| `-v`、`--verbose` | 显示任务 ID、Step、模型耗时与工具调用 ID |
| `task` | 可选的首条任务。完成后继续等待输入 |

`shell` 在两种模式下都能以当前用户权限访问工作区外。建议先在受信任的练习仓库验收。项目说明每层依次选取 AGENTS.override.md、AGENTS.md、PROMISE.md 中第一个可用文件。

## 执行进度

默认显示工具目标、实际结果、耗时和任务统计。终端支持时原位更新运行状态。文件修改带精简 Diff，Shell 执行前展示允许公开的命令摘要。调试模式同样执行脱敏。

交互终端里每个工具是一块：调用一行，结果与 Diff 缩进在下面，块之间留一个空行。

```text
⏺ Read(calc.py:1-4)
  ⎿  1ms

⏺ Edit(calc.py)
  ⎿  +1 -1 · 3ms
      -    return a - b
      +    return a + b

⏺ Shell(python calc.py)
  ⎿  exit 0 · 195ms
```

重定向到文件或管道时改为逐行记录，格式稳定便于搜索：

```text
  ✓ Read   calc.py:1-4  · 1ms
  ✓ Edit   calc.py  · +1 -1 · 3ms
      -    return a - b
      +    return a + b
  ✓ Shell  python calc.py  · exit 0 · 195ms
```

[客户端接入说明](clients/README.md) 包含独立 JSON 客户端示例。[CLI](clients/cli/README.md) 介绍格式、终端兼容性和展示边界。

## 沿着一条请求阅读源码

1. [CLI](clients/cli/app.py) 读取输入，[脱敏模块](utils/redaction.py) 遮盖敏感信息，[配置](config.py) 提供权限、模型环境和项目说明。
2. [Bootstrap](core/bootstrap.py) 创建组件，在 [注册表](core/registry.py) 中绑定请求类型和处理器。[Runtime](core/runtime.py) 驱动 Loop，通过注册表投递 [公共消息](core/messages.py)。只有模型可见的 Item 进入历史。
3. [Component 01 · Agent Loop](component_01_agent_loop/README.md) 创建 Turn。每次请求模型推进一个 Step。模型直答时结束本次任务。
4. [Component 02 · 模型接入](component_02_model/README.md) 转换消息并返回正文及工具调用。SDK 请求超时 60 秒，关闭自动重试。
5. [Component 03 · 工具层](component_03_tools/README.md) 执行调用并返回带 ID 的结果。Loop 收齐整批回执后继续请求模型。

可从 [批次测试](../tests/component_01_agent_loop/test_loop.py) 看两条回执如何配对，再从 [集成测试](../tests/integration/test_cli.py) 看命令失败、精确修改、复测通过的完整路径。

## 运行边界

模型调用次数、总时长和费用没有自动上限。每个 Turn 从 Step 1 开始计数。注意观察重复动作与 API 消耗。`/help` 就地显示命令、快捷操作、权限模式和用法，不发送给模型；Ctrl+C 中断并退出，`/exit` 正常退出。已写文件不会回滚。

会话历史只存在内存中。没有自动压缩、停滞检测、数据库、租约、断点恢复或后台任务。模型请求失败时提示错误，等待下一条输入。工具执行失败会回传给模型，供它决定下一步。

## 验收

[第四组件示例](../tests/integration/test_component_integration.py) 展示如何让新的请求经过 Runtime 并取回响应。

先在临时目录创建一个带 unittest 的计算器，再要求定位 add 的定义、运行测试、修复并复测。检查文件差异和实际退出码。随后追问刚才改了什么，检查跨 Turn 历史。用九轮测试验证第八批工具执行后仍能请求模型，用 SIGINT 测试验证中断后没有新派发。

后续按清单逐步建设 04 状态与持久化、05 上下文、06 安全、07 恢复与租约、08 Goal 与规划、09 可观测性。每个节点同步更新对应组件的 README 和测试。
