"""Windows 首屏独占临时缓冲区，避免历史中的边框随窗口折行。"""

import os
import sys

from .banner import PROMPT_TEXT, welcome
from .theme import display_width


def interactive_size(renderer):
    if (os.name != "nt" or not renderer.theme.color or not renderer.theme.unicode
            or not sys.stdin.isatty() or renderer.stream is not sys.__stdout__):
        return None
    try:
        return os.get_terminal_size(renderer.stream.fileno())
    except (ValueError, OSError):
        return None


def _input_line(renderer, columns, text, cursor):
    room = max(1, columns - 1)
    prompt = renderer.prompt if room > len(PROMPT_TEXT) + 2 else ""
    available = room - (len(PROMPT_TEXT) + 1 if prompt else 0)
    # 长输入按光标位置水平滚动。窗口变化只改视口，不改缓冲区。
    start, used = cursor, 0
    while start and used + display_width(text[start - 1]) <= available:
        start -= 1
        used += display_width(text[start])
    end, span = cursor, used
    while end < len(text) and span + display_width(text[end]) <= available:
        span += display_width(text[end])
        end += 1
    col = room - available + used + 1
    return prompt + text[start:end], min(columns, col)


def _edit(renderer, size, draw):
    from .console_input import keys

    events = keys()
    text, cursor, previous = "", 0, None
    while True:
        current = (size, text, cursor)
        if current != previous:
            draw(size, text, cursor)
            renderer.stream.flush()
            previous = current
        key = next(events)
        size = interactive_size(renderer) or size
        if key is None:
            continue
        if key in ("\r", "\n"):
            task = text.lstrip("\ufeff").strip()
            if task:
                return text
            text, cursor = "", 0
        elif key == "\x03":
            raise KeyboardInterrupt
        elif key in ("\x04", "\x1a") and not text:
            raise EOFError
        elif key == "left":
            cursor = max(0, cursor - 1)
        elif key == "right":
            cursor = min(len(text), cursor + 1)
        elif key == "home":
            cursor = 0
        elif key == "end":
            cursor = len(text)
        elif key == "delete":
            text = text[:cursor] + text[cursor + 1:]
        elif key == "\b" and cursor:
            text = text[:cursor - 1] + text[cursor:]
            cursor -= 1
        elif key == "\x1b":
            text, cursor = "", 0
        elif len(key) == 1 and key.isprintable():
            text = text[:cursor] + key + text[cursor:]
            cursor += 1


def first_task(renderer, session, size):
    """首条任务保留欢迎屏和水平滚动的单行输入框。"""
    write = renderer.stream.write
    previous_size, row = None, 1

    def draw(size, text, cursor):
        nonlocal previous_size, row
        prefix = ""
        if size != previous_size:
            previous_size = size
            columns, height = size
            lines = welcome(renderer.theme, columns, session) if columns >= 20 else []
            if len(lines) >= height:
                lines = []
            row = len(lines) + 1
            prefix = "\x1b[H\x1b[2J" + "\n".join(lines)
        line, col = _input_line(renderer, size[0], text, cursor)
        write(f"{prefix}\x1b[{row};1H\x1b[2K{line}\x1b[{row};{col}H")

    try:
        write("\x1b[?1049h")
        text = _edit(renderer, size, draw)
    finally:
        write("\x1b[?1049l")
        renderer.stream.flush()
    print(renderer.prompt + text, file=renderer.stream, flush=True)
    return text.lstrip("\ufeff").strip()


def _input_rows(renderer, columns, text, cursor):
    # 留出末列，避免终端自行折行后再执行一次换行。
    limit = max(1, columns - 1)
    prompt_width = display_width(PROMPT_TEXT) + 1
    used = prompt_width if limit >= prompt_width + 2 else 0
    rows = [renderer.prompt if used else ""]
    for index, char in enumerate(text):
        width = display_width(char)
        if used and used + width > limit:
            rows.append("")
            used = 0
        if index == cursor:
            position = len(rows) - 1, used + 1
        rows[-1] += char
        used += width
    if cursor == len(text):
        position = len(rows) - 1, min(columns, used + 1)
    return rows, position


def next_task(renderer, size):
    """在主屏编辑追问。用换行推动屏幕滚动，只从输入区起点开始重绘。"""
    offset = 0
    write = renderer.stream.write

    def rewind():
        return "\r" + (f"\x1b[{offset}A" if offset else "") + "\x1b[J"

    def draw(size, text, cursor):
        nonlocal offset
        columns, height = size
        rows, (row, col) = _input_rows(renderer, columns, text, cursor)
        start = max(0, row - height + 1)
        visible = rows[start:start + height]
        frame = rewind() + "\n".join(visible)
        offset = row - start
        up = len(visible) - 1 - offset
        if up:
            frame += f"\x1b[{up}A"
        write(frame + f"\x1b[{col}G")

    text = _edit(renderer, size, draw)
    # 提交时把超出视口的内容也留在滚动历史中。
    print(rewind() + renderer.prompt + text, file=renderer.stream, flush=True)
    return text.lstrip("\ufeff").strip()
