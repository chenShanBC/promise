"""Bounded file scans and the isolated grep regex worker."""

import fnmatch
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path

if __name__ == "__main__":
    # -I -S worker: import only from this installation, never the search target.
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from promise_pi.utils.redaction import KeyRegion, REDACTED, SecretRedactor

MAX_SCAN_ENTRIES = 10_000
MAX_SCAN_BYTES = 16 * 1024 * 1024
MAX_SEARCH_SECONDS = 3.0
MAX_PATTERN_CHARS = 4096
MAX_GLOB_SEGMENTS = 128
MAX_GLOB_RESULTS = 200
MAX_GREP_MATCHES = 100
MAX_GREP_FILE_BYTES = 1_000_000
MAX_GREP_LINE_CHARS = 500
REGEX_WORKER_SCRIPT = Path(__file__).resolve()
IGNORED_DIRECTORIES = frozenset({
    ".git", ".hg", ".svn", ".venv", "venv", "node_modules",
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
})


class SearchError(ValueError):
    """Invalid search input or a worker failure."""


class ScanLimit(Exception):
    """A scan stopped before checking all candidates."""


class ScanBudget:
    def __init__(self, *, deadline=None, entries=None, bytes_left=None):
        self.deadline = time.monotonic() + MAX_SEARCH_SECONDS if deadline is None else deadline
        self.result_count = 0
        self.incomplete = False
        self.truncated = False
        self.entries_left = MAX_SCAN_ENTRIES if entries is None else entries
        self.bytes_left = MAX_SCAN_BYTES if bytes_left is None else bytes_left

    def remaining_time(self):
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ScanLimit("time budget")
        return remaining

    def visit_entry(self):
        self.remaining_time()
        if self.entries_left <= 0:
            raise ScanLimit("entry budget")
        self.entries_left -= 1


def _protected_name(name):
    lowered = name.lower()
    return lowered in {".git", ".env"} or lowered.startswith(".env.")


def _ignored_directory(name):
    return name.lower() in IGNORED_DIRECTORIES or _protected_name(name)


def _pattern_closure(states, pattern):
    """Include transitions in which a recursive wildcard consumes no segments."""
    closed = set(states)
    for index in states:
        while index < len(pattern) and pattern[index] == "**":
            index += 1
            if index in closed:
                break
            closed.add(index)
    return closed


def _advance_pattern(states, pattern, name):
    next_states = set()
    for index in states:
        if index == len(pattern):
            continue
        segment = pattern[index]
        if segment == "**":
            next_states.add(index)
        elif fnmatch.fnmatchcase(name, segment):
            next_states.add(index + 1)
    return _pattern_closure(next_states, pattern)


