# 11 · 无变化的编辑返回成功，末尾换行缺少预览

[问题索引](README.md) · Component 03 · 已修复

## 已知情况

V0.1.2 基线审查发现。CRLF 标准化后新旧内容相同仍会替换文件，splitlines 还丢失末尾换行信息。

## 仓库核对

files.py 替换前比较编码后的字节，单独生成末尾换行说明及事件。

## 建议复验

运行 tests/component_03_tools/test_baseline_fixes.py，重点检查 test_edit_end，检查修改时间、BOM 和 CRLF。

## 验证记录

| 日期 | 版本与环境 | 用例 | 结果与证据 |
| --- | --- | --- | --- |
| 2026-12-31 | V0.1.3 Windows Python 3.12 | 工具与集成回归 | 工作树 168 项通过 |
