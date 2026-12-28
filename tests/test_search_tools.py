"""grep / glob 工具的 TDD 测试。"""

import pytest
from langchain_core.tools import ToolException

from promise_pi.tools import create_tools


def _write(root, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _tools(root) -> dict:
    return {tool.name: tool for tool in create_tools(root)}


def test_glob_finds_files_and_skips_ignored_directories(tmp_path):
    _write(tmp_path, "src/app.py", "app\n")
    _write(tmp_path, "src/sub/util.py", "util\n")
    _write(tmp_path, "tests/test_app.py", "test\n")
    _write(tmp_path, "docs/readme.md", "readme\n")
    _write(tmp_path, ".git/config", "secret\n")
    _write(tmp_path, ".env", "API_KEY=secret\n")
    _write(tmp_path, ".env.d/secret.py", "secret\n")
    _write(tmp_path, "node_modules/pkg/index.js", "js\n")
    _write(tmp_path, ".venv/lib/x.py", "venv\n")

    tools = _tools(tmp_path)

    assert tools["glob"].invoke({"pattern": "**/*.py"}) == (
        "src/app.py\nsrc/sub/util.py\ntests/test_app.py"
    )
    assert tools["glob"].invoke({"pattern": "src/*.py"}) == "src/app.py"


def test_glob_normalizes_windows_separators(tmp_path):
    _write(tmp_path, "src/app.py", "app\n")

    assert _tools(tmp_path)["glob"].invoke({"pattern": "src\\*.py"}) == "src/app.py"


def test_glob_returns_no_files_marker(tmp_path):
    _write(tmp_path, "docs/readme.md", "readme\n")

    assert _tools(tmp_path)["glob"].invoke({"pattern": "**/*.py"}) == "(no files)"


def test_glob_blocks_patterns_outside_workspace(tmp_path):
    _write(tmp_path, "src/app.py", "app\n")
    tools = _tools(tmp_path)

    with pytest.raises(ToolException):
        tools["glob"].invoke({"pattern": "../outside.py"})
    with pytest.raises(ToolException):
        tools["glob"].invoke({"pattern": "/etc/*"})


def test_glob_limits_number_of_results(tmp_path):
    for index in range(205):
        _write(tmp_path, f"files/file_{index:03d}.py", "x\n")

    result = _tools(tmp_path)["glob"].invoke({"pattern": "files/*.py"})
    lines = result.splitlines()

    assert sum(line.endswith(".py") for line in lines) == 200
    assert "truncated" in lines[-1]


def test_grep_returns_path_line_number_and_text(tmp_path):
    _write(tmp_path, "src/app.py", "def greet():\n    return 'hi'\n")
    _write(tmp_path, "src/util.py", "def greet():\n")
    _write(tmp_path, "tests/test_app.py", "assert greet() == 'hi'\n")

    result = _tools(tmp_path)["grep"].invoke({"pattern": "greet"})

    assert result == (
        "src/app.py:1:def greet():\n"
        "src/util.py:1:def greet():\n"
        "tests/test_app.py:1:assert greet() == 'hi'"
    )


def test_grep_can_search_single_file(tmp_path):
    _write(tmp_path, "src/app.py", "def greet():\n    pass\n")
    tools = _tools(tmp_path)

    assert tools["grep"].invoke({"pattern": "pass", "path": "src/app.py"}) == (
        "src/app.py:2:    pass"
    )


def test_grep_rejects_invalid_regex_and_path_outside_workspace(tmp_path):
    _write(tmp_path, "src/app.py", "pass\n")
    tools = _tools(tmp_path)

    with pytest.raises(ToolException):
        tools["grep"].invoke({"pattern": "["})
    with pytest.raises(ToolException):
        tools["grep"].invoke({"pattern": "pass", "path": ".."})
    with pytest.raises(ToolException):
        tools["grep"].invoke({"pattern": "pass", "path": ".env"})


def test_grep_skips_protected_and_ignored_files(tmp_path):
    _write(tmp_path, ".git/config", "secret\n")
    _write(tmp_path, ".env", "SECRET=secret\n")
    _write(tmp_path, ".env.local", "SECRET=secret\n")
    _write(tmp_path, ".env.d/secret.txt", "secret\n")
    _write(tmp_path, "node_modules/pkg/index.js", "secret\n")
    _write(tmp_path, ".venv/lib/x.py", "secret\n")
    _write(tmp_path, "src/ok.txt", "secret\n")
    (tmp_path / "binary.bin").write_bytes(b"\x00secret\x00")

    result = _tools(tmp_path)["grep"].invoke({"pattern": "secret"})

    assert result == "src/ok.txt:1:secret"


def test_grep_limits_number_of_matches(tmp_path):
    _write(tmp_path, "src/many.txt", "match\n" * 105)

    result = _tools(tmp_path)["grep"].invoke({"pattern": "match"})
    lines = result.splitlines()

    assert len(lines) == 101
    assert lines[-1].startswith("…") and "truncated" in lines[-1]


def test_grep_returns_no_matches_marker(tmp_path):
    _write(tmp_path, "src/app.py", "pass\n")

    assert _tools(tmp_path)["grep"].invoke({"pattern": "missing"}) == "(no matches)"
