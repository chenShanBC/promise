# 14 · 长行和命令输出占用过多内存

[问题索引](README.md) · Component 03 · 已修复

## 已知情况

V0.1.2 基线审查发现。read 的行数限制与 Shell 的最终输出限制都不能限制中间缓冲。

## 仓库核对

files.py 和 shell.py 使用有界头尾缓冲，超长单行用提示代替。

## 建议复验

运行 tests/component_03_tools/test_baseline_fixes.py，重点检查 test_huge_line、test_shell_bounded_capture。1/8 MiB 顺序测试中 read 的 tracemalloc 峰值为 1035/279 KiB，Shell 为 169/72 KiB。持续输出约 1.02 秒超时。此数据仅计 Python 分配。

## 验证记录

| 日期 | 版本与环境 | 用例 | 结果与证据 |
| --- | --- | --- | --- |
| 2026-12-31 | V0.1.3 Windows Python 3.12 | 工具与集成回归 | 工作树 168 项通过 |
