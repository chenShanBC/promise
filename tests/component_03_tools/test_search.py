"""grep / glob 工具的 TDD 测试。"""

import pytest
from langchain_core.tools import ToolException

from promise_pi.component_03_tools import create_tools


def _write(root, rel: str, text: str) -> None:
    target = root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _tools(root, **options) -> dict:
    return {tool.name: tool for tool in create_tools(root, **options)}


@pytest.mark.parametrize("mode", ["workspace", "full"])
def test_default_search_skips_protected_paths_and_redacts_results(tmp_path, mode):
    _write(tmp_path, "private.py", "private")
    _write(tmp_path, ".env", "private")
    _write(tmp_path, ".git", "private")
    tools = _tools(tmp_path, permission_mode=mode, redact=lambda text: text.replace("private", "MASK"))
    assert tools["glob"].invoke({"pattern": "**/*"}) == "MASK.py"
    assert tools["grep"].invoke({"pattern": "private"}) == "MASK.py:1:MASK"


@pytest.mark.parametrize("absolute", [False, True])
def test_search_outside_workspace_requires_full_mode(tmp_path, absolute):
    workspace = tmp_path / "project"
    workspace.mkdir()
    _write(tmp_path, "other dir/src/app.py", "private")
    other = tmp_path / "other dir"
    path = str(other) if absolute else "../other dir"
    pattern = path + "/**/*.py"
    restricted = _tools(workspace)
    with pytest.raises(ToolException):
        restricted["glob"].invoke({"pattern": pattern})
    with pytest.raises(ToolException):
        restricted["grep"].invoke({"pattern": "private", "path": path})

    tools = _tools(workspace, permission_mode="full", redact=lambda text: text.replace("private", "MASK"))
    label = (other / "src/app.py").resolve().as_posix()
    assert tools["glob"].invoke({"pattern": "**/*.py"}) == "(no files)"
    assert tools["grep"].invoke({"pattern": "private"}) == "(no matches)"
    assert tools["glob"].invoke({"pattern": pattern}) == label
    assert tools["glob"].invoke({"pattern": label}) == label
    assert tools["grep"].invoke({"pattern": "private", "path": path}) == f"{label}:1:MASK"
    assert tools["grep"].invoke({"pattern": "^priv", "path": label, "regex": True}) == f"{label}:1:MASK"


