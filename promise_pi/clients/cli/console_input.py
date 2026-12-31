"""Windows 首屏输入：等待控制台记录，直接读 UTF-16，避免混用窄字符探测与宽字符读取。"""

import ctypes
from ctypes import wintypes
import sys


class _KeyEvent(ctypes.Structure):
    _fields_ = [("down", wintypes.BOOL), ("repeat", wintypes.WORD),
                ("virtual", wintypes.WORD), ("scan", wintypes.WORD),
                ("unit", wintypes.WORD), ("state", wintypes.DWORD)]


class _Event(ctypes.Union):
    # INPUT_RECORD 联合体的最大成员为 16 字节的鼠标记录。
    _fields_ = [("key", _KeyEvent), ("raw", ctypes.c_byte * 16)]


class _Record(ctypes.Structure):
    _fields_ = [("kind", wintypes.WORD), ("event", _Event)]


_NAVIGATION = {0x25: "left", 0x27: "right", 0x24: "home", 0x23: "end",
               0x2E: "delete", 0x0D: "\r", 0x08: "\b", 0x1B: "\x1b"}


def _events():
    import msvcrt

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdin.fileno()))
    record, count = _Record(), wintypes.DWORD()
    while True:
        # 定期返回主线程处理窗口缩放和 Ctrl+C。逐条读，不吞掉回车后的输入。
        status = kernel.WaitForSingleObject(handle, 50)
        if status == 258:  # WAIT_TIMEOUT
            yield None
            continue
        if status != 0 or not kernel.ReadConsoleInputW(
                handle, ctypes.byref(record), 1, ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        if count.value and record.kind == 1:  # KEY_EVENT
            yield record.event.key
        else:
            yield None


def keys():
    high = None
    for event in _events():
        if event is None:
            yield None
            continue
        unit = event.unit
        # ConPTY 也会把组合输入的字符放在 Alt 松开事件里。
        if not event.down and not (event.virtual == 0x12 and unit):
            continue
        if not unit:
            key = _NAVIGATION.get(event.virtual)
        elif 0xD800 <= unit <= 0xDBFF:
            high = unit
            continue
        elif 0xDC00 <= unit <= 0xDFFF:
            if high is None:
                continue
            key = chr(0x10000 + ((high - 0xD800) << 10) + unit - 0xDC00)
            high = None
        else:
            high = None
            key = chr(unit)
        for _ in range(max(1, event.repeat)):
            yield key
