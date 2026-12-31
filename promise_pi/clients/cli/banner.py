"""紧凑启动框：左侧显示 Pomi，右侧显示座右铭、快捷操作和会话信息。"""

from ... import __version__
from .pomi import POMI_WIDTH, pixels
from .theme import display_width

TITLE = "Promise Coding Agent"
MOTTO = "Give me a task, and I promise to give you a result"
MOTTO_WORD = "promise"
MOTTO_CN = "但授其事，必见功成"
HINT_PARTS = ("/help 帮助", "/exit 退出", "Ctrl+C 中断")

TITLE_COLOR = (0xBC, 0x99, 0xFF)
MOTTO_COLOR = (0xF7, 0xF2, 0xFF)
MOTTO_WORD_COLOR = (0xC0, 0x95, 0xFF)
MOTTO_CN_COLOR = (0xDF, 0xCA, 0xFF)
BAR_COLOR = (0x83, 0x61, 0xB5)
HINT_COLOR = (0xA9, 0xA4, 0xBA)
PROMPT_TEXT = "promise>"
PROMPT_COLOR = (0xBC, 0x99, 0xFF)

MAX_WIDTH = 96
MIN_WIDTH = 68


def _center(text, width, paint):
    room = width - display_width(text)
    return " " * (room // 2) + paint(text) + " " * (room - room // 2)


def _session_lines(session, width, *, ascii_only=False):
    if session is None:
        return []
    path = "".join(c if c.isprintable() else "?" for c in str(session.cwd))
    prefix = "cwd: " if ascii_only else ""
    if display_width(prefix + path) > width:
        # 保留路径尾部，方便辨认同一父目录下的不同项目。
        prefix += "..."
        tail = ""
        for char in reversed(path):
            if display_width(prefix + char + tail) > width:
                break
            tail = char + tail
        path = tail
    if ascii_only:
        status = f"mode {session.permission_mode} | timeout {session.command_timeout}s"
    else:
        status = f"权限 {session.permission_mode} · 超时 {session.command_timeout} 秒"
    if session.verbose:
        status += "  -v"
    if not ascii_only and display_width(status) > width:
        status = f"{session.permission_mode} · {session.command_timeout}s" + ("  -v" if session.verbose else "")
    return _wrap_cjk(prefix + path, width) + _wrap(status, width)


def welcome(theme, columns, session=None):
    width = min(MAX_WIDTH, columns - 1)
    if not theme.color or not theme.unicode or width < MIN_WIDTH:
        return _plain(theme, columns, session)

    def accent(text):
        return theme.styled(text, fg=TITLE_COLOR, bold=True)

    def muted(text):
        return theme.styled(text, fg=HINT_COLOR)

    def border(text):
        return theme.styled(text, fg=BAR_COLOR)

    # 两侧外框、中线及右侧两格内边距共占五列。
    left = max(28, width * 38 // 100)
    right = width - left - 5
    brand = [_center("欢迎回来！", left, accent), " " * left]
    pad = (left - POMI_WIDTH) // 2
    for row in _art(theme):
        brand.append(" " * pad + row + " " * (left - pad - POMI_WIDTH))

    section = [_center(line, right, lambda s: _motto(theme, s)) for line in _wrap(MOTTO, right)]
    section.append(_center(MOTTO_CN, right, lambda s: theme.styled(
        s, fg=MOTTO_CN_COLOR, bold=True, italic=True)))
    section.append(border("─" * right))
    section.append(accent("快捷操作") + " " * (right - 8))
    for key, action in (("/help", "查看命令和会话设置"), ("/exit", "退出会话"), ("Ctrl+C", "中断并退出")):
        section.append(accent(key.ljust(9)) + muted(action) + " " * (right - 9 - display_width(action)))

    if session is not None:
        if len(section) == 7:
            section.append(" " * right)
        section.append(border("─" * right))
        for line in _session_lines(session, right):
            section.append(muted(line) + " " * (right - display_width(line)))

    name, version = f" {TITLE}", f" v{__version__} "
    lines = [border("╭──") + accent(name) + muted(version)
             + border("─" * (width - display_width(name + version) - 4) + "╮")]
    wall = border("│")
    for i in range(max(len(brand), len(section))):
        a = brand[i] if i < len(brand) else " " * left
        b = section[i] if i < len(section) else " " * right
        lines.append(f"{wall}{a}{wall} {b} {wall}")
    lines.append(border("╰" + "─" * (width - 2) + "╯"))
    return lines


def _plain(theme, columns, session):
    """Unicode 不可用时只保留三行文案和快捷提示，不画像素和框线。"""
    usable = max(1, columns - 1)
    try:
        (MOTTO_CN + "".join(HINT_PARTS)).encode(theme.encoding)
    except UnicodeEncodeError:
        chinese, hints = [], _hint_texts(usable, ("/help", "/exit", "Ctrl+C"))
    else:
        chinese, hints = _wrap_cjk(MOTTO_CN, usable), _hint_texts(usable)
    blocks = ((_wrap(TITLE, usable), lambda text: theme.styled(text, fg=TITLE_COLOR, bold=True)),
              (_wrap(MOTTO, usable), lambda text: _motto(theme, text)),
              (chinese,
               lambda text: theme.styled(text, fg=MOTTO_CN_COLOR, bold=True, italic=True)))
    lines = []
    for texts, paint in blocks:
        for text in texts:
            width = display_width(text)
            lines.append(" " * max(0, (usable - width) // 2) + paint(text))
    lines.append("")
    details = _session_lines(session, usable, ascii_only=not chinese)
    for text in [*details, *hints]:
        text = text.encode(theme.encoding, errors="replace").decode(theme.encoding)
        lines.append(" " * max(0, (usable - display_width(text)) // 2)
                     + theme.styled(text, fg=HINT_COLOR))
    return lines


def _art(theme):
    """每两行像素合成一行半块，上格作前景、下格作背景。"""
    grid = pixels()
    lines = []
    for index in range(0, len(grid), 2):
        top_row, bottom_row = grid[index], grid[index + 1]
        cells = []
        for column in range(len(top_row)):
            top, bottom = top_row[column], bottom_row[column]
            if top and bottom:
                cells.append(theme.styled("▀", fg=top, bg=bottom))
            elif top:
                cells.append(theme.styled("▀", fg=top))
            elif bottom:
                cells.append(theme.styled("▄", fg=bottom))
            else:
                cells.append(" ")
        lines.append("".join(cells))
    return lines


def _motto(theme, text):
    """整行斜体，只有小写单词 promise 加粗并换成强调色。"""
    parts = []
    for index, word in enumerate(text.split(" ")):
        if index:
            parts.append(theme.styled(" ", fg=MOTTO_COLOR, italic=True))
        if word == MOTTO_WORD:
            parts.append(theme.styled(word, fg=MOTTO_WORD_COLOR, bold=True, italic=True))
        else:
            parts.append(theme.styled(word, fg=MOTTO_COLOR, italic=True))
    return "".join(parts)


def _hint_texts(room, parts=HINT_PARTS):
    """快捷提示放不下时按命令分行，不丢字。"""
    room = max(1, room)
    for gap in ("    ", "  ", " "):
        hint = gap.join(parts)
        if display_width(hint) <= room:
            return [hint]
    lines = []
    for part in parts:
        lines.extend(_wrap(part, room))
    return lines


def _wrap(text, width):
    """按词折行，单个词超过宽度时才按字符硬拆。"""
    width = max(1, width)
    lines, current = [], []
    for word in text.split(" "):
        if current and display_width(" ".join(current + [word])) > width:
            lines.append(" ".join(current))
            current = [word]
        else:
            current.append(word)
    if current:
        lines.append(" ".join(current))
    wrapped = []
    for line in lines or [""]:
        wrapped.extend([line] if display_width(line) <= width else _hard_split(line, width))
    return wrapped


def _wrap_cjk(text, width):
    """中文没有空格，按显示宽度断行。"""
    width = max(1, width)
    lines, current, used = [], "", 0
    for char in text:
        step = display_width(char)
        if current and used + step > width:
            lines.append(current)
            current, used = "", 0
        current += char
        used += step
    return lines + ([current] if current else []) or [""]


def _hard_split(text, width):
    return _wrap_cjk(text, width)
