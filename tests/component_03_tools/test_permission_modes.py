"""Offline tests for the file permission modes and their CLI selection."""

import os
import sys

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import ToolException

from promise_pi.clients.cli import app as cli
from promise_pi.component_03_tools import create_tools


@pytest.fixture
def project(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"original")
    return workspace, outside


def test_workspace_mode_rejects_outside_targets(project):
    workspace, outside = project
    tools = {tool.name: tool for tool in create_tools(workspace)}

    attempts = [
        ("list_dir", {"path": ".."}),
        ("read", {"path": str(outside)}),
        ("write", {"path": "../new.txt", "content": "new file"}),
        ("edit", {"path": "../outside.txt", "old_text": "original", "new_text": "updated"}),
    ]
    for name, args in attempts:
        with pytest.raises(ToolException, match="路径必须位于工作区内"):
            tools[name].invoke(args)
    assert outside.read_bytes() == b"original"
    assert not (outside.parent / "new.txt").exists()


def test_workspace_rejects_symlink_to_outside_directory(project):
    workspace, outside = project
    link = workspace / "linked"
    try:
        link.symlink_to(outside.parent, target_is_directory=True)
    except OSError as exc:
        if os.name == "nt" and getattr(exc, "winerror", None) == 1314:
            pytest.skip("Windows symlink privilege is unavailable")
        raise
    tools = {tool.name: tool for tool in create_tools(workspace)}

    attempts = [
        ("list_dir", {"path": "linked"}),
        ("read", {"path": "linked/outside.txt"}),
        ("write", {"path": "linked/new.txt", "content": "new file"}),
        ("edit", {"path": "linked/outside.txt", "old_text": "original", "new_text": "updated"}),
    ]
    for name, args in attempts:
        with pytest.raises(ToolException, match="路径必须位于工作区内"):
            tools[name].invoke(args)
    assert outside.read_bytes() == b"original"
    assert not (outside.parent / "new.txt").exists()


def test_full_mode_lists_reads_creates_and_edits_outside_workspace(project):
    workspace, outside = project
    tools = {tool.name: tool for tool in create_tools(workspace, permission_mode="full")}

    assert "outside.txt" in tools["list_dir"].invoke({"path": ".."}).splitlines()
    assert tools["read"].invoke({"path": str(outside)}) == "1: original"
    tools["edit"].invoke({"path": "../outside.txt", "old_text": "original", "new_text": "updated"})
    tools["write"].invoke({"path": "../new.txt", "content": "new file"})
    assert outside.read_bytes() == b"updated"
    assert (outside.parent / "new.txt").read_bytes() == b"new file"


@pytest.mark.parametrize("relative_path", [".env", ".env.local", ".git/config"])
def test_workspace_protected_paths_respect_permission_mode(project, relative_path):
    workspace, _ = project
    target = workspace / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"fixture")
    restricted = {tool.name: tool for tool in create_tools(workspace, permission_mode="workspace")}
    full = {tool.name: tool for tool in create_tools(workspace, permission_mode="full")}

    with pytest.raises(ToolException, match="该路径不对文件工具开放"):
        restricted["read"].invoke({"path": relative_path})
    assert full["read"].invoke({"path": relative_path}) == "1: fixture"


def test_invalid_permission_mode_is_rejected(project):
    workspace, _ = project
    with pytest.raises(ValueError, match="权限模式"):
        create_tools(workspace, permission_mode="typo")


@pytest.mark.parametrize(("flags", "status"), [([], "error"), (["--permission-mode", "full"], "success")])
def test_cli_binds_the_selected_mode(monkeypatch, project, flags, status):
    workspace, outside = project
    receipts = []
    prompts = []

    class FakeModel:
        def __init__(self, **kwargs):
            pass

        def bind_tools(self, tools):
            return self

        def invoke(self, messages):
            prompts.append(messages[0].content)
            if isinstance(messages[-1], ToolMessage):
                receipts.append(messages[-1])
                return AIMessage(content="Done")
            return AIMessage(content="", tool_calls=[{
                "name": "read", "args": {"path": str(outside)}, "id": "read-outside",
            }])

    monkeypatch.setattr("promise_pi.component_02_model.model.ChatOpenAI", FakeModel)
    monkeypatch.setattr("promise_pi.config.load_dotenv", lambda *_: None)
    monkeypatch.setenv("LLM_API_KEY", "offline-test")
    monkeypatch.setenv("LLM_MODEL", "offline-test")
    monkeypatch.setattr("builtins.input", lambda _: "/exit")
    monkeypatch.setattr(sys, "argv", ["promise_pi", "--cwd", str(workspace), *flags, f"请读取 {outside}"])

    assert cli.main() == 0
    assert [receipt.status for receipt in receipts] == [status]
    assert all("shell 以工作区为起始目录" in prompt for prompt in prompts)
    assert all("不受工作区或受保护路径限制" in prompt for prompt in prompts)
