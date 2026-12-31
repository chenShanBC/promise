"""B3 欢迎界面：像素矩阵、配色、排版和降级。

像素原稿与调色板在本文件里独立抄录一份，避免用被测函数同时生成预期值和实际值。
"""

import re
from types import SimpleNamespace

import pytest

from promise_pi.clients.cli import banner
from promise_pi.clients.cli.theme import Theme, display_width

# B3 文档的 Pomi 原稿：25 列 × 18 行，点号透明。
B3_ROWS = (
    "..hhh........hhh.........",
    ".hppphhhhhhhhppph........",
    ".hpddphhhhhhpddph........",
    "..ppppppppppppps.........",
    ".ppppppppppppppps........",
    ".ppppppppppppppps........",
    ".ppkkkppppppkkkps........",
    "pppppppkkkkpppppps...ddd.",
    "ppbbplllkklllpbbps..dsssd",
    "ppppllllllllllppps.dssdsd",
    "spppllkkkkkkllppss.dsdsdd",
    ".spppkwwdwwkkppss.dsdssdd",
    "..sspkwwdwwkkpssd.dsdsdd.",
    "..ppssppppppssppsddssdd..",
    "..spppllllllpppssdssdd...",
    "..ssspllllllpsssdddd.....",
    "...spppllllpppss.........",
    "...dddd....dddd..........",
)
B3_PALETTE = {
    "h": (0xCE, 0xB6, 0xFF),
    "p": (0xAF, 0x87, 0xFF),
    "s": (0x89, 0x5A, 0xDD),
    "d": (0x62, 0x3E, 0xAC),
    "k": (0x19, 0x13, 0x26),
    "b": (0xFF, 0xA5, 0xC8),
    "l": (0xE1, 0xCB, 0xFF),
    "w": (0xFF, 0xFC, 0xFF),
}
SGR = re.compile(r"\x1b\[([0-9;]*)m")


class FakeTTY:
    """只模拟交互终端的外部特征：isatty、编码和可写流。"""

    def __init__(self, encoding="utf-8"):
        self.encoding = encoding

    def isatty(self):
        return True

    def fileno(self):
        raise OSError()

    def write(self, text):
        pass

    def flush(self):
        pass


