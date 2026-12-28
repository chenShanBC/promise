"""Create coding tools bound to one workspace."""

import fnmatch
import locale
import os
import re
import stat
import subprocess
from difflib import unified_diff
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from langchain_core.tools import BaseTool, ToolException, tool

DEFAULT_COMMAND_TIMEOUT = 30
MAX_OUTPUT = 8_000
MAX_EDIT_BYTES = 1_000_000
MAX_GLOB_RESULTS = 200
MAX_GREP_MATCHES = 100
MAX_GREP_FILE_BYTES = 1_000_000
MAX_GREP_LINE_CHARS = 500
IGNORED_DIRECTORIES = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})


def _is_ignored_directory(name: str) -> bool:
    return name.lower() in IGNORED_DIRECTORIES


def _is_protected_name(name: str) -> bool:
    lowered = name.lower()
    return lowered == ".env" or lowered.startswith(".env.")


def _is_protected_file(path: Path) -> bool:
    return _is_protected_name(path.name)


def _glob_matches(relative_parts: tuple[str, ...], pattern_parts: tuple[str, ...]) -> bool:
    """Match relative path segments, treating a full '**' segment as recursive."""
    if not pattern_parts:
        return not relative_parts
    if pattern_parts[0] == "**":
        return _glob_matches(relative_parts, pattern_parts[1:]) or (
            bool(relative_parts) and _glob_matches(relative_parts[1:], pattern_parts)
        )
    if not relative_parts:
        return False
    return fnmatch.fnmatchcase(relative_parts[0], pattern_parts[0]) and _glob_matches(
        relative_parts[1:], pattern_parts[1:]
    )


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
        """Find workspace files matching a glob pattern such as '**/*.py' or 'src/*.ts'."""
        normalized = pattern.replace("\\", "/").strip()
        if not normalized:
            raise ToolException("pattern 不能为空")
        if normalized.startswith("/") or Path(normalized).is_absolute():
            raise ToolException("pattern 必须是工作区内的相对路径")
        parts = tuple(part for part in normalized.split("/") if part not in ("", "."))
        if not parts:
            raise ToolException("pattern 不能为空")
        if ".." in parts:
            raise ToolException("pattern 不能包含 ..")

        results: list[str] = []
        truncated = False
        for current, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = sorted(
                name for name in dirnames
                if not _is_ignored_directory(name)
                and not _is_protected_name(name)
                and not (Path(current) / name).is_symlink()
            )
            for name in sorted(filenames):
                file_path = Path(current) / name
                if _is_protected_file(file_path) or file_path.is_symlink():
                    continue
                relative = file_path.relative_to(root)
                if not _glob_matches(relative.parts, parts):
                    continue
                if len(results) >= MAX_GLOB_RESULTS:
                    truncated = True
                    break
                results.append(relative.as_posix())
            if truncated:
                break

        if not results:
            return "(no files)"
        output = "\n".join(sorted(results))
        if truncated:
            output += f"\n… truncated (limited to {MAX_GLOB_RESULTS} files)"
        return _limit_output(output)

    @tool
    def grep(pattern: str, path: str = ".") -> str:
        """Search UTF-8 text files for a regular expression and return path:line: text."""
        try:
            compiled = re.compile(pattern)
        except re.error as exc:
            raise ToolException(f"无效的正则表达式：{exc}") from exc

        target = workspace_path(path)
        if target.is_file():
            files = [target]
        elif target.is_dir():
            files = []
            for current, dirnames, filenames in os.walk(target, followlinks=False):
                dirnames[:] = sorted(
                    name for name in dirnames
                    if not _is_ignored_directory(name)
                    and not _is_protected_name(name)
                    and not (Path(current) / name).is_symlink()
                )
                for name in filenames:
                    file_path = Path(current) / name
                    if _is_protected_file(file_path) or file_path.is_symlink():
                        continue
                    files.append(file_path)
            files.sort(key=lambda item: item.relative_to(root).as_posix())
        else:
            raise ToolException("路径不存在")

        matches: list[str] = []
        truncated = False
        for file_path in files:
            try:
                if file_path.stat().st_size > MAX_GREP_FILE_BYTES:
                    continue
                data = file_path.read_bytes()
            except OSError:
                continue
            if b"\x00" in data:
                continue
            text = data.decode("utf-8-sig", errors="replace")
            relative = file_path.relative_to(root).as_posix()
            for number, line in enumerate(text.splitlines(), 1):
                if not compiled.search(line):
                    continue
                if len(matches) >= MAX_GREP_MATCHES:
                    truncated = True
                    break
                clipped = (
                    line if len(line) <= MAX_GREP_LINE_CHARS
                    else line[:MAX_GREP_LINE_CHARS] + "…"
                )
                matches.append(f"{relative}:{number}:{clipped}")
            if truncated:
                break

        if not matches:
            return "(no matches)"
        output = "\n".join(matches)
        if truncated:
            output += f"\n… truncated (limited to {MAX_GREP_MATCHES} matches)"
        return _limit_output(output)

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
