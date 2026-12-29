# Promise Coding Agent Demo

使用 Python 和 LangChain 实现一个本地 Coding Agent。主流程沿用原版：调用模型、执行它请求的工具、把工具回执送回模型。

- `cli.py` 加载配置、绑定工具、接收输入。
- `agent.py` 负责模型与工具之间的循环，并保留对话历史。
- `tools.py` 提供目录列表、glob 模式匹配、grep 内容搜索、文件读取、新建文件、精确编辑和命令执行。

在 Promise 根目录安装依赖和测试工具。

```cmd
python -m pip install -r promise_pi/requirements.txt pytest
python -m pytest -q
```

`-m pip` 让 Python 按模块名运行 `pip`。`install` 是 pip 的安装命令，`-r` 后的路径指向依赖清单。自动测试不需要真实模型配置。


通过环境变量或根目录的 `.env` 设置 `LLM_API_KEY`、`LLM_MODEL` 和可选的 `LLM_BASE_URL`。程序从 `cli.py` 所在目录逐级向上查找，加载最近的一份 `.env`。搜索在 Git 仓库根目录结束。已有的同名环境变量优先。模型服务须支持 Chat Completions 工具调用。

```cmd
python -m promise_pi --cwd "D:\path\to\python-project" "修复失败的测试并总结改动"
python -m promise_pi --cwd "D:\path\to\python-project"
```

`-m promise_pi` 会运行包内的 `__main__.py`。`--cwd` 后面接工作区路径，省略时使用启动命令的当前目录。双引号把包含空格的路径或完整的任务文本作为一个参数传给程序。


传入任务时先执行这条任务，再显示 `promise>` 等待下一条输入。省略任务时直接显示提示符。后续任务沿用同一段对话历史，输入 `/exit` 结束。输入流关闭时返回最近一条任务的退出码，没有执行过任务时返回 `0`。Agent 会参考工作区及其上级目录的项目说明来选择验证命令。每个目录优先读取 `AGENTS.override.md`，其次是 `AGENTS.md`、`PROMISE.md`。遇到 Git 仓库根目录时，读完该级就结束查找。`--max-model-calls` 默认是 8，最后一轮如果仍收到工具请求，程序会停止执行。会话历史保存在内存中。

`shell` 在选定的工作区启动本地命令并回传退出码和日志。例如仓库使用 npm 时可以运行 `npm test`，使用 pytest 时可以运行 `python -m pytest`。默认超时为 30 秒，可用 `--command-timeout` 调整。命令以当前用户权限运行，请在信任的项目中使用。

`glob` 按工作区内的相对路径模式查找文件，支持 `*`、`?`、`**` 和字符集合。搜索从模式的固定目录前缀开始，最多返回 200 个文件。

`grep` 默认逐行匹配字面文本，返回 `相对路径:行号:行内容`。需要正则时，在工具参数中显式设定 `regex: true`。正则在子进程中编译和匹配，达到搜索截止时间时，父进程会终止并回收子进程。最多返回 100 条命中，每条命中行最多显示前 500 个字符。

每次搜索最多检查 10,000 个目录项，搜索时间预算为 3 秒。`grep` 最多读取 16 MiB，并跳过超过 1,000,000 字节的文件和含空字节的文件。递归搜索会跳过 `.git`、`.venv`、`node_modules` 等目录、`.env` 系列文件及符号链接。触及预算或结果条数上限时，工具会保留已收集的结果并标明搜索未完成。
