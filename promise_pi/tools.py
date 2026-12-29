"""Create coding tools bound to one workspace."""

import locale
import os
import stat
import subprocess
from difflib import unified_diff
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from langchain_core.tools import BaseTool, ToolException, tool

from . import _search

DEFAULT_COMMAND_TIMEOUT = 30
MAX_OUTPUT = 8_000
MAX_EDIT_BYTES = 1_000_000


def create_tools(workspace: Path, *, command_timeout: int = DEFAULT_COMMAND_TIMEOUT) -> list[BaseTool]:
    """将文件操作和命令执行绑定到一个工作区。"""
    if command_timeout < 1:
        raise ValueError("命令超时必须大于 0")
    root = workspace.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("工作区必须是目录")

    def workspace_path(path: str) -> Path:
        resolved = (root / path).resolve()
        if not resolved.is_relative_to(root):
            raise ToolException("路径必须位于工作区内")
        if any(
            part.lower() in {".git", ".env"} or part.lower().startswith(".env.")
            for part in resolved.relative_to(root).parts
        ):
            raise ToolException("该路径不对文件工具开放")
        return resolved

    @tool
    def list_dir(path: str = ".") -> str:
        """List up to 200 entries inside the workspace directory."""
        items = list(islice(workspace_path(path).iterdir(), 201))
        names = [item.name + ("/" if item.is_dir() else "") for item in sorted(items[:200])]
        if len(items) > 200:
            names.append("…")
        return "\n".join(names) or "(empty directory)"

    @tool
    def read(path: str, start_line: int = 1, line_count: int = 120) -> str:
        """Read UTF-8 text with line numbers. Use a 1-based start line and 1–200 lines."""
        if start_line < 1 or not 1 <= line_count <= 200:
            raise ToolException("start_line 必须至少为 1，line_count 必须在 1 到 200 之间")
        with workspace_path(path).open(encoding="utf-8-sig") as stream:
            lines = islice(stream, start_line - 1, start_line - 1 + line_count)
            selected = "".join(f"{number}: {line}" for number, line in enumerate(lines, start_line))
        return _limit_output(selected) or "(no lines in the requested range)"

    @tool
    def write(path: str, content: str) -> str:
        """Create a new UTF-8 text file. Use edit to change an existing file."""
        target = workspace_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content.encode("utf-8"))
        return f"Created {target.relative_to(root).as_posix()}"

    @tool
    def edit(path: str, old_text: str, new_text: str) -> str:
        """Replace one unique exact text match in an existing UTF-8 file and return a diff."""
        if not old_text or old_text == new_text:
            raise ToolException("old_text 必须非空且与 new_text 不同")
        target = workspace_path(path)
        with target.open("rb") as stream:
            original = stream.read(MAX_EDIT_BYTES + 1)
        if len(original) > MAX_EDIT_BYTES:
            raise ToolException("文件大小超过 edit 的限制")
        content = original.decode("utf-8-sig")
        old_text = old_text.replace("\r\n", "\n")
        new_text = new_text.replace("\r\n", "\n")
        # 原文件只使用 CRLF 时，让两段输入沿用原文件换行。
        if "\r\n" in content and "\n" not in content.replace("\r\n", ""):
            old_text = old_text.replace("\n", "\r\n")
            new_text = new_text.replace("\n", "\r\n")
        first = content.find(old_text)
        if first == -1 or content.find(old_text, first + 1) != -1:
            raise ToolException("old_text 必须在文件中恰好匹配一次")
        updated = content[:first] + new_text + content[first + len(old_text):]
        label = target.relative_to(root).as_posix()
        diff = "\n".join(
            unified_diff(content.splitlines(), updated.splitlines(), f"a/{label}", f"b/{label}", lineterm="")
        )
        encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
        _replace_file(target, original, updated.encode(encoding))
        return _limit_output(diff) if diff else f"Updated {label}"

    @tool
    def glob(pattern: str) -> str:
        """Find workspace files matching a glob such as '**/*.py' with scan limits."""
        try:
            return _limit_output(_search.find_paths(root, pattern, _search.ScanBudget()))
        except _search.SearchError as exc:
            raise ToolException(str(exc)) from exc

    @tool
    def grep(pattern: str, path: str = ".", regex: bool = False) -> str:
        """Search for literal text by default. Set regex=True for a regular expression.

        Returns matching path:line: text and marks a partial search when limits are reached.
        """
        budget = _search.ScanBudget()
        target = workspace_path(path)
        try:
            return _limit_output(_search.find_matches(root, target, pattern, regex, budget))
        except _search.SearchError as exc:
            raise ToolException(str(exc)) from exc

    @tool
    def shell(command: str) -> str:
        """Run one local project command in the workspace and return its exit code and output."""
        if not command.strip():
            raise ToolException("命令不能为空")

        # 子进程只接收运行工具所需的环境变量，模型服务密钥留在 Promise 进程里。
        env = {
            key: value for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "PATH", "PATHEXT",
                               "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL"}
        }
        env["PYTHONIOENCODING"] = "utf-8"
        if os.name == "nt":
            # /d 关闭 AutoRun，/s /c 让 cmd 执行引号包住的命令并退出。
            executable = str(Path(os.environ["SystemRoot"]) / "System32" / "cmd.exe")
            argv = f'"{executable}" /d /s /c "{command}"'
        else:
            executable = None
            argv = ["/bin/sh", "-c", command]

        try:
            result = subprocess.run(
                argv, executable=executable, cwd=root, env=env, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=command_timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise ToolException(f"命令超时（{command_timeout} 秒）") from exc
        try:
            output = result.stdout.decode("utf-8")
        except UnicodeDecodeError:
            output = result.stdout.decode(locale.getpreferredencoding(False), errors="replace")
        report = f"Exit code: {result.returncode}\n{_limit_output(output.strip())}"
        if result.returncode:
            raise ToolException(report)
        return report

    return [list_dir, glob, grep, read, write, edit, shell]


def _replace_file(target: Path, original: bytes, updated: bytes) -> None:
    mode = stat.S_IMODE(target.stat().st_mode)
    with NamedTemporaryFile(dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(updated)
            stream.close()
            # 文件被其他进程修改时取消替换。
            if target.read_bytes() != original:
                raise ToolException("文件在修改前发生变化，请重新读取")
            temp.chmod(mode)
            os.replace(temp, target)
        finally:
            temp.unlink(missing_ok=True)


def _limit_output(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return text[:MAX_OUTPUT // 2] + "\n… output truncated …\n" + text[-MAX_OUTPUT // 2:]
