"""同步事件接收器。交互时按块原位更新，重定向时输出可读的逐行记录。"""

import shutil
import sys
from threading import Event, Thread
from time import monotonic

from ...core.events import AgentEvent
from .banner import PROMPT_COLOR, PROMPT_TEXT, welcome
from .formatters import elapsed, tool_call, tool_summary, tool_title
from .theme import Theme, display_width, fit


def _columns():
    """终端可见列数，shutil 会先读 COLUMNS 环境变量。"""
    return shutil.get_terminal_size().columns


class TerminalRenderer:
    def __init__(self, *, verbose=False, stream=None):
        self.stream = stream if stream is not None else sys.stdout
        self.theme = Theme(self.stream)
        self.verbose = verbose
        self.pending = {}
        self.width = 0
        self.fresh = True
        self._timer = None

    @property
    def prompt(self):
        return self.theme.styled(PROMPT_TEXT, fg=PROMPT_COLOR, bold=True) + " "

    def _write(self, text, end="\n"):
        print(text, file=self.stream, end=end, flush=True)

    def _line(self, text):
        self._write(text)
        self.fresh = False

    def _gap(self):
        """交互样式下相邻两块之间留一个空行。"""
        if self.theme.live and not self.fresh:
            self._write("")

    def _clear(self):
        if self.width:
            erase = "\033[2K" if self.theme.color else " " * self.width
            self._write("\r" + erase + "\r", end="")
            self.width = 0

    def _busy(self, text, status=""):
        if not self.theme.live:
            return
        columns = max(1, shutil.get_terminal_size().columns - 1)
        prefix = f'  {self.theme.icons["busy"]} '
        space = max(1, columns - display_width(prefix))
        if status and display_width(status) + 4 < space:
            body = fit(text, space - display_width(status) - 3) + " · " + status
        else:
            body = fit(status or text, space)
        self._write(self.theme.paint(prefix, "brand") + self.theme.paint(body, "dim"), end="")
        self.width = columns

    def banner(self, session=None):
        """交互启动时只显示一次的欢迎界面；重定向、管道和 TERM=dumb 不输出。"""
        if not self.theme.live:
            return
        for line in welcome(self.theme, _columns(), session):
            self._line(line)

    def _start_timer(self, title):
        stop = Event()
        started = monotonic()
        self._busy(title, "已运行 0 秒")

        def refresh():
            seconds = 0
            while not stop.wait(max(0, started + seconds + 1 - monotonic())):
                seconds = int(monotonic() - started)
                self._clear()
                self._busy(title, f"已运行 {seconds} 秒")

        thread = Thread(target=refresh, name="shell-timer", daemon=True)
        thread.start()
        self._timer = stop, thread

    def handle(self, event: AgentEvent):
        # 同步派发时，下一事件到达前结束计时，避免旧状态覆盖结果或输入行。
        if self._timer is not None:
            stop, thread = self._timer
            stop.set()
            thread.join()
            self._timer = None
        self._clear()
        kind, data = event.type, event.data
        if kind == "run.started":
            self.pending.clear()
            if self.verbose:
                self._line(f"[run] {event.run_id}")
        elif kind == "model.started":
            if self.verbose:
                self._line(f'[model] Step {data["step"]}')
            self._busy(f'思考中… · Step {data["step"]}')
        elif kind == "model.completed" and self.verbose:
            self._line(f'[model] {data["status"]} · {elapsed(data["duration_ms"])}')
        elif kind == "tool.started":
            name, args = data["tool"], data["arguments"]
            self.pending[data["call_id"]] = args
            if self.verbose:
                self._line(f'[tool] {data["call_id"]} · {tool_title(name, args)}')
            elif name == "shell" and not self.theme.live:
                self._line(f"[RUN] {tool_title(name, args)}")
            title = tool_call(name, args)
            if name == "shell" and self.theme.live:
                self._start_timer(title)
            else:
                self._busy(title + "…")
        elif kind == "tool.completed":
            self._completed(data)
        elif kind in ("run.completed", "run.failed"):
            self._summary(kind, data)

    def _summary(self, kind, data):
        self.pending.clear()
        status = "完成" if kind == "run.completed" else "失败"
        summary = (f'模型 {data["model_calls"]} 次 · 工具 {data["tool_calls"]} 次'
                   f' · {elapsed(data["duration_ms"])}')
        if data["tool_errors"]:
            summary += f' · 工具失败 {data["tool_errors"]} 次'
        if self.theme.live:
            self._gap()
            ok = kind == "run.completed"
            icon = self.theme.paint(self.theme.icons["brand" if ok else "error"],
                                    "brand" if ok else "error")
            style = "dim" if ok else "error"
            self._line(f"{icon} {self.theme.paint(f'{status} · {summary}', style)}")
        else:
            self._line(self.theme.paint(f"  {status} · {summary}",
                                        "dim" if kind == "run.completed" else "error"))

    def _completed(self, data):
        args = self.pending.pop(data["call_id"], {})
        result = data["result"]
        style = "ok" if data["status"] == "success" else "error"
        detail = " · ".join([*tool_summary(result), elapsed(data["duration_ms"])])
        if self.theme.live:
            self._gap()
            icon = self.theme.paint(self.theme.icons["tool"], style)
            self._line(f'{icon} {tool_call(data["tool"], args, result)}')
            self._line(f'  {self.theme.paint(self.theme.icons["result"], "dim")}'
                       f'  {self.theme.paint(detail, "dim")}')
        else:
            icon = self.theme.paint(self.theme.icons[style], style)
            self._line(f"  {icon} {tool_title(data['tool'], args, result)}  · {detail}")
        for line in result.get("diff_preview", "").splitlines():
            style = {"+": "ok", "-": "error"}.get(line[:1], "dim")
            self._line("      " + self.theme.paint(line, style))

    def answer(self, text):
        """最终回答。交互时用同一个块标记，重定向时保留「回答:」记录。"""
        if not self.theme.live:
            self._line(f"回答: {text}")
            return
        lines = text.splitlines() or [""]
        self._gap()
        icon = self.theme.paint(self.theme.icons["tool"], "ok")
        self._line(f"{icon} {lines[0]}")
        for line in lines[1:]:
            self._line(f"  {line}")