def _theme(monkeypatch, *, truecolor=True, plain=False, encoding="utf-8"):
    monkeypatch.delenv("WT_SESSION", raising=False)
    for key in ("COLORTERM", "NO_COLOR"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("ANSICON", "1")          # 让 _ansi_supported 在 Windows 上也成立
    if truecolor:
        monkeypatch.setenv("COLORTERM", "truecolor")
    if plain:
        monkeypatch.setenv("NO_COLOR", "1")
    return Theme(FakeTTY(encoding))


def _strip(text):
    return SGR.sub("", text)


def _decode(raw):
    """把一行拆成 [(字符, 前景, 背景)]：默认前景/背景记为 None，宽字符占两列。"""
    cells, fg, bg, index = [], None, None, 0
    while index < len(raw):
        match = SGR.match(raw, index)
        if match:
            fg, bg = _apply(match.group(1), fg, bg)
            index = match.end()
            continue
        char = raw[index]
        index += 1
        cells.append((char, fg, bg))
        if display_width(char) == 2:
            cells.append(("", fg, bg))
    return cells


def _apply(codes, fg, bg):
    values = [int(code) for code in codes.split(";") if code] if codes else [0]
    index = 0
    while index < len(values):
        code = values[index]
        if code == 0:
            fg = bg = None
        elif code == 38 and values[index + 1] == 2:
            fg = tuple(values[index + 2:index + 5])
            index += 4
        elif code == 48 and values[index + 1] == 2:
            bg = tuple(values[index + 2:index + 5])
            index += 4
        index += 1
    return fg, bg


def _line_of(lines, text):
    return next(line for line in lines if text in line)


@pytest.mark.parametrize("columns", [69, 80, 120])
def test_half_block_art_matches_b3_reference(monkeypatch, columns):
    """逐格比对 450 个像素，含透明格、前景背景和样式恢复。"""
    theme = _theme(monkeypatch)
    lines = banner.welcome(theme, columns)
    left = _strip(lines[1]).split("│")[1]
    start = 1 + (display_width(left) - 25) // 2
    grid = [[None] * 25 for _ in range(18)]
    glyphs = set()
    for half in range(9):
        cells = _decode(lines[3 + half])
        assert cells[display_width(left) + 1] == ("│", banner.BAR_COLOR, None)
        for column in range(25):
            char, fg, bg = cells[start + column]
            glyphs.add(char)
            if char == "▀":
                top, bottom = fg, bg          # 上格作前景，下格作背景
            elif char == "▄":
                top, bottom = None, fg        # 只有下格，背景保持默认
                assert bg is None
            else:
                assert char == " " and bg is None   # 两格透明只留空格
                top, bottom = None, None
            grid[half * 2][column] = top
            grid[half * 2 + 1][column] = bottom

    assert glyphs == {"▀", "▄", " "}
    expected = [[B3_PALETTE.get(char) for char in row] for row in B3_ROWS]
    assert sum(len(row) for row in grid) == 450
    assert [(column, pixel) for row in grid for column, pixel in enumerate(row)] == \
           [(column, pixel) for row in expected for column, pixel in enumerate(row)]
    assert sum(pixel is None for row in expected for pixel in row) == \
           sum(char == "." for row in B3_ROWS for char in row) > 0


def test_welcome_text_uses_design_palette_and_styles(monkeypatch):
    theme = _theme(monkeypatch)
    lines = banner.welcome(theme, 155)
    plain = [_strip(line) for line in lines]

    assert plain[0].startswith("╭── Promise Coding Agent v")
    assert "\x1b[1;38;2;188;153;255m Promise Coding Agent\x1b[0m" in lines[0]
    assert "\x1b[3;38;2;247;242;255mGive\x1b[0m" in lines[1]
    assert "\x1b[1;3;38;2;192;149;255mpromise\x1b[0m" in lines[1]
    assert "\x1b[3;38;2;247;242;255mto\x1b[0m" in lines[1]
    assert "\x1b[1;3;38;2;223;202;255m但授其事，必见功成\x1b[0m" in lines[2]
    assert "─" * 55 in plain[3] and "快捷操作" in plain[4]
    assert plain[-1] == "╰" + "─" * 94 + "╯"
    assert [i for i, s in enumerate(plain) if "▀" in s] == list(range(3, 12))


def test_256_color_terminal_uses_approximate_palette(monkeypatch):
    theme = _theme(monkeypatch, truecolor=False)
    assert theme.color and not theme.truecolor
    out = "\n".join(banner.welcome(theme, 155))
    assert "38;2;" not in out and "48;2;" not in out
    assert "38;5;" in out and "48;5;" in out
    # 近似色落在 xterm-256 的标准色立方/灰阶索引区间。
    assert {int(code) for code in re.findall(r"38;5;(\d+)", out)} <= set(range(16, 256))
    assert theme.styled("x", fg=(255, 255, 255)).startswith("\x1b[38;5;231m")
    assert theme.styled("x", bg=(0, 0, 0)).startswith("\x1b[48;5;16m")


@pytest.mark.parametrize("columns", [160, 120, 100, 81, 80, 69, 68, 60, 40, 26])
def test_layout_fits_columns_and_centers_text(columns, monkeypatch):
    theme = _theme(monkeypatch)
    session = SimpleNamespace(cwd="D:/demo", permission_mode="workspace",
                              command_timeout=30, verbose=False)
    plain = [_strip(line) for line in banner.welcome(theme, columns, session)]
    assert all(display_width(row) < columns for row in plain)
    assert banner.TITLE in plain[0]
    if columns < 69:
        assert not any("│" in row or "▀" in row for row in plain)
        region = plain[1:]
    else:
        assert len(plain) == 13
        assert all(display_width(row) == min(96, columns - 1) for row in plain)
        assert all(row.count("│") == 3 for row in plain[1:-1])
        region = [row.split("│")[2] for row in plain[1:-1]]
        first = region.index(_line_of(region, "快捷操作")) + 1
        for i, key in enumerate(("/help", "/exit", "Ctrl+C"), first):
            assert region[i].strip().startswith(key)
    cn = region.index(_line_of(region, banner.MOTTO_CN))
    assert " ".join(row.strip() for row in region[:cn]) == banner.MOTTO
    assert all(key in " ".join(region[cn + 1:]) for key in ("/help", "/exit", "Ctrl+C"))
    for text in region[:cn + 1]:
        start = len(text) - len(text.lstrip())
        width = display_width(text) if columns >= 69 else columns - 1
        assert abs(start * 2 + display_width(text.strip()) - width) <= 1


def test_narrow_terminal_omits_pomi(monkeypatch):
    assert "▀" not in "\n".join(banner.welcome(_theme(monkeypatch), 20))


def test_no_color_degrades_to_plain_text(monkeypatch):
    theme = _theme(monkeypatch, plain=True)
    out = "\n".join(banner.welcome(theme, 155))
    assert "\x1b" not in out
    assert not any(char in out for char in "▀▄│─")
    assert "Promise Coding Agent" in out
    assert banner.MOTTO in out and "但授其事，必见功成" in out
    assert "/help 帮助    /exit 退出" in out


def test_non_utf8_stream_degrades_to_plain_text(monkeypatch):
    theme = _theme(monkeypatch, encoding="cp936")
    assert theme.color and not theme.unicode
    out = "\n".join(banner.welcome(theme, 155))
    assert not any(char in out for char in "▀▄│─")
    assert "Promise Coding Agent" in _strip(out)
    assert banner.MOTTO in _strip(out) and "但授其事，必见功成" in _strip(out)


def test_utf8_without_ansi_skips_unreadable_half_blocks(monkeypatch):
    monkeypatch.setattr("promise_pi.clients.cli.theme._ansi_supported", lambda stream: False)
    theme = _theme(monkeypatch)
    out = "\n".join(banner.welcome(theme, 155))
    assert banner.MOTTO_CN in out and banner.MOTTO in out
    assert not any(c in out for c in "\x1b▀▄│─")


def test_legacy_encoding_still_shows_commands(monkeypatch):
    theme = _theme(monkeypatch, encoding="cp1252")
    out = "\n".join(banner.welcome(theme, 100))
    out.encode("cp1252")
    assert banner.MOTTO in _strip(out) and "/help    /exit" in _strip(out)


@pytest.mark.parametrize("columns", [26, 60, 69, 80, 120, 160])
def test_session_details_fit_below_motto(columns, monkeypatch):
    session = SimpleNamespace(cwd="D:/" + "工作区/" * 18 + "项目", permission_mode="full",
                              command_timeout=75, verbose=True)
    lines = [_strip(line) for line in banner.welcome(_theme(monkeypatch), columns, session)]
    out = "\n".join(lines)
    assert all(display_width(line) < columns for line in lines)
    assert out.index(banner.MOTTO_CN) < out.index("...") < out.index("项目")
    assert "/help" in out
    status = "full · 75s  -v" if columns == 26 else "权限 full · 超时 75 秒  -v"
    assert status in out and "Ctrl+C" in out
