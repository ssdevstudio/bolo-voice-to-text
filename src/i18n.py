"""Interface language: English (default) or Hindi (हिन्दी).

``tr(text)`` returns the Hindi text for an English UI string when the
interface language is Hindi, and the English text otherwise (or when no
translation exists, so a missing entry never breaks the UI). Strings with
``{placeholders}`` are translated first and formatted by the caller.

The window is built once, so a language change applies after a restart.
"""
from __future__ import annotations

import json
import os

from . import config

LANGUAGES = {"en": "English", "hi": "हिन्दी (Hindi)"}
_TABLE: dict[str, str] | None = None


def _load() -> dict[str, str]:
    global _TABLE
    if _TABLE is None:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "i18n_hi.json")
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            _TABLE = {k: v for k, v in data.items() if isinstance(k, str) and isinstance(v, str) and v}
        except (OSError, ValueError) as e:
            print(f"[i18n] Hindi strings unavailable: {e}")
            _TABLE = {}
    return _TABLE


def active() -> str:
    return "hi" if getattr(config, "UI_LANGUAGE", "en") == "hi" else "en"


def tr(text: str) -> str:
    if not text or active() != "hi":
        return text
    table = _load()
    if text in table:
        return table[text]
    # Labels padded with spaces or a leading symbol ("  ●  Idle  ", "●  Record Meeting")
    core = text.strip()
    for lead in ("●  ", "■  ", "✓ "):
        if core.startswith(lead) and core[len(lead):] in table:
            return text.replace(core, lead + table[core[len(lead):]])
    if core != text and core in table:
        return text.replace(core, table[core])
    return text


# ── customtkinter integration ─────────────────────────────────────────────
# With Hindi active, install_ctk() swaps in thin subclasses so every label,
# button, switch and placeholder is translated where it is created or
# changed, and option menus / segmented buttons *show* Hindi while their
# get() / set() / command keep using the English values the code expects.
_installed = False


def install_ctk() -> None:
    global _installed
    if _installed or active() != "hi":
        return
    _installed = True
    import customtkinter as ctk

    def text_widget(base: type, keys: tuple[str, ...] = ("text",)) -> type:
        class Tr(base):  # type: ignore[misc, valid-type]
            def __init__(self, *a, **kw):
                for k in keys:
                    if isinstance(kw.get(k), str):
                        kw[k] = tr(kw[k])
                super().__init__(*a, **kw)

            def configure(self, require_redraw=False, **kw):
                for k in keys:
                    if isinstance(kw.get(k), str):
                        kw[k] = tr(kw[k])
                return super().configure(require_redraw=require_redraw, **kw)
        Tr.__name__ = base.__name__
        return Tr

    def choice_widget(base: type) -> type:
        class Tr(base):  # type: ignore[misc, valid-type]
            def __init__(self, *a, values=None, command=None, **kw):
                self._tr_back: dict[str, str] = {}
                shown = [self._tr_show(v) for v in (values or [])]
                cb = (lambda d: command(self._tr_back.get(d, d))) if command else None
                super().__init__(*a, values=shown, command=cb, **kw)

            def _tr_show(self, v: str) -> str:
                d = tr(v)
                self._tr_back[d] = v
                return d

            def set(self, value):
                return super().set(self._tr_show(value) if isinstance(value, str) else value)

            def get(self):
                v = super().get()
                return self._tr_back.get(v, v)

            def configure(self, require_redraw=False, **kw):
                if kw.get("values") is not None:
                    kw["values"] = [self._tr_show(v) for v in kw["values"]]
                if "command" in kw and kw["command"]:
                    c = kw["command"]
                    kw["command"] = lambda d: c(self._tr_back.get(d, d))
                return super().configure(require_redraw=require_redraw, **kw)
        Tr.__name__ = base.__name__
        return Tr

    ctk.CTkLabel = text_widget(ctk.CTkLabel)
    ctk.CTkButton = text_widget(ctk.CTkButton)
    ctk.CTkSwitch = text_widget(ctk.CTkSwitch)
    ctk.CTkCheckBox = text_widget(ctk.CTkCheckBox)
    ctk.CTkRadioButton = text_widget(ctk.CTkRadioButton)
    ctk.CTkEntry = text_widget(ctk.CTkEntry, ("placeholder_text",))
    ctk.CTkOptionMenu = choice_widget(ctk.CTkOptionMenu)
    ctk.CTkSegmentedButton = choice_widget(ctk.CTkSegmentedButton)

    import tkinter.messagebox as mb
    for name in ("showinfo", "showwarning", "showerror", "askyesno", "askokcancel", "askyesnocancel"):
        orig = getattr(mb, name)

        def wrapped(title=None, message=None, _orig=orig, **kw):
            return _orig(tr(title) if isinstance(title, str) else title,
                         tr(message) if isinstance(message, str) else message, **kw)
        setattr(mb, name, wrapped)
