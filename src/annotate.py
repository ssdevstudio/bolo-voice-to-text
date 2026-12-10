"""Annotate (Hex idea, Windows-lite): press Ctrl+Alt+A, the screen freezes,
you draw on it with the mouse while you talk. Enter (or Ctrl+Alt+A again)
finishes: Bolo saves the marked-up screenshot plus your spoken note in
``<user data>/annotations/``, copies the image to the clipboard and adds the
note to History. Esc cancels. Right-click undoes the last stroke.
"""
from __future__ import annotations

import io
import os
import time
from collections.abc import Callable
from typing import Any

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageGrab, ImageTk

from . import config

PEN = "#FF3131"
PEN_WIDTH = 5


def annotations_dir() -> str:
    d = os.path.join(config._get_user_data_dir(), "annotations")
    os.makedirs(d, exist_ok=True)
    return d


def copy_image_to_clipboard(img: Image.Image) -> bool:
    try:
        import win32clipboard as wc
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "BMP")
        data = buf.getvalue()[14:]  # strip BMP file header → CF_DIB
        wc.OpenClipboard()
        try:
            wc.EmptyClipboard()
            wc.SetClipboardData(wc.CF_DIB, data)
        finally:
            wc.CloseClipboard()
        return True
    except Exception as e:
        print(f"[Annotate] clipboard failed: {e}")
        return False


class AnnotateOverlay:
    """Full-screen drawing layer over a frozen screenshot. Must be created on
    the Tk thread. ``on_finish(image_or_None)`` — None means cancelled."""

    def __init__(self, master: Any, on_finish: Callable[[Image.Image | None], None]) -> None:
        self.on_finish = on_finish
        self.shot = ImageGrab.grab()
        self.strokes: list[list[tuple[float, float]]] = []
        self._cur: list[tuple[float, float]] | None = None
        self._done = False

        self.win = ctk.CTkToplevel(master)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        sw, sh = self.win.winfo_screenwidth(), self.win.winfo_screenheight()
        self.win.geometry(f"{sw}x{sh}+0+0")
        self.sx, self.sy = self.shot.width / sw, self.shot.height / sh
        shown = self.shot.resize((sw, sh)) if (sw, sh) != self.shot.size else self.shot
        self._tkimg = ImageTk.PhotoImage(shown)
        self.cv = ctk.CTkCanvas(self.win, width=sw, height=sh, highlightthickness=0, cursor="pencil")
        self.cv.pack(fill="both", expand=True)
        self.cv.create_image(0, 0, image=self._tkimg, anchor="nw")
        self.cv.create_rectangle(0, 0, sw, 34, fill="#111114", outline="")
        self.cv.create_text(sw // 2, 17, fill="#f4f4f6", font=("Segoe UI", 12),
                            text="●  Annotate — draw and talk.   Enter: save   ·   Right-click: undo   ·   Esc: cancel")
        self.cv.bind("<ButtonPress-1>", self._down)
        self.cv.bind("<B1-Motion>", self._move)
        self.cv.bind("<ButtonRelease-1>", self._up)
        self.cv.bind("<Button-3>", self._undo)
        self.win.bind("<Return>", lambda e: self.finish())
        self.win.bind("<Escape>", lambda e: self.cancel())
        self.win.after(50, self._focus)

    def _focus(self) -> None:
        try:
            self.win.lift()
            self.win.focus_force()
        except Exception:
            pass

    def _down(self, e: Any) -> None:
        self._cur = [(e.x, e.y)]
        self.strokes.append(self._cur)

    def _move(self, e: Any) -> None:
        if self._cur is None:
            return
        x0, y0 = self._cur[-1]
        self._cur.append((e.x, e.y))
        self.cv.create_line(x0, y0, e.x, e.y, fill=PEN, width=PEN_WIDTH, capstyle="round",
                            smooth=True, tags=f"s{len(self.strokes)}")

    def _up(self, _e: Any) -> None:
        self._cur = None

    def _undo(self, _e: Any) -> None:
        if self.strokes:
            self.cv.delete(f"s{len(self.strokes)}")
            self.strokes.pop()

    def render(self) -> Image.Image:
        img = self.shot.convert("RGB")
        dr = ImageDraw.Draw(img)
        w = max(2, int(PEN_WIDTH * self.sx))
        for st in self.strokes:
            pts = [(x * self.sx, y * self.sy) for x, y in st]
            if len(pts) > 1:
                dr.line(pts, fill=PEN, width=w, joint="curve")
            elif pts:
                x, y = pts[0]
                dr.ellipse((x - w, y - w, x + w, y + w), fill=PEN)
        return img

    def finish(self) -> None:
        if self._done:
            return
        self._done = True
        img = self.render()
        self.win.destroy()
        self.on_finish(img)

    def cancel(self) -> None:
        if self._done:
            return
        self._done = True
        self.win.destroy()
        self.on_finish(None)


def save_annotation(img: Image.Image, note: str) -> str:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = os.path.join(annotations_dir(), stamp)
    img.save(base + ".png")
    with open(base + ".md", "w", encoding="utf-8") as f:
        f.write(f"# Annotation {stamp}\n\n![screenshot]({stamp}.png)\n\n{note}\n")
    return base + ".png"
