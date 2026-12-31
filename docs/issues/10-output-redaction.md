# 10 · 局部读取和搜索暴露多行私钥

[问题索引](README.md) · Component 03 · 已修复

## 已知情况

V0.1.2 基线审查发现。只读第二行或搜索 PEM 中间行会返回模拟原文。

## 仓库核对

utils/redaction.py 的 KeyRegion 在选择范围和裁剪之前跟踪私钥标记，read、grep 与 Shell 复用。

## 建议复验

运行 tests/component_03_tools/test_baseline_fixes.py，重点检查 test_partial_key、test_split_marker_and_independent_limits、test_legacy_runtime_and_recovery。

## 验证记录

| 日期 | 版本与环境 | 用例 | 结果与证据 |
| --- | --- | --- | --- |
| 2026-12-31 | V0.1.3 Windows Python 3.12 | 工具与集成回归 | 工作树 168 项通过 |
