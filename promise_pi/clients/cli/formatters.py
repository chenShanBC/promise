"""只使用事件中的安全字段，不解析模型回执。"""

_NAMES = {"list_dir": "List", "glob": "Glob", "grep": "Grep", "read": "Read",
          "write": "Create", "edit": "Edit", "shell": "Shell"}


def elapsed(ms):
    return f"{ms}ms" if ms < 1000 else f"{ms / 1000:.1f}s"


def _target(name, args, result):
    target = args.get("path", "")
    if name == "shell":
        target = args.get("command", "[命令已隐藏]")
    elif name == "glob":
        target = args.get("pattern", "")
    elif name == "grep":
        target = f'"{args.get("pattern", "")}" in {target}'
    elif name == "read" and result and result.get("lines_read"):
        target += f':{result["start_line"]}-{result["end_line"]}'
    return target


def tool_title(name, args, result=None):
    """逐行记录用的定宽标题：Read   src/main.py:5-28"""
    return f'{_NAMES.get(name, "Tool"):<6} {_target(name, args, result)}'.rstrip()


def tool_call(name, args, result=None):
    """交互样式用的紧凑调用：Read(src/main.py:5-28)"""
    label = _NAMES.get(name, "Tool")
    target = _target(name, args, result)
    return f"{label}({target})" if target else label


def tool_summary(result):
    parts = []
    for key, unit in (("entry_count", "entries"), ("file_count", "files"),
                      ("match_count", "matches"), ("lines_written", "lines")):
        if key in result:
            count = result[key]
            if count == 1:
                unit = {"entries": "entry", "files": "file", "matches": "match", "lines": "line"}[unit]
            parts.append(f"{count} {unit}")
    if result.get("lines_read") == 0:
        parts.append("0 lines")
    if "final_newline" in result:
        parts.append("添加文件末尾换行" if result["final_newline"] else "删除文件末尾换行")
    if result.get("added_lines") or result.get("removed_lines"):
        parts.append(f'+{result["added_lines"]} -{result["removed_lines"]}')
    if "exit_code" in result:
        parts.append(f'exit {result["exit_code"]}')
    for key in ("passed", "failed", "skipped"):
        if key in result:
            parts.append(f"{result[key]} {key}")
    if result.get("error"):
        parts.append(result["error"])
    if result.get("incomplete"):
        parts.append("结果不完整")
    if result.get("truncated"):
        parts.append("已截断")
    return parts
