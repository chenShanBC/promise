"""交互终端样式，重定向、旧控制台和 NO_COLOR 环境降级为纯文本。"""

import os
import unicodedata


def _ansi_supported(stream):
    if os.name != "nt" or os.getenv("ANSICON"):
        return True
    import ctypes
    import msvcrt
    from ctypes import wintypes

    try:
        handle = wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno()))
    except (OSError, ValueError):
        return bool(os.getenv("WT_SESSION"))
    mode = wintypes.DWORD()
    console = ctypes.windll.kernel32
    if not console.GetConsoleMode(handle, ctypes.byref(mode)):
        return False
    # Windows 控制台需要显式启用 ENABLE_VIRTUAL_TERMINAL_PROCESSING。
    return bool(mode.value & 4 or console.SetConsoleMode(handle, mode.value | 4))


class Theme:
    def __init__(self, stream):
        self.live = stream.isatty() and os.getenv("TERM") != "dumb"
        self.color = self.live and "NO_COLOR" not in os.environ and _ansi_supported(stream)
        self.icons = {"ok": "[OK]", "error": "[ERROR]", "busy": "[...]"}
        if self.live and getattr(stream, "encoding", "") == "utf-8":
            self.icons = {"ok": "✓", "error": "✗", "busy": "⠋"}

    def paint(self, text, style):
        if not self.color:
            return text
        code = {"ok": 32, "error": 31, "busy": 36, "dim": 90}[style]
        return f"\033[{code}m{text}\033[0m"


def fit(text, columns):
    """只对需要原位刷新的单行裁宽，给终端自动换行留一列。"""
    for index, char in enumerate(text):
        columns -= 2 if unicodedata.east_asian_width(char) in "FW" else 1
        if columns < 0:
            return text[:max(0, index - 1)] + "…"
    return text
