# Promise CLI

在配置好模型的工作树根目录运行 `python -m promise_pi`。加 `-v` 或 `--verbose` 可查看任务 ID、模型 Step 和工具调用 ID。输入 `/help` 查看内置命令、快捷操作、权限模式和基本用法，只读取启动参数，不请求模型；`/exit` 退出，Ctrl+C 中断，已经写入的文件不会回滚。

## 读一条输出

```text
  [OK] Read   src/main.py:5-28  · 2ms
  [OK] Edit   src/main.py  · +2 -1 · 4ms
  [RUN] Shell  python -m pytest -q
  [OK] Shell  python -m pytest -q  · exit 0 · 12 passed · 1.3s
```

- [app.py](app.py) 负责预加载、输入、内置命令（`/help`、`/exit`）、提交和最终回答。[renderer.py](renderer.py) 按调用 ID 关联事件。
- [formatters.py](formatters.py) 显示目录条目、匹配数量、读取范围、写入行数、增删行数和命令结果。搜索不完整时显示提示。
- [theme.py](theme.py) 处理颜色和终端宽度。交互时原位更新执行状态。设置 `NO_COLOR` 可禁用颜色。重定向时使用纯文本，Shell 保留执行前的记录。
- Diff 预览最多 12 行，每行最多 160 个字符。受保护路径和常见密钥文件省略预览。只展开可识别的简单开发命令，复杂命令和敏感参数会隐藏。终端不回显任意子进程日志。

显示摘要不改变文件权限或命令执行权限。详见[项目运行边界](../../README.md)。
