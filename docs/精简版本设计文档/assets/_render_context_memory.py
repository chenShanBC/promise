"""Render the Promise-Agent context/memory system architecture diagram."""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


ROOT = Path(__file__).resolve().parent
OUT = ROOT / "context-memory-system.png"

W, H = 1920, 1240
BG = "#F5F7FB"
PANEL = "#FFFFFF"
PANEL_BORDER = "#DCE4EF"
SHADOW = "#E5EAF2"
TITLE = "#172033"
SUBTITLE = "#5B6B82"
TEXT = "#273449"
MUTED = "#6B7A90"

FONT_REGULAR = "C:/Windows/Fonts/msyh.ttc"
FONT_BOLD = "C:/Windows/Fonts/msyhbd.ttc"

F_TITLE = ImageFont.truetype(FONT_BOLD, 46)
F_SUBTITLE = ImageFont.truetype(FONT_REGULAR, 22)
F_PANEL_TITLE = ImageFont.truetype(FONT_BOLD, 28)
F_PANEL_SUB = ImageFont.truetype(FONT_REGULAR, 18)
F_CARD_TITLE = ImageFont.truetype(FONT_BOLD, 21)
F_CARD_BODY = ImageFont.truetype(FONT_REGULAR, 18)
F_SMALL = ImageFont.truetype(FONT_REGULAR, 16)
F_TINY = ImageFont.truetype(FONT_REGULAR, 15)
F_CHIP = ImageFont.truetype(FONT_BOLD, 18)
F_BADGE = ImageFont.truetype(FONT_BOLD, 18)

img = Image.new("RGB", (W, H), BG)
draw = ImageDraw.Draw(img)


def rounded(box, radius=22, fill=PANEL, border=PANEL_BORDER, width=2, shadow=True, shadow_offset=5):
    x1, y1, x2, y2 = box
    if shadow:
        draw.rounded_rectangle((x1, y1 + shadow_offset, x2, y2 + shadow_offset), radius=radius, fill=SHADOW)
    draw.rounded_rectangle(box, radius=radius, fill=fill, outline=border, width=width)


def card(box, title, lines, fill, border, title_color, body_color=TEXT, title_font=F_CARD_TITLE, body_font=F_CARD_BODY, pad=18, line_gap=26, title_gap=31):
    rounded(box, radius=18, fill=fill, border=border, width=2, shadow=False)
    x1, y1, _, _ = box
    draw.text((x1 + pad, y1 + 14), title, font=title_font, fill=title_color)
    y = y1 + 14 + title_gap
    for line in lines:
        draw.text((x1 + pad, y), line, font=body_font, fill=body_color)
        y += line_gap


def panel(box, title, subtitle):
    rounded(box, radius=26, fill=PANEL, border=PANEL_BORDER, width=2, shadow=True, shadow_offset=7)
    x1, y1, _, _ = box
    draw.text((x1 + 28, y1 + 20), title, font=F_PANEL_TITLE, fill=TITLE)
    draw.text((x1 + 28, y1 + 60), subtitle, font=F_PANEL_SUB, fill=MUTED)
    draw.line((x1 + 24, y1 + 93, box[2] - 24, y1 + 93), fill="#E7EDF6", width=2)


def arrow_head(points, color, width=4, head_len=17, head_width=13):
    (x1, y1), (x2, y2) = points[-2], points[-1]
    angle = math.atan2(y2 - y1, x2 - x1)
    left = (x2 - head_len * math.cos(angle) + head_width * math.sin(angle), y2 - head_len * math.sin(angle) - head_width * math.cos(angle))
    right = (x2 - head_len * math.cos(angle) - head_width * math.sin(angle), y2 - head_len * math.sin(angle) + head_width * math.cos(angle))
    draw.polygon([(x2, y2), left, right], fill=color)


def arrow(points, color="#6F8199", width=4, dashed=False):
    if dashed:
        for (x1, y1), (x2, y2) in zip(points, points[1:]):
            length = math.hypot(x2 - x1, y2 - y1)
            if length == 0:
                continue
            dash, gap = 12, 8
            distance = 0.0
            while distance < length:
                start = distance / length
                end = min(distance + dash, length) / length
                draw.line((x1 + (x2 - x1) * start, y1 + (y2 - y1) * start, x1 + (x2 - x1) * end, y1 + (y2 - y1) * end), fill=color, width=width)
                distance += dash + gap
    else:
        draw.line(points, fill=color, width=width, joint="curve")
    arrow_head(points, color, width=width)
    for x, y in points[1:-1]:
        r = width // 2
        draw.ellipse((x - r, y - r, x + r, y + r), fill=color)


