"""对外事件的字段白名单。原始参数和回执仅在内部流转。"""

import re

from ..utils.redaction import REDACTED

_FIELDS = {
    "list_dir": ("path",), "glob": ("pattern",), "grep": ("pattern", "path", "regex"),
    "read": ("path", "start_line", "line_count"), "write": ("path",), "edit": ("path",),
    "shell": ("command",),
}
_STATS = {
    "list_dir": ("entry_count",), "glob": ("file_count",), "grep": ("match_count",),
    "read": ("start_line", "end_line", "lines_read"), "write": ("lines_written",),
    "edit": ("added_lines", "removed_lines", "final_newline"), "shell": ("exit_code", "timed_out", "passed", "failed", "skipped"),
}
_ERRORS = {
    "FileNotFoundError": "找不到文件或目录", "FileExistsError": "目标文件已存在",
    "PermissionError": "没有访问权限", "IsADirectoryError": "目标是目录",
    "NotADirectoryError": "目标不是目录", "UnicodeDecodeError": "文件不是有效的 UTF-8 文本",
    "ValidationError": "工具参数无效", "KeyError": "未知工具",
    "AssertionError": "断言失败", "SyntaxError": "语法错误", "ModuleNotFoundError": "找不到模块",
    "ToolException": "参数或操作不符合工具限制",
}
_CONTROL = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f\u2028-\u202e\u2066-\u2069\ud800-\udfff]")
_SENSITIVE = re.compile(
    r"(?i)password|passwd|secret|token|authorization|bearer\s|(?:api|private|access)[_-]?key"
    r"|credentials?|://[^/\s]+@|\bsk-[\w-]{12,}|-----BEGIN .*KEY"
)
# 仅展开常见的简单开发命令。脚本、管道、重定向和未知命令不回显参数。
_COMMAND = re.compile(
    r"(?:git (?:status|diff|log|show|ls-files|branch)|(?:python3? -m )?(?:pytest|unittest)"
    r"|python3? [\w./\\-]+\.py|(?:npm|pnpm|yarn) (?:test|run build)|ls|dir|pwd|rg|cat|type)"
    r"(?: [\w./\\*-]+)*", re.I,
)


# 仅保留已知程序/操作的名称。复杂命令的其他片段不进入事件。
_PYTHON = r"(?:\.venv[/\\](?:Scripts|bin)[/\\])?python3?(?:\.exe)?"
_PIP = rf"(?:{_PYTHON} -m )?pip3?(?:\.exe)? (?:install|list|show|freeze|check|download|wheel)"
_SETUP = re.compile(
    rf"(?:{_PIP}|{_PYTHON} -m (?:venv|pytest|unittest)|{_PYTHON} --version)"
    r"(?: [\w./\\*-]+(?:==[\w.-]+)?)*", re.I,
)
_OPERATION = re.compile(
    rf"(?:{_PIP}|{_PYTHON} -m (?:pytest|venv|unittest)|{_PYTHON}(?: -[cm])?"
    r"|git(?: (?:status|diff|log|show|ls-files|branch|clone|fetch|pull))?"
    r"|(?:npm|pnpm|yarn)(?: (?:install|test|run build|ci))?"
    r"|pytest|rg|ls|dir|pwd|cat|type|find|where|curl|bash|powershell|pwsh|cmd|echo|cd)"
    r"(?=$|[\s;&|<>])", re.I,
)


def _command_label(value, redact):
    value = value.strip(" ")
    if (not _SENSITIVE.search(value) and redact(value) == value
            and (_COMMAND.fullmatch(value) or _SETUP.fullmatch(value))):
        return value
    match = _OPERATION.match(value)
    return (match[0] + " " if match else "") + "[命令参数已隐藏]"


def clean(value, redact):
    text = redact(value).replace("\r\n", "\n").expandtabs(4)
    return redact(_CONTROL.sub("", text))


def label(value, redact, limit=160):
    text = clean(value, redact).replace("\n", " ")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def tool_info(call, redact):
    name = call.name if call.name in _FIELDS else "unknown"
    args = {}
    for key in _FIELDS.get(name, ()):
        value = call.args.get(key)
        if key == "path" and name in ("list_dir", "grep") and value is None:
            value = "."
        if key in ("start_line", "line_count", "regex"):
            if type(value) in (bool, int):
                args[key] = value
        elif isinstance(value, str):
            if key == "command":
                value = _command_label(value, redact)
            elif key == "pattern" and _SENSITIVE.search(value):
                value = REDACTED
            args[key] = label(value, redact)
    return {"tool": name, "call_id": label(call.call_id, redact), "arguments": args}


def tool_result(name, stats, failed, redact):
    keys = (*_STATS.get(name, ()), "incomplete", "truncated")
    result = {key: stats[key] for key in keys if type(stats.get(key)) in (int, bool)}
    if failed:
        if result.get("timed_out"):
            reason = "命令执行超时"
        elif "exit_code" in result:
            reason = _ERRORS.get(stats.get("error_kind"), "命令执行失败")
        else:
            reason = _ERRORS.get(stats.get("error_kind"), "工具执行失败")
        result["error"] = reason
    elif name == "edit" and isinstance(stats.get("diff_preview"), str):
        lines = clean(stats["diff_preview"], redact).splitlines()
        preview = []
        for line in lines[:12]:
            if _SENSITIVE.search(line):
                line = line[:1] + REDACTED
            if len(line) > 160:
                result["truncated"] = True
                line = line[:159] + "…"
            preview.append(line)
        result["diff_preview"] = "\n".join(preview)
        if len(lines) > len(preview):
            result["truncated"] = True
    return result
