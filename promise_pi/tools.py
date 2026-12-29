"""Create coding tools bound to one workspace."""

import locale
import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from difflib import unified_diff
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from langchain_core.tools import BaseTool, ToolException, tool

from . import _search
from .redaction import SecretRedactor

DEFAULT_COMMAND_TIMEOUT = 30
PERMISSION_MODES = ("workspace", "full")
MAX_OUTPUT = 8_000
MAX_EDIT_BYTES = 1_000_000


def create_tools(
    workspace: Path,
    *,
    command_timeout: int = DEFAULT_COMMAND_TIMEOUT,
    permission_mode: str = "workspace",
    redact: Callable[[str], str] | None = None,
) -> list[BaseTool]:
    """按所选权限模式创建文件工具，命令从工作区启动。"""
    if permission_mode not in PERMISSION_MODES:
        raise ValueError("权限模式必须为 workspace 或 full")
    if command_timeout < 1:
        raise ValueError("命令超时必须大于 0")
    root = workspace.resolve(strict=True)
    if not root.is_dir():
        raise ValueError("工作区必须是目录")
    redact = redact if redact is not None else SecretRedactor().text
    bash = _find_bash()
    if bash:
        shell_name = "Git Bash" if os.name == "nt" else "Bash"
    else:
        shell_name = "cmd.exe" if os.name == "nt" else "/bin/sh"

    def file_path(path: str, *, workspace_only: bool = False) -> Path:
        candidate = root / path
        if permission_mode == "full" and not workspace_only:
            return candidate.resolve()

        scope_path = candidate.relative_to(root) if candidate.is_relative_to(root) else candidate
        if _is_protected(scope_path) or (
            os.name == "nt" and (
                candidate.is_reserved() or any(":" in part for part in candidate.parts[1:])
            )
        ):
            raise ToolException("该路径不对文件工具开放")
        try:
            resolved = candidate.resolve()
        except (OSError, RuntimeError, ValueError) as exc:
            raise ToolException("无法解析路径") from exc
        if not resolved.is_relative_to(root):
            raise ToolException("路径必须位于工作区内")
        if _is_protected(resolved.relative_to(root)):
            raise ToolException("该路径不对文件工具开放")
        return resolved

    def path_label(target: Path) -> str:
        return target.relative_to(root).as_posix() if target.is_relative_to(root) else target.as_posix()

    @tool
    def list_dir(path: str = ".") -> str:
        """List up to 200 entries in a directory."""
        items = list(islice(file_path(path).iterdir(), 201))
        names = [item.name + ("/" if item.is_dir() else "") for item in sorted(items[:200])]
        if len(items) > 200:
            names.append("…")
        return redact("\n".join(names)) or "(empty directory)"

    @tool
    def read(path: str, start_line: int = 1, line_count: int = 120) -> str:
        """Read UTF-8 text with line numbers. Use a 1-based start line and 1–200 lines."""
        if start_line < 1 or not 1 <= line_count <= 200:
            raise ToolException("start_line 必须至少为 1，line_count 必须在 1 到 200 之间")
        with file_path(path).open(encoding="utf-8-sig") as stream:
            lines = islice(stream, start_line - 1, start_line - 1 + line_count)
            selected = "".join(f"{number}: {line}" for number, line in enumerate(lines, start_line))
        return _limit_output(redact(selected)) or "(no lines in the requested range)"

    @tool
    def write(path: str, content: str) -> str:
        """Create a new UTF-8 text file. Use edit to change an existing file."""
        target = file_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content.encode("utf-8"))
        return redact(f"Created {path_label(target)}")

    @tool
    def edit(path: str, old_text: str, new_text: str) -> str:
        """Replace one unique exact text match in an existing UTF-8 file and return a diff."""
        if not old_text or old_text == new_text:
            raise ToolException("old_text 必须非空且与 new_text 不同")
        target = file_path(path)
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
        label = path_label(target)
        diff = "\n".join(
            unified_diff(
                redact(content).splitlines(), redact(updated).splitlines(),
                f"a/{label}", f"b/{label}", lineterm="",
            )
        )
        encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
        _replace_file(target, original, updated.encode(encoding))
        return _limit_output(redact(diff)) if diff else f"Updated {redact(label)}"

    @tool
    def glob(pattern: str) -> str:
        """Find workspace files matching a glob such as '**/*.py' with scan limits."""
        try:
            return _limit_output(redact(_search.find_paths(root, pattern, _search.ScanBudget())))
        except _search.SearchError as exc:
            raise ToolException(str(exc)) from exc

    @tool
    def grep(pattern: str, path: str = ".", regex: bool = False) -> str:
        """Search the workspace for literal text by default. Set regex=True for a regular expression.

        Returns matching path:line: text and marks a partial search when limits are reached.
        """
        budget = _search.ScanBudget()
        target = file_path(path, workspace_only=True)
        try:
            return _limit_output(redact(_search.find_matches(root, target, pattern, regex, budget)))
        except _search.SearchError as exc:
            raise ToolException(str(exc)) from exc

    @tool(description=(
        f"Run a local project command in the workspace using {shell_name} syntax. "
        "Return the exit code and command output. The workspace is the starting directory. "
        "Commands execute with the current user’s filesystem permissions."
    ))
    def shell(command: str) -> str:
        if not command.strip():
            raise ToolException("命令不能为空")

        # 子进程只接收运行工具所需的环境变量，模型服务密钥留在 Promise 进程里。
        env = {
            key: value for key, value in os.environ.items()
            if key.upper() in {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "PATH", "PATHEXT",
                               "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL"}
        }
        env["PYTHONIOENCODING"] = "utf-8"
        if bash:
            executable = None
            argv = [bash, "--noprofile", "--norc", "-c", command]
        elif os.name == "nt":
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
        except subprocess.TimeoutExpired:
            raise ToolException(f"命令超时（{command_timeout} 秒）") from None
        except OSError as exc:
            raise ToolException(f"无法启动 {shell_name}：{exc}") from exc
        try:
            output = result.stdout.decode("utf-8")
        except UnicodeDecodeError:
            output = result.stdout.decode(locale.getpreferredencoding(False), errors="replace")
        report = f"Exit code: {result.returncode}\n{_limit_output(redact(output).strip())}"
        if result.returncode:
            raise ToolException(report)
        return report

    return [list_dir, glob, grep, read, write, edit, shell]


def _find_bash() -> str | None:
    if os.name != "nt":
        return shutil.which("bash")

    # Git for Windows supplies Bash and its utilities. The Windows bash.exe
    # on PATH can instead be a WSL launcher, which uses a different filesystem view.
    git_roots = [
        Path(os.environ[key]) / "Git"
        for key in ("ProgramFiles", "ProgramFiles(x86)")
        if os.environ.get(key)
    ]
    if local_app_data := os.environ.get("LOCALAPPDATA"):
        git_roots.append(Path(local_app_data) / "Programs" / "Git")
    if git := shutil.which("git.exe"):
        # git.exe 常位于 Git/cmd、Git/bin 或 Git/mingw64/bin。
        git_roots.extend(Path(git).resolve().parents[:3])
    for git_root in dict.fromkeys(git_roots):
        for relative_path in ("bin/bash.exe", "usr/bin/bash.exe"):
            candidate = git_root / relative_path
            if candidate.is_file():
                return str(candidate)
    return None


def _is_protected(path: Path) -> bool:
    return any(
        part.lower() in {".git", ".env"} or part.lower().startswith(".env.")
        for part in path.parts
    )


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