def label(text, x, y, fill="#FFFFFF", color=MUTED, font=F_TINY, pad_x=8, pad_y=4):
    box = draw.textbbox((x, y), text, font=font)
    draw.rounded_rectangle((box[0] - pad_x, box[1] - pad_y, box[2] + pad_x, box[3] + pad_y), radius=8, fill=fill)
    draw.text((x, y), text, font=font, fill=color)


# Header
draw.text((58, 38), "Promise-Agent 上下文记忆系统", font=F_TITLE, fill=TITLE)
draw.text((62, 104), "三层平面：模型可见上下文 · 原始日志 · 长期记忆", font=F_SUBTITLE, fill=SUBTITLE)
rounded((1560, 48, 1860, 98), radius=16, fill="#EAF3FF", border="#86B7F2", width=2, shadow=False)
draw.text((1583, 58), "总体设计 v1", font=F_BADGE, fill="#245A9E")

# Panels
A = (50, 180, 590, 960)
B = (630, 180, 1250, 960)
C = (1290, 180, 1870, 960)
panel(A, "① 上下文平面", "模型每次实际看到的内容")
panel(B, "② 执行与日志平面", "模型、工具与原始证据")
panel(C, "③ 长期记忆平面", "跨会话的偏好、事实、决策与经历")

# Panel A cards
card((80, 280, 560, 400), "L0 固定注入（不可压缩）", ["系统提示 · 项目说明", "当前目标 · 用户约束 · 工具定义"], "#FFF3E6", "#F2B27A", "#9A5B20")
card((80, 430, 560, 560), "L2 压缩检查点", ["结构化摘要 JSON", "covers step / turn 范围", "来源 event 引用"], "#EAF3FF", "#86B7F2", "#245A9E", title_gap=30, line_gap=25)
card((80, 590, 560, 730), "L1 工作上下文", ["最近完整 step 原文", "当前 pending 工具批次", "工具调用 / 结果必须成对"], "#EAF8EF", "#7FC79F", "#1F6B45", title_gap=30, line_gap=27)
card((80, 760, 560, 880), "预算与触发", ["trigger · retain · target", "输出预留 · headroom · 安全余量"], "#F4EEFF", "#B79AE8", "#5E3A9E", title_gap=30, line_gap=27)

# Panel B cards
card((660, 280, 1220, 380), "Context Builder", ["固定注入 + 检查点 + 最近上下文 + 核心记忆"], "#E8F0FF", "#6A9BEA", "#245A9E", title_gap=31, line_gap=27)
card((660, 430, 900, 530), "Model", ["主模型请求"], "#FFF7E0", "#E9C96A", "#85611A")
card((980, 430, 1220, 530), "Tools", ["read · write · edit · shell"], "#EAF8EF", "#7FC79F", "#1F6B45")
card((660, 570, 1220, 710), "L3 原始日志（唯一真相源）", ["events · messages · tool_calls · 工具回执", "append-only · 不改写 · 可检索"], "#F4F6F9", "#AAB7C8", "#425066", title_gap=31, line_gap=27)
card((660, 750, 920, 890), "Prune / Compaction", ["先裁剪超长工具结果", "再摘要 / 溢出恢复", "收缩校验 · 失败回退"], "#EAF3FF", "#86B7F2", "#245A9E", title_gap=30, line_gap=26)
card((960, 750, 1220, 890), "Recall / --recall", ["按关键词 / step 回查原文", "摘要与记忆不能替代证据"], "#F4F6F9", "#AAB7C8", "#425066", title_gap=30, line_gap=27)

# Panel C cards
rounded((1320, 280, 1840, 520), radius=18, fill="#FFF0F3", border="#E58BA0", width=2, shadow=False)
draw.text((1338, 294), "L4 长期记忆", font=F_CARD_TITLE, fill="#9A2740")
subboxes = [
    ((1340, 342, 1820, 396), "USER   用户偏好 · 明确写入 · 常驻小摘要"),
    ((1340, 406, 1820, 460), "PROJECT   项目决策 · 代码事实 · 工作区隔离"),
    ((1340, 470, 1820, 504), "GLOBAL   通用事实 · 失败教训 · 按需检索"),
]
for i, (box, text) in enumerate(subboxes[:2]):
    rounded(box, radius=12, fill="#FFFFFF", border="#F0B7C4", width=1, shadow=False)
    draw.text((box[0] + 12, box[1] + 15), text, font=F_SMALL, fill="#7E2B40")
