"""从目标工作区执行命令。"""

import locale
import os
import re
import shutil
import subprocess
from pathlib import Path

from langchain_core.tools import ToolException, tool

from .files import _limit_output


class ShellFailure(ToolException):
    def __init__(self, message, **stats):
        super().__init__(message)
        self.stats = stats


def shell_tool(root: Path, command_timeout: int, redact):
    bash = _find_bash()
    if bash:
        shell_name = "Git Bash" if os.name == "nt" else "Bash"
    else:
        shell_name = "cmd.exe" if os.name == "nt" else "/bin/sh"

    @tool(response_format="content_and_artifact", description=(
        f"Run a local project command in the workspace using {shell_name} syntax. "
        "Return the exit code and command output. The workspace is the starting directory. "
        "Commands execute with the current user’s filesystem permissions."
    ))
    def shell(command: str) -> tuple[str, dict]:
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
            raise ShellFailure(f"命令超时（{command_timeout} 秒）", timed_out=True) from None
        except OSError as exc:
            raise ToolException(f"无法启动 {shell_name}：{exc}") from exc
        try:
            output = result.stdout.decode("utf-8")
        except UnicodeDecodeError:
            output = result.stdout.decode(locale.getpreferredencoding(False), errors="replace")
        report = f"Exit code: {result.returncode}\n{_limit_output(redact(output).strip())}"
        stats = {"exit_code": result.returncode, "timed_out": False}
        # 只抽取常见测试计数与固定错误类别，不将子进程日志传给客户端。
        for count, kind in re.findall(r"\b(\d{1,7}) (passed|failed|skipped)\b", output[-1000:]):
            stats[kind] = int(count)
        if result.returncode:
            for error in ("AssertionError", "SyntaxError", "ModuleNotFoundError", "FileNotFoundError"):
                if error in output:
                    stats["error_kind"] = error
                    break
            raise ShellFailure(report, **stats)
        return report, stats

    return shell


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
