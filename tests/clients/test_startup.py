from io import StringIO
import re

import pytest

from promise_pi.clients.cli import console_input, startup
from promise_pi.clients.cli.renderer import TerminalRenderer
from promise_pi.clients.cli.theme import display_width


@pytest.fixture
def renderer(monkeypatch):
    stream = StringIO()
    stream.isatty = lambda: True
    monkeypatch.setenv("ANSICON", "1")
    monkeypatch.setenv("TERM", "xterm")
    monkeypatch.delenv("NO_COLOR", raising=False)
    result = TerminalRenderer(stream=stream)
    result.theme.unicode = True
    return result


def test_resize_during_first_task(renderer, monkeypatch):
    keys = iter(["甲", "乙", "left", None, None, None, "中", "\r"])
    sizes = iter([(120, 25)] * 3 + [(73, 24), (55, 20), (120, 25)] + [(120, 25)] * 2)
    monkeypatch.setattr(console_input, "keys", lambda: keys)
    monkeypatch.setattr(startup, "interactive_size", lambda _: next(sizes))
    assert startup.first_task(renderer, None, (120, 25)) == "甲中乙"
    screen, history = renderer.stream.getvalue().split("\x1b[?1049l")
    assert screen.startswith("\x1b[?1049h") and "╭" not in history
    assert history.endswith("甲中乙\n")
    frames = screen.split("\x1b[2J")[1:]
    assert len(frames) == 4
    for raw, width in zip(frames, (120, 73, 55, 120)):
        banner = re.sub(r"\x1b\[[0-9;]*m", "", raw.split("\x1b[2K")[0])
        assert ("╭" in banner) == (width != 55)
        assert display_width(banner.splitlines()[0]) < width
        if width in (73, 55):
            assert "甲乙" in raw and ";12H" in raw


@pytest.mark.parametrize("key,error", [("\x03", KeyboardInterrupt), ("\x04", EOFError)])
def test_small_screen_and_cleanup(renderer, monkeypatch, key, error):
    monkeypatch.setattr(console_input, "keys", lambda: iter([key]))
    monkeypatch.setattr(startup, "interactive_size", lambda _: (70, 4))
    with pytest.raises(error):
        startup.first_task(renderer, None, (70, 4))
    out = renderer.stream.getvalue()
    assert "╭" not in out and "promise>" in out and out.endswith("\x1b[?1049l")


def test_long_input_scrolls_without_losing_cursor(renderer):
    text = "前" * 50 + "a后"
    for columns in (25, 60, 120):
        line, col = startup._input_line(renderer, columns, text, 51)
        visible = re.sub(r"\x1b\[[0-9;]*m", "", line)
        assert display_width(visible) < columns
        assert display_width(visible.split("a")[0]) + 2 == col


@pytest.mark.parametrize('suffix', ['', '继续输入', 'abc', '🦫'])
def test_chinese_first_task_submits_after_two_characters(renderer, monkeypatch, suffix):
    def events():
        for part in ("你好", suffix):
            raw = part.encode("utf-16-le")
            for i in range(0, len(raw), 2):
                unit = int.from_bytes(raw[i:i + 2], "little")
                if 0xD800 <= unit <= 0xDFFF:
                    yield console_input._KeyEvent(True, 1, 18, 0, 0, 0)
                    yield console_input._KeyEvent(False, 1, 18, 0, unit, 0)
                else:
                    yield console_input._KeyEvent(True, 1, 0, 0, unit, 0)
                    yield console_input._KeyEvent(False, 1, 0, 0, unit, 0)
            yield None
        yield console_input._KeyEvent(True, 1, 13, 0, 13, 0)
        pytest.fail("回车之后不应再读下一条输入")

    monkeypatch.setattr(console_input, "_events", events)
    monkeypatch.setattr(startup, "interactive_size", lambda _: (120, 25))
    assert startup.first_task(renderer, None, (120, 25)) == "你好" + suffix


def test_followup_wrap_and_backspace(renderer, monkeypatch):
    from promise_pi.clients.cli import app

    monkeypatch.setattr(app, "interactive_size", lambda _: (15, 3))
    monkeypatch.setattr(startup, "interactive_size", lambda _: (15, 3))
    keys = [*"甲乙a中", "\b", "文", "left", "\b", "delete", "好", "\r"]
    monkeypatch.setattr(console_input, "keys", lambda: iter(keys))
    assert app._read_task(renderer) == "甲乙好"
    out = renderer.stream.getvalue()
    assert "甲乙a\n中\x1b[3G" in out
    assert "\r\x1b[1A\x1b[J" + renderer.prompt + "甲乙a\x1b[15G" in out
    assert out.endswith(renderer.prompt + "甲乙好\n")
    assert "\x1b[2J" not in out and "\x1b[?1049" not in out


def test_followup_taller_than_window(renderer, monkeypatch):
    text = "abc中文" * 12
    keys = [*text, "home", "首", "end", "\b", "尾", "\r"]
    monkeypatch.setattr(console_input, "keys", lambda: iter(keys))
    monkeypatch.setattr(startup, "interactive_size", lambda _: (16, 2))
    expected = "首" + text[:-1] + "尾"
    assert startup.next_task(renderer, (16, 2)) == expected
    out = renderer.stream.getvalue()
    assert out.endswith(renderer.prompt + expected + "\n")
    assert set(re.findall(r"\x1b\[(\d+)A", out)) == {"1"}
