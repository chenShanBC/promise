"""Exercise the command tool with and without Bash."""

import os
import subprocess
from types import SimpleNamespace

import pytest
from langchain_core.tools import ToolException

from promise_pi.component_03_tools import create_tools, shell as tools


def _shell(workspace):
    return next(tool for tool in create_tools(workspace) if tool.name == "shell")


def test_shell_runs_bash_in_workspace(tmp_path):
    if tools._find_bash() is None:
        pytest.skip("Bash is not installed")
    workspace = tmp_path / "workspace with spaces"
    workspace.mkdir()
    (workspace / "\u6d4b\u8bd5 note.txt").write_text("fixture", encoding="utf-8")
    shell = _shell(workspace)

    assert "Bash syntax" in shell.description
    output = shell.invoke({"command": (
        '[[ -n "$BASH_VERSION" && -f "\u6d4b\u8bd5 note.txt" ]] || exit 1\n'
        'cat -- "\u6d4b\u8bd5 note.txt"'
    )})
    assert output == "Exit code: 0\nfixture"


def test_shell_describes_and_uses_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_find_bash", lambda: None)
    shell = _shell(tmp_path)

    assert ("cmd.exe" if os.name == "nt" else "/bin/sh") in shell.description
    assert shell.invoke({"command": "echo fallback"}) == "Exit code: 0\nfallback"


@pytest.mark.parametrize("layout", ["local-app-data", "mingw-path"])
def test_find_bash_checks_per_user_and_nested_git_installations(tmp_path, monkeypatch, layout):
    env = {}
    git = None
    if layout == "local-app-data":
        env["LOCALAPPDATA"] = str(tmp_path)
        bash = tmp_path / "Programs" / "Git" / "usr" / "bin" / "bash.exe"
    else:
        root = tmp_path / "Git"
        git = root / "mingw64" / "bin" / "git.exe"
        git.parent.mkdir(parents=True)
        git.touch()
        bash = root / "bin" / "bash.exe"
    bash.parent.mkdir(parents=True)
    bash.touch()
    monkeypatch.setattr(tools, "os", SimpleNamespace(name="nt", environ=env))
    monkeypatch.setattr(tools.shutil, "which", lambda name: str(git) if git and name == "git.exe" else None)

    assert tools._find_bash() == str(bash)


def test_workspace_shell_can_read_outside_its_starting_directory(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (tmp_path / "outside.txt").write_text("outside fixture", encoding="utf-8")
    monkeypatch.setattr(tools, "_find_bash", lambda: None)

    command = r"type ..\outside.txt" if os.name == "nt" else "cat ../outside.txt"
    assert _shell(workspace).invoke({"command": command}) == "Exit code: 0\noutside fixture"


@pytest.mark.parametrize("fallback", [False, True])
def test_shell_does_not_inherit_secret_environment_variables(tmp_path, monkeypatch, fallback):
    for name in ("LLM_API_KEY", "GITHUB_TOKEN", "UNLISTED_TEST_VARIABLE"):
        monkeypatch.setenv(name, "dummy-value")
    if fallback:
        monkeypatch.setattr(tools, "_find_bash", lambda: None)
    elif tools._find_bash() is None:
        pytest.skip("Bash is not installed")

    if fallback and os.name == "nt":
        command = ("if not defined LLM_API_KEY if not defined GITHUB_TOKEN "
                   "if not defined UNLISTED_TEST_VARIABLE echo filtered")
    else:
        command = ('[ -z "${LLM_API_KEY+x}${GITHUB_TOKEN+x}${UNLISTED_TEST_VARIABLE+x}" ] '
                   '&& printf "%s\\n" filtered')
    assert _shell(tmp_path).invoke({"command": command}) == "Exit code: 0\nfiltered"


def test_shell_timeout_with_running_bash_command(tmp_path):
    if tools._find_bash() is None:
        pytest.skip("Bash is not installed")
    shell = next(tool for tool in create_tools(tmp_path, command_timeout=1) if tool.name == "shell")
    with pytest.raises(ToolException, match="命令超时（1 秒）"):
        # The short-lived child holds no captured output handles or test files.
        shell.invoke({"command": "sleep 2 >/dev/null 2>&1"})


def test_shell_reports_configured_timeout(tmp_path, monkeypatch):
    def expire(argv, *, timeout, **kwargs):
        assert timeout == 2
        raise subprocess.TimeoutExpired(argv, timeout, output=b"incomplete output")

    monkeypatch.setattr(tools.subprocess, "run", expire)
    shell = next(tool for tool in create_tools(tmp_path, command_timeout=2) if tool.name == "shell")
    with pytest.raises(ToolException, match="命令超时（2 秒）"):
        shell.invoke({"command": "echo fixture"})
