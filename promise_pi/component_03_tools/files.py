"""文件和检索工具共用工作区路径检查。"""

import os
import stat
from difflib import unified_diff
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from langchain_core.tools import ToolException, tool

from ..utils.redaction import safe_lines
from . import search

MAX_OUTPUT = 8_000
MAX_EDIT_BYTES = 1_000_000


def file_tools(root: Path, permission_mode: str, redact):
    def file_path(path: str) -> Path:
        candidate = root / path
        if permission_mode == "full":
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

    @tool(response_format="content_and_artifact")
    def list_dir(path: str = ".") -> tuple[str, dict]:
        """List up to 200 entries in a directory."""
        items = list(islice(file_path(path).iterdir(), 201))
        names = [item.name + ("/" if item.is_dir() else "") for item in sorted(items[:200])]
        if len(items) > 200:
            names.append("…")
        return redact("\n".join(names)) or "(empty directory)", {
            "entry_count": min(200, len(items)), "incomplete": len(items) > 200,
        }

    @tool(response_format="content_and_artifact")
    def read(path: str, start_line: int = 1, line_count: int = 120) -> tuple[str, dict]:
        """Read UTF-8 text with line numbers. Use a 1-based start line and 1–200 lines."""
        if start_line < 1 or not 1 <= line_count <= 200:
            raise ToolException("start_line 必须至少为 1，line_count 必须在 1 到 200 之间")
        selected = OutputBuffer()
        count = 0
        clipped = False
        with file_path(path).open(encoding="utf-8-sig") as stream:
            rows = islice(safe_lines(stream, redact), start_line - 1, start_line - 1 + line_count)
            for number, (line, shortened) in enumerate(rows, start_line):
                clipped |= shortened
                selected.append(f"{number}: {line}")
                count += 1
        stats = {"lines_read": count, "truncated": clipped or selected.truncated}
        if count:
            stats.update(start_line=start_line, end_line=start_line + count - 1)
        return _bounded(selected.text() or "(no lines in the requested range)", stats)

    @tool(response_format="content_and_artifact")
    def write(path: str, content: str) -> tuple[str, dict]:
        """Create a new UTF-8 text file. Use edit to change an existing file."""
        target = file_path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(content.encode("utf-8"))
        return redact(f"Created {search.path_label(root, target)}"), {"lines_written": len(content.splitlines())}

    @tool(response_format="content_and_artifact")
    def edit(path: str, old_text: str, new_text: str) -> tuple[str, dict]:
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
        encoding = "utf-8-sig" if original.startswith(b"\xef\xbb\xbf") else "utf-8"
        encoded = updated.encode(encoding)
        if original == encoded:
            raise ToolException("编辑未产生有效变化，文件内容保持不变")
        label = search.path_label(root, target)
        before, after = content.splitlines(), updated.splitlines()
        changes = list(unified_diff(before, after, f"a/{label}", f"b/{label}", lineterm=""))
        stats = {
            "added_lines": sum(line.startswith("+") for line in changes[2:]),
            "removed_lines": sum(line.startswith("-") for line in changes[2:]),
        }
        # 先对完整文件脱敏，避免在截取 Diff 时切开跨行密钥。
        safe_before, safe_after = redact(content), redact(updated)
        if safe_before != content or safe_after != updated:
            changes = list(unified_diff(safe_before.splitlines(), safe_after.splitlines(),
                                        f"a/{label}", f"b/{label}", lineterm=""))
        if content.endswith(("\r", "\n")) != updated.endswith(("\r", "\n")):
            note = "添加文件末尾换行" if updated.endswith(("\r", "\n")) else "删除文件末尾换行"
            stats["final_newline"] = updated.endswith(("\r", "\n"))
            if not changes:
                changes = [f"--- a/{label}", f"+++ b/{label}"]
            changes.insert(2, note)
        diff = redact("\n".join(changes))
        if not _is_protected(target) and target.suffix.lower() not in {".pem", ".key", ".p12"}:
            stats["diff_preview"] = "\n".join(changes[2:])
        _replace_file(target, original, encoded)
        return _bounded(diff or f"Updated {redact(label)}", stats)

    @tool(response_format="content_and_artifact")
    def glob(pattern: str) -> tuple[str, dict]:
        """Find files matching e.g. '**/*.py' from the workspace. Full mode also accepts
        absolute patterns and parent directories before the first wildcard.
        """
        try:
            budget = search.ScanBudget()
            text = search.find_paths(root, pattern, budget, full=permission_mode == "full")
            return _bounded(redact(text), {"file_count": budget.result_count, "incomplete": budget.incomplete})
        except search.SearchError as exc:
            raise ToolException(str(exc)) from exc

    @tool(response_format="content_and_artifact")
    def grep(pattern: str, path: str = ".", regex: bool = False) -> tuple[str, dict]:
        """Search a file or directory for literal text, or set regex=True for a regular expression.
        Defaults to the workspace. Full mode accepts paths outside it.

        Returns matching path:line: text and marks a partial search when limits are reached.
        """
        budget = search.ScanBudget()
        target = file_path(path)
        try:
            text = search.find_matches(root, target, pattern, regex, budget)
            return _bounded(redact(text), {"match_count": budget.result_count, "truncated": budget.truncated, "incomplete": budget.incomplete})
        except search.SearchError as exc:
            raise ToolException(str(exc)) from exc

    return [list_dir, glob, grep, read, write, edit]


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


def _bounded(text: str, stats: dict) -> tuple[str, dict]:
    return _limit_output(text), {**stats, "truncated": stats.get("truncated", False) or len(text) > MAX_OUTPUT}


def _limit_output(text: str) -> str:
    if len(text) <= MAX_OUTPUT:
        return text
    return _join_preview(text, text)


def _join_preview(head, tail):
    marker = "\n… output truncated …\n"
    half = (MAX_OUTPUT - len(marker)) // 2
    return head[:half] + marker + tail[-half:]


class OutputBuffer:
    """Keep the start and end of already redacted text."""

    def __init__(self):
        self.head = self.tail = ""
        self.truncated = False

    def append(self, text):
        remaining = MAX_OUTPUT // 2 - len(self.head)
        self.head += text[:remaining]
        self.tail += text[remaining:]
        if len(self.tail) > MAX_OUTPUT // 2:
            self.truncated = True
            self.tail = self.tail[-(MAX_OUTPUT // 2):]

    def text(self):
        if self.truncated and len(self.tail) == MAX_OUTPUT // 2:
            return _join_preview(self.head, self.tail)
        return self.head + self.tail
