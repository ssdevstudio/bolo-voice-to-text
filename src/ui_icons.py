"""Crisp line icons drawn with Pillow (4× supersampled, then downscaled).

Unicode glyphs (⌂ ⧖ ◉ ⚙) render differently on every font and look uneven;
these are drawn once per (name, colour, size) and cached as CTkImages.
"""

from __future__ import annotations

import math
from functools import lru_cache

import customtkinter as ctk
from PIL import Image, ImageDraw

_S = 4  # supersampling factor


def _hex(c: str) -> tuple[int, int, int, int]:
    c = c.lstrip("#")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255


def _draw(name: str, color: str, px: int) -> Image.Image:
    n = px * _S
    img = Image.new("RGBA", (n, n), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    col = _hex(color)
    w = max(2, round(n * 0.085))  # stroke width
    u = n / 24.0  # 24-unit grid, like common icon sets

    def P(*pts):
        return [(x * u, y * u) for x, y in pts]

    def line(*pts):
        d.line(P(*pts), fill=col, width=w, joint="curve")
        for x, y in pts:  # round caps
            r = w / 2
            d.ellipse((x * u - r, y * u - r, x * u + r, y * u + r), fill=col)

    def rrect(x0, y0, x1, y1, r):
        d.rounded_rectangle((x0 * u, y0 * u, x1 * u, y1 * u), radius=r * u, outline=col, width=w)

    def circle(cx, cy, r, fill=False):
        box = ((cx - r) * u, (cy - r) * u, (cx + r) * u, (cy + r) * u)
        if fill:
            d.ellipse(box, fill=col)
        else:
            d.ellipse(box, outline=col, width=w)

    if name == "home":
        line((3, 11), (12, 3.5), (21, 11))
        rrect(5.5, 9.5, 18.5, 20.5, 2)
        line((10, 20.5), (10, 15), (14, 15), (14, 20.5))
    elif name == "history":
        circle(12, 12, 8.5)
        line((12, 7.5), (12, 12), (15.5, 14))
    elif name == "meetings":
        circle(9, 8.5, 3.2)
        d.arc((2.5 * u, 13 * u, 15.5 * u, 26 * u), 180, 360, fill=col, width=w)
        circle(16.5, 9.5, 2.6)
        d.arc((12.5 * u, 14.5 * u, 22 * u, 24 * u), 200, 340, fill=col, width=w)
    elif name == "settings":
        cx = cy = 12
        for k in range(8):
            a = k * math.pi / 4
            x0, y0 = cx + 6.2 * math.cos(a), cy + 6.2 * math.sin(a)
            x1, y1 = cx + 9.2 * math.cos(a), cy + 9.2 * math.sin(a)
            line((x0, y0), (x1, y1))
        circle(12, 12, 6.2)
        circle(12, 12, 2.6)
    elif name == "mic":
        rrect(9, 3, 15, 14.5, 3)
        d.arc((5.5 * u, 6.5 * u, 18.5 * u, 18.5 * u), 0, 180, fill=col, width=w)
        line((12, 18.5), (12, 21.5))
        line((8.5, 21.5), (15.5, 21.5))
    elif name == "info":
        circle(12, 12, 9)
        line((12, 11), (12, 16.5))
        circle(12, 7.6, 1.3, fill=True)
    elif name == "copy":
        rrect(8.5, 8.5, 20, 20, 2)
        line((15.5, 4), (6, 4))
        d.arc((4 * u, 4 * u, 8 * u, 8 * u), 180, 270, fill=col, width=w)
        line((4, 6), (4, 15.5))
    elif name == "bolt":
        d.polygon(P((13, 2.5), (5, 13.5), (11, 13.5), (10, 21.5), (19, 9.5), (13, 9.5)), fill=col)
    elif name == "clock":
        circle(12, 12, 8.5)
        line((12, 7.5), (12, 12), (15, 12))
    elif name == "chat":
        rrect(3.5, 4.5, 20.5, 16.5, 4)
        line((8, 16.5), (7, 20.5), (12, 16.5))
    elif name == "chart":
        line((4, 20), (20, 20))
        for x, h in ((7, 9), (12, 14), (17, 6)):
            line((x, 20 - h), (x, 17))
    else:
        circle(12, 12, 8)
    return img.resize((px, px), Image.LANCZOS)


@lru_cache(maxsize=128)
def icon(name: str, color: str, size: int = 18) -> ctk.CTkImage:
    img = _draw(name, color, size * 2)  # 2× for high-DPI screens
    return ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))


@lru_cache(maxsize=32)
def pil_icon(name: str, color: str, px: int) -> Image.Image:
    return _draw(name, color, px)
