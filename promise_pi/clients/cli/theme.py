"""交互终端样式，重定向、旧控制台和 NO_COLOR 环境降级为纯文本。"""

import os
import unicodedata
from functools import lru_cache

# 只影响观感的语义色。交互时正文压暗，状态用绿/红，品牌色是明度适中的紫罗兰。
_STYLES = {"ok": "32", "error": "31", "busy": "36", "dim": "90", "brand": "38;5;141"}

# xterm-256 的 6×6×6 色立方和 24 级灰阶，真彩不可用时按 RGB 距离取近似色。
_CUBE = (0, 95, 135, 175, 215, 255)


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
        plain = "NO_COLOR" in os.environ
        self.color = self.live and not plain and _ansi_supported(stream)
        # 图标和框线只在 UTF-8 交互终端启用；NO_COLOR 同时回到纯文本图标。
        self.encoding = getattr(stream, "encoding", None) or "utf-8"
        self.unicode = self.live and not plain and self.encoding.lower().replace("-", "") == "utf8"
        # 欢迎界面用设计稿原始 RGB；只有 256 色的终端退回近似色。
        self.truecolor = self.color and _truecolor_supported()
        self.icons = {"ok": "[OK]", "error": "[ERROR]", "busy": "[...]",
                      "tool": "*", "result": "|_", "brand": "*"}
        if self.unicode:
            self.icons = {"ok": "✓", "error": "✗", "busy": "✻",
                          "tool": "⏺", "result": "⎿", "brand": "✻"}

    def paint(self, text, style):
        if not self.color or style not in _STYLES:
            return text
        return f"\033[{_STYLES[style]}m{text}\033[0m"

    def sgr(self, *, fg=None, bg=None, bold=False, italic=False):
        """拼一条 SGR；不支持颜色时返回空串，保证 NO_COLOR 下没有转义序列。"""
        if not self.color:
            return ""
        codes = []
        if bold:
            codes.append("1")
        if italic:
            codes.append("3")
        if fg is not None:
            codes.append(_color(fg, False, self.truecolor))
        if bg is not None:
            codes.append(_color(bg, True, self.truecolor))
        return f'\033[{";".join(codes)}m' if codes else ""

    def styled(self, text, **style):
        """给一段文本加上粗体、斜体和 RGB 前景/背景，结尾恢复默认样式。"""
        prefix = self.sgr(**style)
        return f"{prefix}{text}\033[0m" if prefix else text


def _truecolor_supported():
    if os.getenv("COLORTERM", "").lower() in ("truecolor", "24bit"):
        return True
    if any(word in os.getenv("TERM", "").lower() for word in ("truecolor", "direct", "24bit")):
        return True
    # Windows Terminal 支持 24 位色，但不设置 COLORTERM。
    return bool(os.getenv("WT_SESSION"))


@lru_cache(maxsize=None)
def _nearest_256(rgb):
    best, distance = 0, None
    candidates = [(16 + 36 * ri + 6 * gi + bi, (rv, gv, bv))
                  for ri, rv in enumerate(_CUBE)
                  for gi, gv in enumerate(_CUBE)
                  for bi, bv in enumerate(_CUBE)]
    candidates += [(232 + level, (8 + 10 * level,) * 3) for level in range(24)]
    for index, value in candidates:
        gap = sum((a - b) ** 2 for a, b in zip(rgb, value))
        if distance is None or gap < distance:
            best, distance = index, gap
    return best


def _color(rgb, background, truecolor):
    lead = 48 if background else 38
    if truecolor:
        return f"{lead};2;{rgb[0]};{rgb[1]};{rgb[2]}"
    return f"{lead};5;{_nearest_256(tuple(rgb))}"


def display_width(text):
    """终端列宽：东亚宽字符占两列。"""
    return sum(2 if unicodedata.east_asian_width(char) in "FW" else 1 for char in text)


def fit(text, columns):
    """只对需要原位刷新的单行裁宽，给终端自动换行留一列。"""
    for index, char in enumerate(text):
        columns -= 2 if unicodedata.east_asian_width(char) in "FW" else 1
        if columns < 0:
            return text[:max(0, index - 1)] + "…"
    return text
