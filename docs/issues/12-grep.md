# 12 · 长行裁剪丢失命中内容和截断标记

[问题索引](README.md) · Component 03 · 已修复

## 已知情况

V0.1.2 基线审查发现。只展示前 500 字符会隐藏行尾匹配。

## 仓库核对

search.py 按首次命中位置裁剪，正则子进程回传截断状态，独立统计扫描是否完成。

## 建议复验

运行 tests/component_03_tools/test_baseline_fixes.py，重点检查 test_long_match、test_split_marker_and_independent_limits。

## 验证记录

| 日期 | 版本与环境 | 用例 | 结果与证据 |
| --- | --- | --- | --- |
| 2026-12-31 | V0.1.3 Windows Python 3.12 | 工具与集成回归 | 工作树 168 项通过 |