def test_absolute_glob_spends_entry_budget_only_in_target(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search

    workspace = tmp_path / "project"
    workspace.mkdir()
    _write(tmp_path, "shared/app.py", "pass")
    target = tmp_path / "shared"
    tools = _tools(workspace, permission_mode="full")
    monkeypatch.setattr(search, "MAX_SCAN_ENTRIES", 1)
    assert tools["glob"].invoke({"pattern": str(target / "*.py")}) == (target / "app.py").resolve().as_posix()
    with pytest.raises(ToolException, match="通配符"):
        tools["glob"].invoke({"pattern": "**/../*.py"})


@pytest.mark.parametrize("path", [".env", ".git/config"])
def test_full_search_can_target_protected_paths_explicitly(tmp_path, path):
    _write(tmp_path, path, "fixture")
    restricted = _tools(tmp_path)
    assert restricted["glob"].invoke({"pattern": path}) == "(no files)"
    with pytest.raises(ToolException):
        restricted["grep"].invoke({"pattern": "fixture", "path": path})
    tools = _tools(tmp_path, permission_mode="full")
    assert tools["glob"].invoke({"pattern": path}) == path
    assert tools["grep"].invoke({"pattern": "fixture", "path": path}) == f"{path}:1:fixture"


def test_linked_directory_is_skipped_even_in_literal_prefix(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search as _search

    _write(tmp_path, "linked/secret.txt", "hidden")
    monkeypatch.setattr(_search, "_is_link", lambda entry: entry.name == "linked")
    tools = _tools(tmp_path)
    assert tools["glob"].invoke({"pattern": "linked/*.txt"}) == "(no files)"
    assert tools["grep"].invoke({"pattern": "hidden"}) == "(no matches)"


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


def test_glob_keeps_case_sensitive_matching_for_literal_prefixes(tmp_path):
    _write(tmp_path, "Src/App.py", "app\n")
    glob = _tools(tmp_path)["glob"]

    assert glob.invoke({"pattern": "Src/App.py"}) == "Src/App.py"
    assert glob.invoke({"pattern": "src/*.py"}) == "(no files)"
    assert glob.invoke({"pattern": "Src/app.py"}) == "(no files)"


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
        tools["grep"].invoke({"pattern": "[", "regex": True})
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



def test_grep_uses_literal_by_default_and_regex_only_when_requested(tmp_path):
    _write(tmp_path, "src/app.py", "a.b\naxb\na+b\n")
    grep = _tools(tmp_path)["grep"]

    assert grep.invoke({"pattern": "a.b"}) == "src/app.py:1:a.b"
    assert grep.invoke({"pattern": "a.b", "regex": True}) == (
        "src/app.py:1:a.b\nsrc/app.py:2:axb\nsrc/app.py:3:a+b"
    )


def test_grep_stops_opening_files_after_entry_budget(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search as _search

    for index in range(24):
        _write(tmp_path, f"file_{index:03d}.txt", "unrelated\n")
    monkeypatch.setattr(_search, "MAX_SCAN_ENTRIES", 4)
    opened = []
    real_open = type(tmp_path).open

    def track_open(path, *args, **kwargs):
        if path.parent == tmp_path:
            opened.append(path.name)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", track_open)

    result = _tools(tmp_path)["grep"].invoke({"pattern": "missing"})

    assert len(opened) == 4
    assert "search incomplete" in result and "entry budget" in result


def test_grep_preserves_partial_hits_at_byte_budget(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search as _search

    for index in range(4):
        _write(tmp_path, f"file_{index}.txt", "match")
    monkeypatch.setattr(_search, "MAX_SCAN_BYTES", 5)
    opened = []
    real_open = type(tmp_path).open

    def track_open(path, *args, **kwargs):
        if path.parent == tmp_path:
            opened.append(path.name)
        return real_open(path, *args, **kwargs)

    monkeypatch.setattr(type(tmp_path), "open", track_open)

    result = _tools(tmp_path)["grep"].invoke({"pattern": "match"})

    assert len(opened) == 1
    assert result.count(":1:match") == 1
    assert "byte budget" in result


def test_glob_starts_at_literal_prefix_and_skips_unrelated_subtrees(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search as _search

    _write(tmp_path, "src/pkg/app.py", "x")
    _write(tmp_path, "src/pkg/nested/util.py", "x")
    _write(tmp_path, "src/vendor/other.py", "x")
    _write(tmp_path, "unrelated/other.py", "x")
    visited = []
    real_scandir = _search.os.scandir

    def track_scandir(path):
        visited.append(path.relative_to(tmp_path).as_posix())
        return real_scandir(path)

    monkeypatch.setattr(_search.os, "scandir", track_scandir)
    try:
        result = _tools(tmp_path)["glob"].invoke({"pattern": "src/pkg/*.py"})
    finally:
        monkeypatch.setattr(_search.os, "scandir", real_scandir)

    assert result == "src/pkg/app.py"
    assert "src/pkg" in visited
    assert set(visited) <= {".", "src", "src/pkg"}


def test_glob_recursive_segments_and_entry_budget(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search as _search

    _write(tmp_path, "src/pkg/app.py", "x")
    glob = _tools(tmp_path)["glob"]
    assert glob.invoke({"pattern": "**/**/pkg/**/**/a[p]p.py"}) == "src/pkg/app.py"
    monkeypatch.setattr(_search, "MAX_SCAN_ENTRIES", 1)

    result = glob.invoke({"pattern": "**/*.missing"})

    assert "search incomplete" in result and "entry budget" in result


@pytest.mark.parametrize(("tool_name", "pattern"), [("glob", "**/*.txt"), ("grep", "match")])
def test_search_reports_elapsed_deadline(tmp_path, monkeypatch, tool_name, pattern):
    from promise_pi.component_03_tools import search as _search

    _write(tmp_path, "match.txt", "match")
    monkeypatch.setattr(_search, "MAX_SEARCH_SECONDS", 0)

    result = _tools(tmp_path)[tool_name].invoke({"pattern": pattern})

    assert "search incomplete" in result and "time budget" in result


def test_grep_timeout_kills_and_reaps_regex_worker(tmp_path, monkeypatch):
    from promise_pi.component_03_tools import search as _search

    _write(tmp_path, "match.txt", "match\n" + "x" * 80 + "\n")
    processes = []
    real_popen = _search.subprocess.Popen

    def track_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(_search, "MAX_SEARCH_SECONDS", 1.5)
    monkeypatch.setattr(_search.subprocess, "Popen", track_popen)

    result = _tools(tmp_path)["grep"].invoke({"pattern": r"^match$|^(x+x+)+y$", "regex": True})

    assert result.startswith("match.txt:1:match\n")
    assert "time budget" in result
    assert len(processes) == 1 and processes[0].poll() is not None
