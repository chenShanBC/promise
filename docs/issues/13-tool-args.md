# 13 · 工具忽略未知参数

[问题索引](README.md) · Component 03 · 已修复

## 已知情况

V0.1.2 基线审查发现。把 start_line 拼成 start_lien 后 read 从首行读取。

## 仓库核对

registry.py 对七个工具启用 extra=forbid，隐藏校验错误中的原始输入，错误回执可供模型修正。

## 建议复验

运行 tests/component_03_tools/test_baseline_fixes.py，重点检查 test_extra_field、test_legacy_runtime_and_recovery。

## 验证记录

| 日期 | 版本与环境 | 用例 | 结果与证据 |
| --- | --- | --- | --- |
| 2026-12-31 | V0.1.3 Windows Python 3.12 | 工具与集成回归 | 工作树 168 项通过 |
