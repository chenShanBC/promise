"""B3 参考图的 Pomi 像素原稿。

25 列 × 18 行，每格对应原图 14 × 14 像素，点号是透明格。
数据只在本模块保存一份，渲染与测试都从这里取色。
"""

POMI_WIDTH = 25
POMI_HEIGHT = 18

POMI_ROWS = (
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

PALETTE = {
    "h": (0xCE, 0xB6, 0xFF),
    "p": (0xAF, 0x87, 0xFF),
    "s": (0x89, 0x5A, 0xDD),
    "d": (0x62, 0x3E, 0xAC),
    "k": (0x19, 0x13, 0x26),
    "b": (0xFF, 0xA5, 0xC8),
    "l": (0xE1, 0xCB, 0xFF),
    "w": (0xFF, 0xFC, 0xFF),
}


def pixels():
    """展开为 RGB 或 None（透明格）。"""
    return tuple(tuple(PALETTE.get(char) for char in row) for row in POMI_ROWS)
