"""Floating status pill shown near the bottom of the screen while you dictate.

    ● Listening            ▁▃▅▇▅▃▁   0:07
    ● Hands-free · Esc     ▁▃▅▇▅▃▁   0:12
    ◌ Transcribing…
    ◌ Rewriting with AI…
    ✓ Inserted · 14 words

Runs on the GUI (Tk main) thread. The window never takes focus
(WS_EX_NOACTIVATE), so the app you are typing into stays active, and it is
click-through, so it never blocks the mouse. On Windows 11 the corners are
rounded by the compositor.
"""

from __future__ import annotations

import ctypes
import math
import sys
import time
import tkinter as tk
import tkinter.font as tkfont
from collections import deque
from collections.abc import Callable
from typing import Any

from . import config
from .i18n import tr

PILL = "#16161b"
TEXT = "#f4f4f6"
MUTED = "#8a8a96"
RED = config.ACCENT_COLOR
AMBER = "#f5a524"
VIOLET = "#a78bfa"
GREEN = "#22c55e"
BLUE = "#60a5fa"

W, H = 340, 48
BARS = 14

_STATES = {
    # state: (accent colour, title, shows timer+waveform, spinner)
    "listening": (RED, "Listening", True, False),
    "locked": (RED, "Hands-free", True, False),
    "processing": (AMBER, "Transcribing…", False, True),
    "rewriting": (VIOLET, "Rewriting with AI…", False, True),
    "done": (GREEN, "Inserted", False, False),
    "info": (BLUE, "", False, False),
    "error": (RED, "", False, False),
}


