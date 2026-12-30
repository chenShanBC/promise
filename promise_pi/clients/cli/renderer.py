"""同步事件接收器。交互时原位更新，重定向时输出可读的逐行记录。"""

import shutil
import sys

from ...core.events import AgentEvent
from .formatters import elapsed, tool_summary, tool_title
from .theme import Theme, fit


class TerminalRenderer:
    def __init__(self, *, verbose=False, stream=None):
        self.stream = stream if stream is not None else sys.stdout
        self.theme = Theme(self.stream)
        self.verbose = verbose
        self.pending = {}
        self.width = 0

    def _write(self, text, end="\n"):
        print(text, file=self.stream, end=end, flush=True)

    def _clear(self):
        if self.width:
            erase = "\033[2K" if self.theme.color else " " * self.width
            self._write("\r" + erase + "\r", end="")
            self.width = 0

    def _busy(self, text):
        if self.theme.live:
            columns = max(1, shutil.get_terminal_size().columns - 1)
            text = fit(f'  {self.theme.icons["busy"]} {text}', columns)
            self._write(self.theme.paint(text, "busy"), end="")
            self.width = columns

    def handle(self, event: AgentEvent):
        self._clear()
        kind, data = event.type, event.data
        if kind == "run.started":
            self.pending.clear()
            if self.verbose:
                self._write(f"[run] {event.run_id}")
        elif kind == "model.started":
            if self.verbose:
                self._write(f'[model] Step {data["step"]}')
            self._busy("正在请求模型…")
        elif kind == "model.completed" and self.verbose:
            self._write(f'[model] {data["status"]} · {elapsed(data["duration_ms"])}')
        elif kind == "tool.started":
            name, args = data["tool"], data["arguments"]
            self.pending[data["call_id"]] = args
            title = tool_title(name, args)
            if self.verbose:
                self._write(f'[tool] {data["call_id"]} · {title}')
            elif name == "shell" and not self.theme.live:
                self._write(f"[RUN] {title}")
            self._busy(title)
        elif kind == "tool.completed":
            self._completed(data)
        elif kind in ("run.completed", "run.failed"):
            self.pending.clear()
            status = "完成" if kind == "run.completed" else "失败"
            summary = (f'  {status} · 模型 {data["model_calls"]} 次 · 工具 {data["tool_calls"]} 次'
                       f' · {elapsed(data["duration_ms"])}')
            if data["tool_errors"]:
                summary += f' · 工具失败 {data["tool_errors"]} 次'
            self._write(self.theme.paint(summary, "dim" if kind == "run.completed" else "error"))

    def _completed(self, data):
        args = self.pending.pop(data["call_id"], {})
        result = data["result"]
        style = "ok" if data["status"] == "success" else "error"
        icon = self.theme.paint(self.theme.icons[style], style)
        title = tool_title(data["tool"], args, result)
        detail = " · ".join([*tool_summary(result), elapsed(data["duration_ms"])])
        self._write(f"  {icon} {title}  · {detail}")
        for line in result.get("diff_preview", "").splitlines():
            style = {"+": "ok", "-": "error"}.get(line[:1], "dim")
            self._write("      " + self.theme.paint(line, style))
