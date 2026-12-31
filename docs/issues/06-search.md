# 06 · glob / grep 无法搜索工作区外路径

[问题索引](README.md) · 搜索工具 · **已修复，回归通过**

原先两种权限都局限于工作区。现在 workspace 保持限制，full 可显式指定外部目标。未指定路径时仍从工作区开始。

## 仓库核对

[搜索实现](../../promise_pi/component_03_tools/search.py)和[搜索测试](../../tests/component_03_tools/test_search.py)覆盖路径、匹配和资源限制。CLI 的 /help 区分 workspace 与 full 两种权限。

## 建议复验

在临时工作区内外各放一个相同的无敏感内容样例。对比两种权限下的相对路径、绝对路径和 Windows 分隔符。分别记录越界拒绝、零命中和结果不完整。

---

## 语雀记录

原题「06、glob_grep 工具被限制死了在工作区起效」

![glob / grep 无法搜索工作区外路径（语雀截图）](assets/06/1.png)

这个直接让跑修复了

**`glob` 和 `grep` 现在跟随 `--permission-mode` 权限模式。**

| 工具 | workspace 模式 | full 模式 |
| --- | --- | --- |
| `list_dir` | 仅工作区 | 当前系统用户权限 |
| `read` | 仅工作区 | 当前系统用户权限 |
| `write` | 仅工作区 | 当前系统用户权限 |
| `edit` | 仅工作区 | 当前系统用户权限 |
| `glob` | 仅工作区 | **可搜索工作区外** |
| `grep` | 仅工作区 | **可搜索工作区外** |
| `shell` | 当前系统用户权限 | 当前系统用户权限 |

`full` 模式下，模型现在可以直接调用：

```plain
glob(pattern="D:/study/**/*.py")
glob(pattern="../promise/**/*.py")

grep(pattern="class AgentLoop", path="D:/study")
grep(pattern="TODO", path="../promise")
```

同时保留了以下行为：

+ 未指定其他路径时，默认从当前工作区搜索，避免无意间扫描整块磁盘。
+ 工作区内的结果返回相对路径，工作区外的结果返回绝对路径。
+ 递归搜索默认跳过 `.git`、`.env` 等路径，`full` 模式允许显式指定。
+ 保留原有搜索预算、超时限制、结果截断和敏感信息脱敏机制。

## V0.1.3 复验 · 2026-12-31

search.py 更新长行裁剪与正则子进程回执。workspace 和 full 搜索权限测试通过。工作树及离线包各 168 项通过。
