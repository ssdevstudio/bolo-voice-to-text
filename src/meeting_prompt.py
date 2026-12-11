"""Small "Record this meeting?" card in the top-right corner.

Like the status pill it never takes focus (WS_EX_NOACTIVATE), so the call
app stays active, but unlike the pill it takes clicks. It hides itself after
PROMPT_S seconds. Runs on the Tk main thread.
"""
from __future__ import annotations

import ctypes
import sys
import tkinter as tk
from collections.abc import Callable
from typing import Any

from . import config
from .i18n import tr

BG, TEXT, MUTED, BORDER = "#16161b", "#f4f4f6", "#9a9aa6", "#2a2a33"
W, H = 360, 118
PROMPT_S = 25


class MeetingPrompt:
    def __init__(self, master: Any) -> None:
        self.master = master
        self.win: tk.Toplevel | None = None
        self._timer: str | None = None

    def show(self, app_name: str, on_record: Callable[[], None], on_never: Callable[[], None]) -> None:
        self.hide()
        w = tk.Toplevel(self.master)
        w.withdraw()
        w.overrideredirect(True)
        w.configure(bg=BORDER)
        inner = tk.Frame(w, bg=BG)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        font = (config.FONT_FAMILY.split(",")[0], 10)
        tk.Label(inner, text="● " + tr("Meeting detected"), bg=BG, fg=config.ACCENT_COLOR,
                 font=(font[0], 11, "bold"), anchor="w").pack(fill="x", padx=14, pady=(10, 0))
        tk.Label(inner, text=tr("{app} is using the microphone. Record and transcribe this call?").format(
                 app=app_name), bg=BG, fg=TEXT, font=font, anchor="w", justify="left",
                 wraplength=W - 30).pack(fill="x", padx=14, pady=(2, 8))
        bar = tk.Frame(inner, bg=BG)
        bar.pack(fill="x", padx=14, pady=(0, 10))

        def btn(text: str, cmd: Callable[[], None], primary: bool = False) -> None:
            b = tk.Label(bar, text=f"  {tr(text)}  ", bg=config.ACCENT_COLOR if primary else "#24242b",
                         fg="white" if primary else TEXT, font=(font[0], 10, "bold" if primary else "normal"),
                         cursor="hand2", pady=4)
            b.pack(side="left", padx=(0, 6))
            b.bind("<Button-1>", lambda e: (self.hide(), cmd()))

        btn("Record", on_record, primary=True)
        btn("Not now", lambda: None)
        btn("Never for this app", on_never)
        self.win = w
        self._place()
        w.deiconify()
        self._style()
        self._timer = w.after(PROMPT_S * 1000, self.hide)

    def hide(self) -> None:
        if self.win is not None:
            try:
                if self._timer:
                    self.win.after_cancel(self._timer)
                self.win.destroy()
            except tk.TclError:
                pass
        self.win, self._timer = None, None

    @property
    def visible(self) -> bool:
        return self.win is not None

    def _place(self) -> None:
        x, y = self.master.winfo_screenwidth() - W - 24, 24
        if sys.platform == "win32":
            try:
                class RECT(ctypes.Structure):
                    _fields_ = [("l", ctypes.c_long), ("t", ctypes.c_long), ("r", ctypes.c_long), ("b", ctypes.c_long)]
                r = RECT()
                ctypes.windll.user32.SystemParametersInfoW(0x30, 0, ctypes.byref(r), 0)   # work area
                x, y = r.r - W - 20, r.t + 20
            except Exception:
                pass
        self.win.geometry(f"{W}x{H}+{x}+{y}")

    def _style(self) -> None:
        if sys.platform != "win32" or self.win is None:
            return
        try:
            u32 = ctypes.windll.user32
            hwnd = u32.GetParent(self.win.winfo_id()) or self.win.winfo_id()
            ex = u32.GetWindowLongW(hwnd, -20)
            u32.SetWindowLongW(hwnd, -20, ex | 0x8 | 0x80 | 0x08000000)  # TOPMOST|TOOLWINDOW|NOACTIVATE
            u32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)       # HWND_TOPMOST, no move/size/activate
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        except Exception as e:
            print(f"[MeetingPrompt] styling failed: {e}")