def _is_link(entry):
    # Windows junctions can point outside the workspace without being symlinks.
    return entry.is_symlink() or (
        os.name == "nt" and bool(entry.stat(follow_symlinks=False).st_file_attributes
                                 & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    )


def _walk_files(start, budget, pattern=None):
    """Yield files as they are found and avoid directories a glob cannot match."""
    states = _pattern_closure({0}, pattern) if pattern is not None else None
    pending = [(start, states)]
    while pending:
        budget.remaining_time()
        directory, states = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    budget.visit_entry()
                    try:
                        if _protected_name(entry.name) or _is_link(entry):
                            continue
                        path = directory / entry.name
                        next_states = None
                        if pattern is not None:
                            next_states = _advance_pattern(states, pattern, entry.name)
                            if not next_states:
                                continue
                        if entry.is_dir(follow_symlinks=False):
                            if _ignored_directory(entry.name):
                                continue
                            if pattern is None or min(next_states) < len(pattern):
                                pending.append((path, next_states))
                        elif pattern is None or len(pattern) in next_states:
                            yield path
                    except OSError:
                        continue
        except OSError:
            continue


def _literal_entry(directory, name, budget):
    """Find the exact name even on case-insensitive filesystems."""
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                budget.visit_entry()
                if entry.name == name and not _is_link(entry):
                    return directory / entry.name, entry.is_dir(follow_symlinks=False)
    except OSError:
        return None
    return None


def _notice(reason):
    return f"… truncated ({reason}; search incomplete)"


def path_label(root: Path, target: Path) -> str:
    return target.relative_to(root).as_posix() if target.is_relative_to(root) else target.as_posix()


def _has_wildcard(part):
    return any(char in part for char in "*?[")


def _glob_start(root, pattern, full):
    if len(pattern) > MAX_PATTERN_CHARS:
        raise SearchError("glob pattern 过长")
    normalized = pattern.replace("\\", "/").strip()
    path = Path(normalized)
    if not full and path.anchor:
        raise SearchError("pattern 必须是工作区内的相对路径")
    parts = path.parts[1:] if path.anchor else path.parts
    if not parts:
        raise SearchError("pattern 不能为空")
    if (path.drive and not path.is_absolute()) or any(Path(part).drive for part in parts):
        raise SearchError("请使用完整的绝对路径或相对路径")
    if not full and ".." in parts:
        raise SearchError("pattern 不能包含 ..")
    if len(parts) > MAX_GLOB_SEGMENTS:
        raise SearchError("glob pattern 过长")

    if not path.anchor and ".." not in parts:
        return root, parts

    # Resolve only the explicit directory prefix. Scanning drive ancestors would
    # consume the entry budget before reaching the requested directory.
    split = next((i for i, part in enumerate(parts) if _has_wildcard(part)), len(parts) - 1)
    if ".." in parts[split:]:
        raise SearchError(".. 只能用在文件名或通配符之前")
    directory = (root / path.anchor).joinpath(*parts[:split]).resolve()
    return directory, parts[split:]


def find_paths(root, pattern, budget, *, full=False):
    directory, parts = _glob_start(root, pattern, full)
    results = []
    reason = None
    try:
        remaining = ()
        for index, part in enumerate(parts):
            if _has_wildcard(part):
                remaining = parts[index:]
                break
            if not full and _protected_name(part):
                break
            entry = _literal_entry(directory, part, budget)
            if entry is None:
                break
            candidate, is_directory = entry
            if index == len(parts) - 1:
                if not is_directory:
                    results.append(path_label(root, candidate))
                break
            if not is_directory or (not full and _ignored_directory(part)):
                break
            directory = candidate

        if remaining:
            for file_path in _walk_files(directory, budget, remaining):
                if len(results) >= MAX_GLOB_RESULTS:
                    raise ScanLimit(f"limited to {MAX_GLOB_RESULTS} files")
                results.append(path_label(root, file_path))
        budget.remaining_time()
    except ScanLimit as exc:
        reason = str(exc)

    budget.result_count = len(results)
    budget.incomplete = bool(reason)
    output = sorted(results)
    if reason:
        output.append(_notice(reason))
    return "\n".join(output) or "(no files)"


def _read_candidate(file_path, budget):
    budget.remaining_time()
    try:
        info = file_path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_GREP_FILE_BYTES:
            return None
        if info.st_size > budget.bytes_left:
            raise ScanLimit("byte budget")
        read_limit = min(MAX_GREP_FILE_BYTES + 1, budget.bytes_left)
        with file_path.open("rb", buffering=0) as stream:
            data = stream.read(read_limit)
            budget.bytes_left -= len(data)
            if len(data) == read_limit and os.fstat(stream.fileno()).st_size > len(data):
                if read_limit <= MAX_GREP_FILE_BYTES:
                    raise ScanLimit("byte budget")
                return None
    except OSError:
        return None
    budget.remaining_time()
    if len(data) > MAX_GREP_FILE_BYTES or b"\x00" in data:
        return None
    return data.decode("utf-8-sig", errors="replace")


def _grep_matches(root, target, matches_line, budget):
    budget.remaining_time()
    if target.is_file():
        budget.visit_entry()
        files = iter((target,))
    elif target.is_dir():
        files = _walk_files(target, budget)
    else:
        raise SearchError("路径不存在")

    redact = SecretRedactor().text
    n_matches = 0
    for file_path in files:
        text = _read_candidate(file_path, budget)
        if text is None:
            continue
        label = path_label(root, file_path)
        region = KeyRegion()
        for number, line in enumerate(text.splitlines(), 1):
            budget.remaining_time()
            protected = region.protected(line)
            match = matches_line(line)
            if not match:
                continue
            if n_matches >= MAX_GREP_MATCHES:
                raise ScanLimit(f"limited to {MAX_GREP_MATCHES} matches")
            n_matches += 1
            safe = REDACTED if protected else redact(line)
            clipped = len(safe) > MAX_GREP_LINE_CHARS
            if clipped:
                width = MAX_GREP_LINE_CHARS - 2
                # Redaction may move a match. Never clip raw credentials.
                pos = match.start() if safe == line else len(redact(line[:match.start()]))
                padding = max(0, (width - (match.end() - match.start())) // 2)
                start = min(max(0, pos - padding), len(safe) - width)
                stop = start + width
                safe = ("…" if start else "") + safe[start:stop] + ("…" if stop < len(safe) else "")
            yield label, number, safe, clipped
    budget.remaining_time()


def _regex_worker():
    """Run one search, flushing each result so the parent can keep it on timeout."""
    request = json.load(sys.stdin)
    budget = ScanBudget(deadline=request["deadline"], entries=request["entries"],
                        bytes_left=request["bytes_left"])

    def send(kind, value):
        print(json.dumps((kind, value)), flush=True)

    try:
        budget.remaining_time()
        compiled = re.compile(request["pattern"])
        for match in _grep_matches(Path(request["root"]), Path(request["target"]), compiled.search, budget):
            send("match", match)
    except ScanLimit as exc:
        send("limit", str(exc))
    except (re.error, OverflowError, RecursionError) as exc:
        send("error", f"无效的正则表达式：{exc}")
    except SearchError as exc:
        send("error", str(exc))


def _run_regex(root, target, pattern, budget, matches):
    request = json.dumps({
        "root": str(root), "target": str(target), "pattern": pattern,
        "deadline": budget.deadline, "entries": budget.entries_left, "bytes_left": budget.bytes_left,
    }).encode("ascii")
    timed_out = False
    with tempfile.TemporaryFile() as output:
        try:
            process = subprocess.run(
                [sys.executable, "-I", "-S", str(REGEX_WORKER_SCRIPT)],
                input=request, stdout=output, stderr=subprocess.DEVNULL,
                timeout=budget.remaining_time(),
            )
        except subprocess.TimeoutExpired:
            timed_out = True
        except OSError as exc:
            raise SearchError("无法启动正则搜索子进程") from exc
        if not timed_out and process.returncode:
            raise SearchError("正则搜索子进程异常退出")

        output.seek(0)
        for line in output:
            if not line.endswith(b"\n") and timed_out:
                break  # The worker can be killed in the middle of writing a record.
            kind, value = json.loads(line)
            if kind == "match":
                matches.append(tuple(value))
            elif kind == "limit":
                raise ScanLimit(value)
            elif kind == "error":
                raise SearchError(value)
        if timed_out:
            raise ScanLimit("time budget (regex search)")


def find_matches(root, target, pattern, regex, budget):
    if len(pattern) > MAX_PATTERN_CHARS:
        raise SearchError("grep pattern 过长")
    matches = []
    reason = None
    try:
        if regex:
            _run_regex(root, target, pattern, budget, matches)
        else:
            matches.extend(_grep_matches(root, target, re.compile(re.escape(pattern)).search, budget))
    except ScanLimit as exc:
        reason = str(exc)

    budget.result_count = len(matches)
    budget.incomplete = bool(reason)
    budget.truncated = any(item[3] for item in matches)
    result = [f"{path}:{line}:{text}" for path, line, text, _ in sorted(matches)]
    if budget.truncated:
        result.append("… output truncated (long lines) …")
    if reason:
        result.append(_notice(reason))
    return "\n".join(result) or "(no matches)"


if __name__ == "__main__":
    _regex_worker()