class RecordingOverlay:
    def __init__(self, master: Any, volume: Callable[[], float],
                 hands_free: Callable[[], bool] | None = None) -> None:
        self._volume = volume
        self._hands_free = hands_free or (lambda: False)
        self.win = tk.Toplevel(master)
        self.win.withdraw()
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=PILL)
        self.cv = tk.Canvas(self.win, width=W, height=H, bg=PILL, highlightthickness=0, bd=0)
        self.cv.pack()
        family = config.FONT_FAMILY or "Segoe UI"
        self.f_title = tkfont.Font(family=family, size=11, weight="bold")
        self.f_small = tkfont.Font(family=family, size=10)
        self.state = ""
        self.text = ""
        self._t0 = 0.0
        self._tick = 0
        self._levels: deque[float] = deque([0.0] * BARS, maxlen=BARS)
        self._smooth = 0.0
        self._anim: str | None = None
        self._hide_job: str | None = None
        self._styled = False

    # ── public API ─────────────────────────────────────────────────────────
    def show(self, state: str, text: str = "", hold_ms: int | None = None) -> None:
        """Show a state. ``hold_ms`` hides it again after that many ms."""
        self._notify_state(state)
        if not config.SHOW_OVERLAY or state not in _STATES:
            return
        recording = state in ("listening", "locked")
        if recording and self.state not in ("listening", "locked"):
            self._t0 = time.monotonic()
            self._levels.extend([0.0] * BARS)
        self.state, self.text = state, tr(text)
        if self._hide_job:
            self.win.after_cancel(self._hide_job)
            self._hide_job = None
        self._place()
        self.win.deiconify()
        if not self._styled:
            self._style_window()
        self.win.lift()
        if self._anim is None:
            self._frame()
        if hold_ms:
            self._hide_job = self.win.after(hold_ms, self.hide)

    def set_text(self, text: str) -> None:
        """Live preview words while listening."""
        if self.state in ("listening", "locked"):
            self.text = text

    def _notify_state(self, state: str) -> None:
        """Mirror the state to listeners (the tray tooltip), even with the pill off."""
        cb = getattr(self, "on_state", None)
        if cb:
            try:
                cb(state if state in ("listening", "locked", "processing", "rewriting") else "idle")
            except Exception:
                pass

    def hide(self) -> None:
        self._notify_state("idle")
        self.state = ""
        self._hide_job = None
        if self._anim:
            self.win.after_cancel(self._anim)
            self._anim = None
        self.win.withdraw()

    # ── window plumbing ────────────────────────────────────────────────────
    def _hwnd(self) -> int:
        return ctypes.windll.user32.GetParent(self.win.winfo_id()) or self.win.winfo_id()

    def _style_window(self) -> None:
        self._styled = True
        if sys.platform != "win32":
            return
        try:
            u32 = ctypes.windll.user32
            hwnd = self._hwnd()
            GWL_EXSTYLE = -20
            WS_EX_TOPMOST, WS_EX_TOOLWINDOW = 0x8, 0x80
            WS_EX_TRANSPARENT, WS_EX_LAYERED, WS_EX_NOACTIVATE = 0x20, 0x80000, 0x08000000
            ex = u32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            u32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex | WS_EX_TOPMOST | WS_EX_TOOLWINDOW
                               | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT | WS_EX_LAYERED)
            u32.SetLayeredWindowAttributes(hwnd, 0, 245, 0x2)  # LWA_ALPHA
            dwm = ctypes.windll.dwmapi
            pref = ctypes.c_int(2)  # DWMWCP_ROUND
            dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
            border = ctypes.c_uint(0x0030302A)  # COLORREF 0x00BBGGRR → #2a3030-ish
            dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border), 4)
        except Exception as e:
            print(f"[Overlay] styling failed: {e}")

    def _place(self) -> None:
        x = y = None
        if sys.platform == "win32":
            try:
                class RECT(ctypes.Structure):
                    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long),
                                ("r", ctypes.c_long), ("b", ctypes.c_long)]
                r = RECT()
                ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)  # work area
                x = r.l + (r.r - r.l - W) // 2
                y = r.b - H - 28
            except Exception:
                pass
        if x is None:
            x = (self.win.winfo_screenwidth() - W) // 2
            y = self.win.winfo_screenheight() - H - 80
        self.win.geometry(f"{W}x{H}+{x}+{y}")

    # ── drawing ────────────────────────────────────────────────────────────
    def _fit(self, text: str, font: tkfont.Font, width: int, keep_end: bool = False) -> str:
        if font.measure(text) <= width:
            return text
        while text and font.measure("…" + text if keep_end else text + "…") > width:
            text = text[1:] if keep_end else text[:-1]
        return ("…" + text) if keep_end else (text + "…")

    def _frame(self) -> None:
        self._anim = None
        if not self.state:
            return
        state = self.state
        if state == "listening" and self._hands_free():
            state = self.state = "locked"
        color, title, meter, spinner = _STATES[state]
        title = tr(title)
        self._tick += 1
        c = self.cv
        c.delete("all")
        cx, cy = 24, H // 2

        # status mark
        if spinner:
            a = (self._tick * 14) % 360
            c.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, outline="#2c2c34", width=2)
            c.create_arc(cx - 8, cy - 8, cx + 8, cy + 8, start=-a, extent=100,
                         style="arc", outline=color, width=2)
        elif state == "done":
            c.create_oval(cx - 9, cy - 9, cx + 9, cy + 9, fill=color, outline="")
            c.create_line(cx - 4, cy, cx - 1, cy + 3, cx + 5, cy - 4, fill=PILL, width=2,
                          capstyle="round", joinstyle="round")
        elif state == "error":
            c.create_oval(cx - 9, cy - 9, cx + 9, cy + 9, fill=color, outline="")
            c.create_text(cx, cy, text="!", fill=TEXT, font=self.f_title)
        else:
            p = (math.sin(self._tick * 0.18) + 1) / 2 if meter else 0.0
            r = 6 + p * 1.5
            if meter:
                halo = 10 + p * 3
                c.create_oval(cx - halo, cy - halo, cx + halo, cy + halo, fill="#3a1418", outline="")
            c.create_oval(cx - r, cy - r, cx + r, cy + r, fill=color, outline="")

        left = 44
        right = W - 16
        if meter:
            secs = int(time.monotonic() - self._t0)
            timer = f"{secs // 60}:{secs % 60:02d}"
            c.create_text(right, cy, text=timer, fill=MUTED, font=self.f_small, anchor="e")
            right -= self.f_small.measure("00:00") + 10
            # waveform from mic level
            vol = 0.0
            try:
                vol = min(1.0, float(self._volume()) / 2500.0)
            except Exception:
                pass
            self._smooth += (vol - self._smooth) * 0.45
            self._levels.append(self._smooth)
            bw, gap = 3, 3
            wx0 = right - BARS * (bw + gap)
            for i, lv in enumerate(self._levels):
                h = max(3.0, min(H - 20, 4 + lv * (H - 18)))
                x = wx0 + i * (bw + gap)
                c.create_line(x, cy - h / 2, x, cy + h / 2, fill=color, width=bw, capstyle="round")
            right = wx0 - 12

        label = title
        if state in ("listening", "locked") and self.text:
            label = self._fit(self.text, self.f_small, right - left, keep_end=True)
            c.create_text(left, cy, text=label, fill=TEXT, font=self.f_small, anchor="w")
        else:
            if state in ("done", "info", "error") and self.text:
                label = f"{title} · {self.text}" if title else self.text
            label = self._fit(label, self.f_title, right - left)
            c.create_text(left, cy, text=label, fill=TEXT, font=self.f_title, anchor="w")
            if state == "locked":
                hint_x = left + self.f_title.measure(label) + 8
                if hint_x + self.f_small.measure("Esc cancels") < right:
                    c.create_text(hint_x, cy, text="Esc cancels", fill=MUTED, font=self.f_small, anchor="w")

        if meter or spinner:
            self._anim = self.win.after(33, self._frame)