rounded(subboxes[2][0], radius=12, fill="#FFFFFF", border="#F0B7C4", width=1, shadow=False)
draw.text((subboxes[2][0][0] + 12, subboxes[2][0][1] + 7), subboxes[2][1], font=F_SMALL, fill="#7E2B40")

card((1320, 550, 1840, 660), "L5 情景记忆", ["session / task episode", "按任务 / 日期检索，不自动提升为长期事实"], "#F4EEFF", "#B79AE8", "#5E3A9E", title_gap=30, line_gap=26)
card((1320, 690, 1840, 830), "写入策略", ["用户明确 / 审核后的候选 / 导入", "版本 · 墓碑 · 去重 · 来源", "安全扫描 · 项目隔离 · 单写者"], "#FFF9E7", "#E9C96A", "#85611A", title_gap=30, line_gap=26)
card((1320, 860, 1840, 940), "L6 长期记忆检索 / 激活", ["memory_search / memory_get · 按需注入"], "#E8F0FF", "#6A9BEA", "#245A9E", title_gap=28, line_gap=24)

# Input bus from A cards to Context Builder
ARROW = "#6F8199"
CHECK = "#4F8FEA"
MEM = "#3A9E6E"
EPI = "#8B6BC7"
bus_x = 610
for y in (340, 495, 660, 820):
    draw.line((560, y, bus_x, y), fill=ARROW, width=3)
draw.line((bus_x, 320, bus_x, 820), fill=ARROW, width=3)
arrow([(bus_x, 320), (660, 320)], ARROW, width=3)

# Core memory injection
arrow([(1320, 315), (1220, 315)], MEM, width=4)
label("核心记忆", 1230, 286, color=MEM)

# Raw log -> episode
arrow([(1220, 645), (1315, 610)], EPI, width=4)

# Checkpoint write
arrow([(660, 835), (600, 835), (600, 450), (560, 450)], CHECK, width=4)
label("写检查点", 480, 405, color=CHECK)

# Main execution flow
arrow([(780, 380), (780, 430)], ARROW, width=4)
arrow([(900, 480), (980, 480)], ARROW, width=4)
label("tool calls", 908, 438, color=ARROW)
arrow([(1100, 530), (1100, 570)], ARROW, width=4)
label("回执", 1112, 536, color=ARROW)
arrow([(810, 710), (792, 750)], ARROW, width=4)
arrow([(1090, 710), (1092, 750)], ARROW, width=4)

# Bottom principles band
rounded((50, 990, 1870, 1170), radius=24, fill="#FFFFFF", border=PANEL_BORDER, width=2, shadow=True, shadow_offset=5)
draw.text((80, 1002), "核心原则", font=F_PANEL_TITLE, fill=TITLE)
chips = [
    ("原文不改写", "#EAF8EF", "#7FC79F", "#1F6B45"),
    ("先裁剪，再摘要", "#EAF3FF", "#86B7F2", "#245A9E"),
    ("固定内容 / 工具对不破坏", "#FFF3E6", "#F2B27A", "#9A5B20"),
    ("记忆写入保守、版本化", "#FFF0F3", "#E58BA0", "#9A2740"),
    ("关键词检索优先，向量后置", "#F4EEFF", "#B79AE8", "#5E3A9E"),
]
x = 80
for text, fill, border, color in chips:
    width = draw.textlength(text, font=F_CHIP) + 36
    rounded((x, 1058, x + width, 1110), radius=16, fill=fill, border=border, width=2, shadow=False)
    draw.text((x + 18, 1067), text, font=F_CHIP, fill=color)
    x += width + 18

# Footer
draw.text((80, 1190), "详细设计：docs/精简版本设计文档/03、Promise-Agent-上下文记忆系统设计.md", font=F_TINY, fill=MUTED)
draw.text((1270, 1190), "箭头：灰 = 输入 / 执行   蓝 = 写检查点   绿 = 核心记忆   紫 = episode", font=F_TINY, fill=MUTED)

OUT.parent.mkdir(parents=True, exist_ok=True)
img.save(OUT, "PNG")
print(OUT)
