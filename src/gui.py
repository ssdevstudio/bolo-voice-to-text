import math
import os
import threading
import tkinter.messagebox as messagebox
from typing import Any, Callable, Optional

import customtkinter as ctk
import pyperclip
from PIL import Image, ImageDraw

from . import config, hinglish_models, history, meeting_store, modes, text_output
from .audio_engine import is_whisper_model_downloaded
from .i18n import install_ctk, tr
from .ui_icons import icon

install_ctk()   # Hindi interface: translate widgets as they are created
from .utils import set_run_on_startup

# Colors & Fonts synced with config.py
BG = config.CONTENT_BG
SB = config.SIDEBAR_BG
CRD = config.CARD_BG
CRD2 = config.SURFACE_BG
BDR = config.BORDER_COLOR
ACC = config.ACCENT_COLOR
ACC2 = config.ACCENT_HOVER
WARN = config.WARN_COLOR
SUCCESS = config.SUCCESS_COLOR
ERROR = config.ERROR_COLOR
TXT = config.TEXT_PRIMARY
MUT = config.TEXT_MUTED
DIM = config.TEXT_MUTED # Legacy support
FONT = config.FONT_FAMILY

def _f(sz: int, w: str = "normal") -> Any:
    return ctk.CTkFont(family=FONT, size=sz, weight=w)

def create_default_icon() -> str:
    p = os.path.join(os.path.dirname(__file__), "icon.ico")
    if os.path.exists(p):
        return p
    img = Image.new("RGBA",(256,256),(0,0,0,0)); d = ImageDraw.Draw(img)
    for r in [(108,32,148,224),(56,80,96,176),(160,80,200,176),(4,112,44,144),(212,112,252,144)]:
        d.rectangle(r, fill=ACC)
    img.save(p, format="ICO"); return p

class PulseDot(ctk.CTkCanvas):
    def __init__(self, p: Any, size: int = 10, color: str = ACC, bg: str = BG, **kw: Any) -> None:
        super().__init__(p, width=size, height=size, highlightthickness=0, bg=bg, **kw)
        self.sz=size; self.col=color; self._on=False; self._s=0; self._idle()
    def _idle(self) -> None:
        self.delete("all"); r=self.sz//2; c=self.sz//2
        self.create_oval(c-r,c-r,c+r,c+r, fill=MUT, outline="")
    def start_pulse(self) -> None: self._on=True; self._run()
    def stop_pulse(self) -> None: self._on=False; self._idle()
    def _run(self) -> None:
        if not self._on: return
        self._s+=0.18; p=math.sin(self._s)*0.4+0.6
        r=int((self.sz//2)*p); c=self.sz//2; self.delete("all")
        self.create_oval(c-r-3,c-r-3,c+r+3,c+r+3, fill=config.PULSE_GLOW, outline="")
        self.create_oval(c-r,c-r,c+r,c+r, fill=self.col, outline="")
        self.after(30, self._run)

class MicOrb(ctk.CTkCanvas):
    """Anti-aliased mic orb (Pillow, 3× supersampled) with idle / listening / processing states."""
    def __init__(self, p: Any, size: int = 148, **kw: Any) -> None:
        self._bg = kw.pop("bg", BG)
        super().__init__(p, width=size, height=size, highlightthickness=0, bg=self._bg, **kw)
        self.sz = size; self._on = False; self._proc = False; self._s = 0.0; self._img = None
        self._draw()

    @staticmethod
    def _rgb(c: str) -> tuple:
        c = c.lstrip("#"); return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4)) + (255,)

    def _draw(self) -> None:
        from PIL import ImageTk
        k = 3; n = self.sz * k; c = n / 2; R = n * 0.34
        img = Image.new("RGBA", (n, n), self._rgb(self._bg)); d = ImageDraw.Draw(img)
        def disc(r, col, outline=None, width=0):
            d.ellipse((c - r, c - r, c + r, c + r), fill=col, outline=outline, width=width)
        if self._on:
            p = math.sin(self._s) * 0.5 + 0.5
            r1, r2, r3 = config.ORB_RINGS
            for extra, col in ((0.30 + p * 0.06, r1), (0.20 + p * 0.04, r2), (0.10 + p * 0.03, r3)):
                disc(R * (1 + extra), self._rgb(col))
            disc(R, self._rgb(ACC))
            mic = "#ffffff"
        elif self._proc:
            disc(R, self._rgb(CRD), outline=self._rgb(BDR), width=2 * k)
            a = (self._s * 50) % 360
            box = (c - R, c - R, c + R, c + R)
            for off in (0, 180):
                d.arc(box, a + off, a + off + 70, fill=self._rgb(WARN), width=3 * k)
            mic = WARN
        else:
            disc(R + 2 * k, self._rgb(CRD2))
            disc(R, self._rgb(CRD), outline=self._rgb(BDR), width=2 * k)
            mic = MUT
        from .ui_icons import pil_icon
        ic = pil_icon("mic", mic, int(R * 0.95))
        img.alpha_composite(ic, (int(c - ic.width / 2), int(c - ic.height / 2)))
        self._img = ImageTk.PhotoImage(img.resize((self.sz, self.sz), Image.LANCZOS))
        self.delete("all"); self.create_image(0, 0, image=self._img, anchor="nw")

    def start(self) -> None:
        self._on = True; self._proc = False; self._anim()
    def stop(self) -> None:
        self._on = False; self._proc = False; self._draw()
    def processing(self) -> None:
        self._on = False; self._proc = True; self._proc_anim()
    def _proc_anim(self) -> None:
        if not self._proc: return
        self._s += 0.15; self._draw(); self.after(33, self._proc_anim)
    def _anim(self) -> None:
        if not self._on: return
        self._s += 0.10; self._draw(); self.after(33, self._anim)

class WaveformCanvas(ctk.CTkCanvas):
    def __init__(self, p: Any, **kw: Any) -> None:
        super().__init__(p, highlightthickness=0, **kw)
        self.n=24; self._on=False; self.t=0.0; self.color=ACC
    def start(self) -> None: self._on=True; self._anim()
    def stop(self) -> None: self._on=False; self.delete("all")
    def _anim(self) -> None:
        if not self._on: return
        self.delete("all"); W=self.winfo_width() or 300; H=self.winfo_height() or 40
        self.t+=0.16; bw=4; gap=3; tot=self.n*(bw+gap)-gap; sx=(W-tot)/2
        for i in range(self.n):
            d=abs(i-self.n/2)/(self.n/2); bell=max(0,1-d*d)
            rip=math.sin(self.t+i*0.42)*0.4+0.6
            bh=max(2,(H-6)*rip*bell); x=sx+i*(bw+gap)+bw/2; y0=(H-bh)/2
            self.create_line(x,y0,x,y0+bh, width=bw, capstyle="round", fill=self.color)
        self.after(30, self._anim)

def _nav_icon(name: str, color: str) -> Any:
    return icon(name, color, 18)


class NavItem(ctk.CTkFrame):
    def __init__(self, p: Any, icon: str, label: str, cmd: Callable[[], None], **kw: Any) -> None:
        super().__init__(p, fg_color="transparent", cursor="hand2", corner_radius=8, **kw)
        self._active=False; self._cmd=cmd
        self._bar=ctk.CTkFrame(self, width=3, height=30, fg_color=ACC, corner_radius=2)
        self._icon_name = icon
        self._ico=ctk.CTkLabel(self, text="", image=_nav_icon(icon, MUT), width=26)
        self._ico.pack(side="left", padx=(14,6), pady=10)
        self._lbl=ctk.CTkLabel(self, text=label, font=_f(13), text_color=MUT, anchor="w")
        self._lbl.pack(side="left", pady=10)
        for w in (self, self._ico, self._lbl):
            w.bind("<Button-1>", lambda e: self._cmd())
            w.bind("<Enter>", lambda e: self._hover(True))
            w.bind("<Leave>", lambda e: self._hover(False))
    def activate(self, v: bool) -> None:
        self._active=v
        self.configure(fg_color=CRD if v else "transparent")
        if v: self._bar.place(x=0, rely=0.5, anchor="w")
        else: self._bar.place_forget()
        self._ico.configure(image=_nav_icon(self._icon_name, ACC if v else MUT))
        self._lbl.configure(text_color=TXT if v else MUT, font=_f(13, "bold" if v else "normal"))
    def _hover(self, h: bool) -> None:
        if not self._active:
            self.configure(fg_color=CRD2 if h else "transparent")
            self._ico.configure(image=_nav_icon(self._icon_name, TXT if h else MUT))
            self._lbl.configure(text_color=TXT if h else MUT)

class HistoryCard(ctk.CTkFrame):
    def __init__(self, p: Any, text: str, ts: str, entry: Optional[dict] = None,
                 on_fix: Optional[Callable[[dict], None]] = None, **kw: Any) -> None:
        super().__init__(p, fg_color=CRD, corner_radius=10, border_width=1, border_color=BDR, **kw)
        self.text = text
        entry = entry or {}
        meta = [ts] + [str(entry[k]) for k in ("app", "mode", "engine") if entry.get(k)]
        if entry.get("steps"):
            meta.append("+".join(entry["steps"]))
        if entry.get("edited"):
            meta.append("fixed by you")
        ts = "  ·  ".join(meta)
        self._raw = entry.get("raw") or ""
        inn=ctk.CTkFrame(self, fg_color="transparent")
        inn.pack(fill="both", expand=True, padx=16, pady=12)

        # Right side button container
        btn_frame = ctk.CTkFrame(inn, fg_color="transparent")
        btn_frame.pack(side="right", padx=(10,0))

        self.copy_btn = ctk.CTkButton(btn_frame, text="Copy", width=64, height=28,
                                     fg_color=CRD2, hover_color=BDR, text_color=TXT,
                                     corner_radius=8, font=_f(11), command=self.copy_text)
        self.copy_btn.pack(pady=4)
        if on_fix and entry.get("app") != "annotate":
            ctk.CTkButton(btn_frame, text="Fix", width=64, height=24, fg_color="transparent",
                          hover_color=BDR, text_color=MUT, corner_radius=8, font=_f(10),
                          command=lambda: on_fix(entry)).pack(pady=(0, 4))
        if self._raw:
            self.raw_btn = ctk.CTkButton(btn_frame, text="Raw", width=64, height=24,
                                         fg_color="transparent", hover_color=BDR, text_color=MUT,
                                         corner_radius=8, font=_f(10), command=self.toggle_raw)
            self.raw_btn.pack(pady=(0, 4))
        self._raw_lbl: Optional[Any] = None

        # Text and timestamp on the left
        txt_frame = ctk.CTkFrame(inn, fg_color="transparent")
        txt_frame.pack(side="left", fill="both", expand=True)

        ctk.CTkLabel(txt_frame, text=text, wraplength=420, justify="left", anchor="w",
                     font=_f(13), text_color=TXT).pack(fill="x")
        ctk.CTkLabel(txt_frame, text=ts, anchor="w", font=_f(10), text_color=MUT).pack(fill="x", pady=(4,0))
        self._txt_frame = txt_frame

    def toggle_raw(self) -> None:
        if self._raw_lbl is not None:
            self._raw_lbl.destroy()
            self._raw_lbl = None
            return
        self._raw_lbl = ctk.CTkLabel(self._txt_frame, text="Raw transcript: " + self._raw, wraplength=420,
                                     justify="left", anchor="w", font=_f(11), text_color=MUT)
        self._raw_lbl.pack(fill="x", pady=(4, 0))

    def copy_text(self) -> None:
        try:
            pyperclip.copy(self.text)
            self.copy_btn.configure(text="Copied!", text_color=ACC, fg_color=config.TINT_RED_SOFT)
            self.after(1500, lambda: self.copy_btn.configure(text="Copy", text_color=TXT, fg_color=CRD2))
        except Exception:
            pass


class BildGUI(ctk.CTk):
    def __init__(self, on_settings_change: Callable[..., None], on_exit: Callable[..., None]) -> None:
        super().__init__()
        self.on_settings_change = on_settings_change
        self.on_exit_callback = on_exit
        self.title(config.APP_NAME)
        from .i18n import active as _ui_lang
        self._built_language = _ui_lang()
        self.on_hidden = None          # set by the app: first-close tray hint
        self.geometry(self._initial_geometry()); self.minsize(820, 560)
        ctk.set_appearance_mode(config.APPEARANCE)
        self.configure(fg_color=BG)
        try: self.iconbitmap(create_default_icon())
        except OSError: pass

        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)

        # ── Sidebar ───────────────────────────────────────────────────────
        sb = ctk.CTkFrame(self, width=192, corner_radius=0, fg_color=SB)
        sb.grid(row=0, column=0, sticky="nsew"); sb.grid_propagate(False)
        sb.grid_rowconfigure(3, weight=1)
        # Right border
        ctk.CTkFrame(sb, width=1, fg_color=BDR, corner_radius=0).place(relx=1, rely=0, relheight=1, anchor="ne")

        # Brand
        bf = ctk.CTkFrame(sb, fg_color="transparent")
        bf.grid(row=0, column=0, sticky="ew", padx=16, pady=(24,12))
        ctk.CTkLabel(bf, text="Bolo", font=_f(28,"bold"), text_color=ACC, anchor="w").pack(anchor="w")
        ctk.CTkLabel(bf, text="Voice typing · runs on your PC", font=_f(9), text_color=MUT,
                     anchor="w").pack(anchor="w")

        # Separator
        ctk.CTkFrame(sb, height=1, fg_color=BDR).grid(row=1, column=0, sticky="ew", padx=14, pady=(0,8))

        # Nav
        nf = ctk.CTkFrame(sb, fg_color="transparent")
        nf.grid(row=2, column=0, sticky="ew", padx=8)
        self._navs = []
        def _nav(i, icon, label, fn):
            item = NavItem(nf, icon, label, lambda i=i, fn=fn: self._switch(i, fn))
            item.pack(fill="x", pady=2)
            self._navs.append(item)
        _nav(0, "home", "Dashboard",  self._show_dash)
        _nav(1, "history", "History", self._show_hist)
        _nav(2, "meetings", "Meetings", self._show_meet)
        _nav(3, "settings", "Settings", self._show_sett)

        # Spacer
        ctk.CTkFrame(sb, fg_color="transparent").grid(row=3, column=0)

        # Quit — separator + styled button at bottom
        quit_area = ctk.CTkFrame(sb, fg_color="transparent")
        quit_area.grid(row=4, column=0, sticky="ew", padx=0, pady=(0,0))
        ctk.CTkFrame(quit_area, height=1, fg_color=BDR).pack(fill="x")
        ctk.CTkLabel(quit_area, text=tr("Version {v}").format(v=config.VERSION), font=_f(9), text_color=MUT,
                     anchor="w").pack(fill="x", padx=16, pady=(8, 0))
        ctk.CTkButton(quit_area, text="  Quit",
            fg_color="transparent", hover_color=config.DANGER_HOVER,
            text_color=config.DANGER_TEXT, anchor="w",
            corner_radius=0, font=_f(12), height=44,
            command=self.on_exit_callback
        ).pack(fill="x", padx=0)

        # ── Content area ─────────────────────────────────────────────────
        # Use a plain frame as container
        self._cont = ctk.CTkFrame(self, corner_radius=0, fg_color=BG)
        self._cont.grid(row=0, column=1, sticky="nsew")

        # Build all views — use place() so CTkScrollableFrame renders correctly
        self.dash_v = self._build_dash()
        self.hist_v = self._build_hist()
        self.meet_v = self._build_meet()
        self.sett_v = self._build_sett()
        self._views = [self.dash_v, self.hist_v, self.meet_v, self.sett_v]
        self.app: Any = None  # set by main.BoloApp

        # Place all views on top of each other; lift() to switch — no flicker
        for v in self._views:
            v.place(in_=self._cont, relx=0, rely=0, relwidth=1, relheight=1)

        self._switch(0, self._show_dash)
        self.update_engine_info()
        # Initial language badge
        self.update_ui_language(config.DEFAULT_LANGUAGE)
        self.protocol("WM_DELETE_WINDOW", self.on_close_clicked)
        # Keyboard shortcuts, as in other desktop apps
        self.bind_all("<Control-comma>", lambda _e: self.show_settings())
        self.bind_all("<Control-w>", lambda _e: self.on_close_clicked())
        for n, fn in enumerate((self.show_dashboard, self.show_history, self.show_meetings,
                                self.show_settings), start=1):
            self.bind_all(f"<Control-Key-{n}>", lambda _e, f=fn: f())
        # Re-raise active view on restore
        self.bind("<Map>", self._on_restore)

    def _switch(self, idx: int, fn: Optional[Callable[..., None]] = None) -> None:
        if hasattr(self, "_active_idx") and self._active_idx == idx: return
        for i, n in enumerate(self._navs): n.activate(i == idx)

        # Smooth transition: prepare content then lift
        if fn: fn()
        self._active_idx = idx
        views = self._views

        # Lifting with a tiny delay ensures the UI thread is free to render properly
        self.after(10, lambda: views[idx].lift())

    def _on_restore(self, e: Optional[Any] = None) -> None:
        if e and e.widget is not self:
            return
        try:
            self._views[self._active_idx].lift()
        except OSError: pass

    def _show_dash(self) -> None:
        # Refresh dynamic dashboard labels (hotkey may have changed elsewhere)
        try:
            self.refresh_hotkey_hint()
            self.update_engine_info()
        except Exception:
            pass
        self.refresh_dashboard()

    def refresh_dashboard(self) -> None:
        """Stats tiles + the three most recent dictations."""
        try:
            st = history.stats()
            for key, lbl in self._stat_vals.items():
                n = st.get(key, 0)
                lbl.configure(text=f"{n:,}")
            for w in self._recent.winfo_children():
                w.destroy()
            items = [e for e in history.load() if e.get("app") != "annotate"][-3:]
            if not items:
                ctk.CTkLabel(self._recent, text=tr("Your dictations will show up here. Hold {key} and start "
                                                   "talking.").format(key=config.ACTIVATION_KEY.upper()),
                             font=_f(12), text_color=MUT).pack(pady=22)
                return
            for i, e in enumerate(reversed(items)):
                if i:
                    ctk.CTkFrame(self._recent, height=1, fg_color=BDR).pack(fill="x", padx=14)
                row = ctk.CTkFrame(self._recent, fg_color="transparent")
                row.pack(fill="x", padx=14, pady=8)
                text = str(e.get("text", ""))
                short = text if len(text) <= 90 else text[:88] + "…"
                ctk.CTkButton(row, text="", image=icon("copy", MUT, 14), width=28, height=26,
                              fg_color="transparent", hover_color=CRD2,
                              command=lambda t=text: pyperclip.copy(t)).pack(side="right")
                meta = " · ".join(x for x in (str(e.get("time", ""))[11:16], e.get("app", "")) if x)
                ctk.CTkLabel(row, text=meta, font=_f(10), text_color=MUT, width=110,
                             anchor="e").pack(side="right", padx=(8, 4))
                ctk.CTkLabel(row, text=short, font=_f(12), text_color=TXT, anchor="w",
                             justify="left").pack(side="left", fill="x", expand=True)
        except Exception as ex:
            print(f"[GUI] dashboard refresh failed: {ex}")

    def _show_hist(self) -> None: self.refresh_history()
    def _show_sett(self) -> None:
        if not getattr(self, "_sett_loaded", False):
            self._sett_loaded = True
            self._load_mics()
            self.refresh_ai_models()
        self.refresh_download_button()
        self._toggle_whisper_ui(config.TRANSCRIPTION_ENGINE)
        self.update_model_description()
        self.update_engine_info()

    # public aliases used by main.py
    def show_dashboard(self) -> None: self._switch(0, self._show_dash)
    def show_history(self) -> None:   self._switch(1, self._show_hist)
    def show_meetings(self) -> None:  self._switch(2, self._show_meet)
    def show_settings(self) -> None:  self._switch(3, self._show_sett)
    def _show_meet(self) -> None:     self.refresh_meetings()

    def refresh_history_if_visible(self) -> None:
        idx = getattr(self, "_active_idx", -1)
        if idx == 1:
            self.refresh_history()
        elif idx == 0:
            self.refresh_dashboard()

    def set_last_info(self, text: str) -> None:
        """'Default mode · hinglish-apex · AI: off in Default mode' under the mic."""
        try:
            self.last_info_lbl.configure(text="Last: " + text)
        except Exception:
            pass

    def set_live_text(self, text: str) -> None:
        self.live_lbl.configure(text=(text if len(text) < 160 else "…" + text[-159:]))

    def show_update_banner(self, version: str, url: str) -> None:
        self.update_lbl.configure(text=tr("Bolo {v} is available — click to update").format(v=version))
        self.update_lbl.bind("<Button-1>", lambda e: self.start_update(version, url))
        self.update_bar.pack(fill="x", after=self._dash_hdr)

    def start_update(self, version: str, url: str) -> None:
        """Download the verified installer, run it silently, and let it restart Bolo.
        Falls back to the release page when there's no verifiable installer or
        Bolo isn't the installed/packaged build."""
        import sys
        import webbrowser
        from . import updates
        if getattr(self, "_updating", False):
            return
        info = updates.installer_info() if getattr(sys, "frozen", False) else None
        if not info:
            webbrowser.open(url)
            return
        mb = round(int(info.get("size") or 0) / 1e6)
        if not messagebox.askyesno(
                "Update Bolo",
                f"Install Bolo {version} now?\n\nBolo downloads the update ({mb} MB), checks it, then closes "
                "and restarts. Your settings, history and models are kept.", parent=self):
            return
        self._updating = True

        def say(text: str, color: str = SUCCESS) -> None:
            self.after(0, lambda: (self.update_lbl.configure(text=text, text_color=color),
                                   self.update_bar.pack(fill="x", after=self._dash_hdr)))

        def work() -> None:
            try:
                path = updates.download_installer(
                    info, progress=lambda f: say(f"Downloading Bolo {version}… {f * 100:.0f}%"))
                say(f"Installing Bolo {version} — Bolo will restart…")
                updates.run_installer(path)
                self.after(1500, self.on_exit_callback)
            except Exception as e:
                print(f"[Update] failed: {e}")
                self._updating = False
                say(f"Update failed ({e}) — click to download it manually", ERROR)
                self.after(0, lambda: self.update_lbl.bind("<Button-1>", lambda _e: webbrowser.open(url)))
        threading.Thread(target=work, daemon=True).start()

    # ── Dashboard ─────────────────────────────────────────────────────────
    def _build_dash(self) -> Any:
        v = ctk.CTkFrame(self._cont, corner_radius=0, fg_color=BG)

        # Header
        hdr = ctk.CTkFrame(v, fg_color=SB, corner_radius=0, height=44)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        ctk.CTkFrame(hdr, height=1, fg_color=BDR).pack(fill="x", side="bottom")
        ctk.CTkLabel(hdr, text="Dashboard", font=_f(13,"bold"), text_color=TXT).pack(side="left", padx=20)
        self._dash_hdr = hdr
        self.update_bar = ctk.CTkFrame(v, fg_color=config.TINT_GREEN, corner_radius=0, height=30)
        self.update_lbl = ctk.CTkLabel(self.update_bar, text="", font=_f(11), text_color=SUCCESS, cursor="hand2")
        self.update_lbl.pack(pady=4)
        self.status_badge = ctk.CTkLabel(hdr, text="  ●  Idle  ", font=_f(10),
            text_color=MUT, fg_color=CRD, corner_radius=6)
        self.status_badge.pack(side="right", padx=(8, 16), pady=8)
        # Current language indicator (live; reflects tray + dashboard changes)
        self.lang_badge = ctk.CTkLabel(hdr, text="", font=_f(10),
            text_color=ACC, fg_color=CRD, corner_radius=6)
        self.lang_badge.pack(side="right", padx=(0, 4), pady=8)

        # Body
        body = ctk.CTkFrame(v, fg_color=BG)
        body.pack(fill="both", expand=True, padx=22, pady=(16, 10))

        # Hero card: orb + status
        hero = ctk.CTkFrame(body, fg_color=CRD, corner_radius=14, border_width=1, border_color=BDR)
        hero.pack(fill="x")
        hin = ctk.CTkFrame(hero, fg_color="transparent")
        hin.pack(fill="x", padx=20, pady=12)
        self.mic_orb = MicOrb(hin, size=112, bg=CRD)
        self.mic_orb.pack(side="left")
        info = ctk.CTkFrame(hin, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, padx=(18, 0))
        self.status_lbl = ctk.CTkLabel(info, text="Ready to transcribe",
            font=_f(20, "bold"), text_color=TXT, anchor="w")
        self.status_lbl.pack(anchor="w")
        self.hotkey_lbl = ctk.CTkLabel(info,
            text=tr("Hold  {key}  to record").format(key=config.ACTIVATION_KEY.upper()),
            font=_f(12), text_color=MUT, anchor="w")
        self.hotkey_lbl.pack(anchor="w", pady=(2, 0))
        self.engine_info_label = ctk.CTkLabel(info, text="", font=_f(10), text_color=MUT, anchor="w")
        self.engine_info_label.pack(anchor="w", pady=(6, 0))
        self.last_info_lbl = ctk.CTkLabel(info, text="", font=_f(10), text_color=MUT, anchor="w",
                                          wraplength=520, justify="left")
        self.last_info_lbl.pack(anchor="w")
        self.live_lbl = ctk.CTkLabel(info, text="", font=_f(12), text_color=TXT, anchor="w",
                                     wraplength=520, justify="left")
        self.live_lbl.pack(anchor="w", pady=(4, 0))
        self.waveform = WaveformCanvas(info, width=240, height=22, bg=CRD)
        self.waveform.pack(anchor="w", pady=(2, 0))

        # Stats tiles
        tiles = ctk.CTkFrame(body, fg_color="transparent")
        tiles.pack(fill="x", pady=(12, 0))
        self._stat_vals = {}
        for i, (key, icon_name, label) in enumerate((("today", "chat", "Words today"),
                                                      ("week", "chart", "Words this week"),
                                                      ("minutes_saved", "clock", "Minutes saved"),
                                                      ("streak", "bolt", "Day streak"))):
            tiles.grid_columnconfigure(i, weight=1, uniform="tile")
            t = ctk.CTkFrame(tiles, fg_color=CRD, corner_radius=12, border_width=1, border_color=BDR)
            t.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 3 else 6))
            top = ctk.CTkFrame(t, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(12, 0))
            ctk.CTkLabel(top, text="", image=icon(icon_name, ACC, 16), width=16).pack(side="left")
            ctk.CTkLabel(top, text=label, font=_f(10), text_color=MUT).pack(side="left", padx=(6, 0))
            val = ctk.CTkLabel(t, text="0", font=_f(22, "bold"), text_color=TXT, anchor="w")
            val.pack(anchor="w", padx=14, pady=(2, 10))
            self._stat_vals[key] = val

        # Recent dictations
        rh = ctk.CTkFrame(body, fg_color="transparent")
        rh.pack(fill="x", pady=(14, 4))
        ctk.CTkLabel(rh, text="Recent", font=_f(12, "bold"), text_color=TXT).pack(side="left")
        ctk.CTkButton(rh, text="View all", width=70, height=24, fg_color="transparent", hover_color=CRD2,
                      text_color=MUT, font=_f(11), command=self.show_history).pack(side="right")
        self._recent = ctk.CTkFrame(body, fg_color=CRD, corner_radius=12, border_width=1, border_color=BDR)
        self._recent.pack(fill="both", expand=True)

        # Language strip (bottom)
        strip = ctk.CTkFrame(v, fg_color=CRD, corner_radius=0, height=58)
        strip.pack(fill="x", side="bottom"); strip.pack_propagate(False)
        ctk.CTkFrame(strip, height=1, fg_color=BDR).pack(fill="x")
        lr = ctk.CTkFrame(strip, fg_color="transparent")
        lr.pack(fill="both", expand=True, padx=20)
        ctk.CTkLabel(lr, text="Input Language", font=_f(12), text_color=MUT).pack(side="left")
        self.lang_option = ctk.CTkOptionMenu(lr,
            values=list(config.SUPPORTED_LANGUAGES.keys()),
            command=self.change_language, fg_color=CRD2,
            button_color=ACC, button_hover_color=ACC2,
            dropdown_fg_color=SB, dropdown_hover_color=CRD2,
            dropdown_text_color=TXT, text_color=TXT,
            corner_radius=8, font=_f(12), dropdown_font=_f(11), width=220)
        self.lang_option.set(next((label for label, c in config.SUPPORTED_LANGUAGES.items()
                                    if c==config.DEFAULT_LANGUAGE), "English (India)"))
        self.lang_option.pack(side="right", pady=8)
        return v

    # ── History ───────────────────────────────────────────────────────────
    def _build_hist(self) -> Any:
        v = ctk.CTkFrame(self._cont, corner_radius=0, fg_color=BG)

        hdr = ctk.CTkFrame(v, fg_color=SB, corner_radius=0, height=44)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        ctk.CTkFrame(hdr, height=1, fg_color=BDR).pack(fill="x", side="bottom")
        ctk.CTkLabel(hdr, text="History", font=_f(13,"bold"), text_color=TXT).pack(side="left", padx=20)
        self.clear_btn = ctk.CTkButton(hdr, text="Clear All", width=84,
            fg_color="transparent", border_width=1, text_color=config.DANGER_TEXT,
            border_color=config.DANGER_BORDER, hover_color=config.DANGER_HOVER,
            corner_radius=8, font=_f(11), height=30, command=self.clear_history)
        self.clear_btn.pack(side="right", padx=14, pady=7)

        keep_vals = ["1 day", "7 days", "30 days", "90 days"]
        cur_keep = f"{config.HISTORY_RETENTION_DAYS} day" + ("" if config.HISTORY_RETENTION_DAYS == 1 else "s")
        if cur_keep not in keep_vals:
            keep_vals.append(cur_keep)
        self.retention_option = ctk.CTkOptionMenu(hdr, values=keep_vals, command=self.change_retention,
            fg_color=CRD2, button_color=CRD2, button_hover_color=BDR,
            dropdown_fg_color=SB, dropdown_hover_color=CRD2, dropdown_text_color=TXT,
            text_color=MUT, corner_radius=8, font=_f(11), dropdown_font=_f(11), width=92, height=30)
        self.retention_option.set(cur_keep)
        self.retention_option.pack(side="right", pady=7)
        ctk.CTkLabel(hdr, text="Keep", font=_f(11), text_color=MUT).pack(side="right", padx=(0, 6))

        # Search (Hex-style searchable History)
        self.history_search = ctk.CTkEntry(v, placeholder_text="Search history…",
            fg_color=CRD, border_color=BDR, text_color=TXT, corner_radius=8,
            font=_f(12), height=32)
        self.history_search.pack(fill="x", padx=14, pady=(12, 0))
        self._search_job: Optional[str] = None
        self.history_search.bind("<KeyRelease>", self._on_history_search)

        # Scrollable area — pack with fill+expand so it sizes correctly
        self.history_scroll = ctk.CTkScrollableFrame(v,
            fg_color=BG, corner_radius=0,
            scrollbar_button_color=CRD2,
            scrollbar_button_hover_color=BDR)
        self.history_scroll.pack(fill="both", expand=True, padx=14, pady=12)
        return v

    # ── Meetings ──────────────────────────────────────────────────────────
    def _build_meet(self) -> Any:
        v = ctk.CTkFrame(self._cont, corner_radius=0, fg_color=BG)
        hdr = ctk.CTkFrame(v, fg_color=SB, corner_radius=0, height=44)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        ctk.CTkFrame(hdr, height=1, fg_color=BDR).pack(fill="x", side="bottom")
        ctk.CTkLabel(hdr, text="Meetings", font=_f(13, "bold"), text_color=TXT).pack(side="left", padx=20)
        self.meet_btn = ctk.CTkButton(hdr, text="●  Record Meeting", width=150, height=30,
            fg_color=ACC, hover_color=ACC2, text_color="white", corner_radius=8, font=_f(11),
            command=self._toggle_meeting)
        self.meet_btn.pack(side="right", padx=14, pady=7)
        self.meet_timer = ctk.CTkLabel(hdr, text="", font=_f(11), text_color=ACC)
        self.meet_timer.pack(side="right")

        ctk.CTkLabel(v, text=("Records your mic (You) and what your PC plays — the other people "
                              "on the call (Them) — then writes a You/Them transcript on this PC. "
                              "With AI rewrite on, a local model adds a title, summary and chapters."),
                     font=_f(11), text_color=MUT, wraplength=600, justify="left", anchor="w"
                     ).pack(fill="x", padx=18, pady=(10, 0))
        self.meet_search = ctk.CTkEntry(v, placeholder_text="Search transcripts…",
            fg_color=CRD, border_color=BDR, text_color=TXT, corner_radius=8, font=_f(12), height=32)
        self.meet_search.pack(fill="x", padx=14, pady=(10, 0))
        self.meet_search.bind("<Return>", lambda e: self.refresh_meetings())
        self.meet_search.bind("<KeyRelease>", lambda e: self.refresh_meetings()
                              if not self.meet_search.get().strip() else None)
        self.meet_scroll = ctk.CTkScrollableFrame(v, fg_color=BG, corner_radius=0,
            scrollbar_button_color=CRD2, scrollbar_button_hover_color=BDR)
        self.meet_scroll.pack(fill="both", expand=True, padx=14, pady=12)
        return v

    def _toggle_meeting(self) -> None:
        if not self.app:
            return
        res = self.app.toggle_meeting()
        if not res.get("ok") and res.get("error"):
            messagebox.showerror("Meetings", res["error"])
        self.refresh_meetings()

    def _tick_meeting(self) -> None:
        rec = self.app is not None and self.app.meetings.is_recording
        if rec:
            sec = int(self.app.meetings.elapsed())
            self.meet_timer.configure(text=f"● REC {sec // 60:02d}:{sec % 60:02d}   ")
            self.after(1000, self._tick_meeting)
        else:
            self.meet_timer.configure(text="")

    def refresh_meetings(self) -> None:
        rec = self.app is not None and self.app.meetings.is_recording
        self.meet_btn.configure(text="■  Stop Recording" if rec else "●  Record Meeting",
                                fg_color=config.RECORD_ACTIVE if rec else ACC)
        if rec:
            self._tick_meeting()
        for w in self.meet_scroll.winfo_children():
            w.destroy()
        q = self.meet_search.get().strip()
        if q:
            hits = meeting_store.search(q, limit=30)
            if not hits:
                ctk.CTkLabel(self.meet_scroll, text=tr("No matches for “{q}”.").format(q=q), font=_f(14),
                             text_color=MUT).pack(pady=60)
            for h in hits:
                c = ctk.CTkFrame(self.meet_scroll, fg_color=CRD, corner_radius=10, border_width=1, border_color=BDR)
                c.pack(fill="x", pady=4)
                ctk.CTkLabel(c, text=f"{h['title']}  ·  {h['speaker']}", font=_f(11, "bold"),
                             text_color=TXT, anchor="w").pack(fill="x", padx=14, pady=(8, 0))
                ctk.CTkLabel(c, text=h["snippet"], font=_f(12), text_color=TXT, wraplength=520,
                             justify="left", anchor="w").pack(fill="x", padx=14, pady=(2, 8))
                c.bind("<Button-1>", lambda e, mid=h["meeting_id"]: self._open_meeting(mid))
            return
        ms = meeting_store.list_meetings()
        if not ms:
            ctk.CTkLabel(self.meet_scroll, text="No meetings yet.", font=_f(14), text_color=MUT).pack(pady=60)
            return
        for m in ms:
            c = ctk.CTkFrame(self.meet_scroll, fg_color=CRD, corner_radius=10, border_width=1, border_color=BDR)
            c.pack(fill="x", pady=5)
            inn = ctk.CTkFrame(c, fg_color="transparent")
            inn.pack(fill="x", padx=14, pady=10)
            bf = ctk.CTkFrame(inn, fg_color="transparent")
            bf.pack(side="right")
            for label, fn in (("Open", lambda mid=m["id"]: self._open_meeting(mid)),
                              ("Folder", lambda mid=m["id"]: os.startfile(meeting_store.meeting_path(mid)))):
                ctk.CTkButton(bf, text=label, width=64, height=26, fg_color=CRD2, hover_color=BDR,
                              text_color=TXT, corner_radius=8, font=_f(11), command=fn).pack(side="left", padx=2)
            tf = ctk.CTkFrame(inn, fg_color="transparent")
            tf.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(tf, text=meeting_store.title_of(m), font=_f(13, "bold"), text_color=TXT,
                         anchor="w").pack(fill="x")
            dur = int(m.get("duration") or 0)
            status = m.get("status", "")
            color = {"done": MUT, "failed": ERROR}.get(status, WARN)
            n = len(m.get("segments", []))
            ctk.CTkLabel(tf, text=f"{m.get('started', '')}  ·  {dur // 60}m {dur % 60}s  ·  {status}"
                         + (f"  ·  {n} lines" if n else ""), font=_f(10), text_color=color,
                         anchor="w").pack(fill="x")
            summ = (m.get("notes") or {}).get("summary", "")
            if summ:
                ctk.CTkLabel(tf, text=summ[:300], font=_f(11), text_color=MUT, wraplength=440,
                             justify="left", anchor="w").pack(fill="x", pady=(4, 0))

    def _open_meeting(self, mid: str) -> None:
        """Show a meeting's notes and transcript inside Bolo (nothing is written
        to disk unless you choose Export)."""
        m = meeting_store.load(mid)
        if not m:
            messagebox.showerror("Meeting", "This meeting can't be read.")
            return
        win = ctk.CTkToplevel(self)
        win.title(meeting_store.title_of(m))
        win.geometry("760x620")
        win.configure(fg_color=BG)
        win.transient(self)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=16, pady=(14, 6))
        ctk.CTkLabel(bar, text=meeting_store.title_of(m), font=_f(15, "bold"), text_color=TXT,
                     anchor="w").pack(side="left", fill="x", expand=True)
        status = ctk.CTkLabel(win, text="", font=_f(10), text_color=MUT, anchor="w")
        md = meeting_store.to_markdown(m)

        def copy() -> None:
            pyperclip.copy(md)
            status.configure(text="Copied to the clipboard", text_color=SUCCESS)

        for label, fn in (("Export…", lambda: self._export_meeting(m, win, status)), ("Copy", copy)):
            ctk.CTkButton(bar, text=label, width=84, height=28, fg_color=ACC if label == "Export…" else CRD2,
                          hover_color=ACC2 if label == "Export…" else BDR,
                          text_color="white" if label == "Export…" else TXT, corner_radius=8, font=_f(11),
                          command=fn).pack(side="right", padx=(6, 0))
        box = ctk.CTkTextbox(win, font=_f(12), fg_color=CRD, text_color=TXT, wrap="word",
                             corner_radius=10, border_width=1, border_color=BDR)
        box.pack(fill="both", expand=True, padx=16, pady=(0, 4))
        box.insert("1.0", md)
        box.configure(state="disabled")
        status.pack(fill="x", padx=18, pady=(0, 10))
        win.after(50, win.focus_force)

    def _export_meeting(self, m: dict, parent: Any, status: Any) -> None:
        from tkinter import filedialog
        types = [("Markdown", "*.md"), ("Plain text", "*.txt"), ("Subtitles (SRT)", "*.srt"), ("JSON", "*.json")]
        path = filedialog.asksaveasfilename(parent=parent, title="Export meeting", defaultextension=".md",
                                            initialfile=meeting_store.safe_filename(m) + ".md", filetypes=types)
        if not path:
            return
        try:
            meeting_store.export(m["id"], path)
            status.configure(text=tr("Saved {path}").format(path=path), text_color=SUCCESS)
        except Exception as e:
            status.configure(text=tr("Export failed: {e}").format(e=e), text_color=ERROR)

    # ── Settings ──────────────────────────────────────────────────────────
    def _build_sett(self) -> Any:
        v = ctk.CTkFrame(self._cont, corner_radius=0, fg_color=BG)

        hdr = ctk.CTkFrame(v, fg_color=SB, corner_radius=0, height=44)
        hdr.pack(fill="x"); hdr.pack_propagate(False)
        ctk.CTkFrame(hdr, height=1, fg_color=BDR).pack(fill="x", side="bottom")
        ctk.CTkLabel(hdr, text="Settings", font=_f(13,"bold"), text_color=TXT).pack(side="left", padx=20)

        # Tabs
        self._sett_tab_names = ["General", "Speech", "Words & AI", "Audio", "Advanced", "About"]
        self._sett_tabs: dict[str, list] = {n: [] for n in self._sett_tab_names}
        tabbar = ctk.CTkFrame(v, fg_color=BG, corner_radius=0)
        tabbar.pack(fill="x", padx=18, pady=(12, 0))
        self.sett_tabbar = ctk.CTkSegmentedButton(
            tabbar, values=self._sett_tab_names, command=self.show_settings_tab,
            fg_color=CRD, selected_color=ACC, selected_hover_color=ACC2,
            unselected_color=CRD, unselected_hover_color=CRD2, text_color=TXT,
            font=_f(12), height=32, corner_radius=8)
        self.sett_tabbar.pack(anchor="w")

        # CTkScrollableFrame — full remaining space
        sc = ctk.CTkScrollableFrame(v, fg_color=BG, corner_radius=0,
            scrollbar_button_color=CRD2, scrollbar_button_hover_color=BDR)
        sc.pack(fill="both", expand=True)
        sc.grid_columnconfigure(0, weight=1)
        self._sett_scroll = sc
        cur = ["General"]

        def tab(name):
            cur[0] = name

        def grp(title):
            """Labelled group card"""
            wrap = ctk.CTkFrame(sc, fg_color="transparent")
            self._sett_tabs[cur[0]].append((wrap, dict(fill="x", padx=18, pady=(10, 0))))
            ctk.CTkLabel(wrap, text=title, font=_f(9), text_color=MUT, anchor="w").pack(anchor="w", padx=2)
            card = ctk.CTkFrame(wrap, fg_color=CRD, corner_radius=12,
                                 border_width=1, border_color=BDR)
            card.pack(fill="x", pady=(4,0))
            return card

        def row(card, label, subtitle, last=False):
            """A setting row inside a card"""
            f = ctk.CTkFrame(card, fg_color="transparent")
            f.pack(fill="x", padx=18, pady=(14, 14 if last else 0))
            lf = ctk.CTkFrame(f, fg_color="transparent")
            lf.pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(lf, text=label, font=_f(13,"bold"), text_color=TXT, anchor="w").pack(anchor="w")
            ctk.CTkLabel(lf, text=subtitle, font=_f(10), text_color=MUT, anchor="w").pack(anchor="w")
            if not last:
                ctk.CTkFrame(card, height=1, fg_color=BDR).pack(fill="x")
            return f

        def opt(f, vals, cmd, default, w=180):
            m = ctk.CTkOptionMenu(f, values=vals, command=cmd,
                fg_color=CRD2, button_color=ACC, button_hover_color=ACC2,
                dropdown_fg_color=SB, dropdown_hover_color=CRD2,
                dropdown_text_color=TXT, text_color=TXT,
                corner_radius=8, font=_f(12), dropdown_font=_f(11), width=w)
            m.set(default); m.pack(side="right", padx=(12,0)); return m

        def sw(f, cmd, default):
            s = ctk.CTkSwitch(f, text="", progress_color=ACC,
                button_color=config.SWITCH_KNOB, button_hover_color=config.SWITCH_KNOB_HOVER,
                width=44, height=22, command=cmd)
            (s.select if default else s.deselect)(); s.pack(side="right"); return s

        # ── Appearance card ──────────────────────────────────────────────
        from .i18n import LANGUAGES
        c_look = grp("APPEARANCE")
        r_th = row(c_look, "Theme", "Dark, Light, or follow Windows (System). Applies after a restart.")
        self._theme_labels = {"dark": "Dark", "light": "Light", "system": "System"}
        self.theme_option = opt(r_th, list(self._theme_labels.values()), self.change_theme,
                                self._theme_labels.get(config.UI_THEME, "Dark"), w=120)
        r_lang = row(c_look, "Interface Language", "Language of Bolo's own windows and buttons (not what you "
                     "dictate). Applies after a restart.")
        self.ui_lang_option = opt(r_lang, list(LANGUAGES.values()), self.change_ui_language,
                                  LANGUAGES.get(config.UI_LANGUAGE, "English"), w=160)
        self.restart_row = ctk.CTkFrame(c_look, fg_color="transparent")
        self.restart_lbl = ctk.CTkLabel(self.restart_row, text="Restart Bolo to see the change.",
                                        font=_f(11), text_color=WARN)
        self.restart_lbl.pack(side="left")
        ctk.CTkButton(self.restart_row, text="Restart now", width=110, height=28, fg_color=ACC, hover_color=ACC2,
                      text_color="white", corner_radius=8, font=_f(11),
                      command=lambda: self.app.restart_app() if self.app is not None else None).pack(side="right")
        ctk.CTkFrame(c_look, height=0, fg_color="transparent").pack(fill="x", pady=(0, 10))

        # ── System card ──────────────────────────────────────────────────
        c1 = grp("SYSTEM")
        if config.IS_PACKAGED:
            r1 = row(c1, "Run on Startup", "Turn Bolo on or off under Windows Settings → Apps → Startup.")
            self.startup_switch = sw(r1, self.toggle_startup, config.RUN_ON_STARTUP)
            self.startup_switch.pack_forget()
            ctk.CTkButton(r1, text="Open…", width=84, height=28, fg_color=CRD2, hover_color=BDR, text_color=TXT,
                          corner_radius=8, font=_f(11),
                          command=lambda: os.startfile("ms-settings:startupapps")).pack(side="right")
        else:
            r1 = row(c1, "Run on Startup", "Launch Bolo automatically when Windows starts.")
            self.startup_switch = sw(r1, self.toggle_startup, config.RUN_ON_STARTUP)

        r2 = row(c1, "Activation Key", "The key you hold down to begin recording.")
        # Curated list of commonly used activation keys (subset of VALID_HOTKEYS)
        valid_activation_keys = ["left alt", "right alt", "alt gr", "left ctrl", "right ctrl",
                                  "left shift", "right shift", "space", "f1", "f2", "f3"]
        self.hotkey_option = opt(r2, valid_activation_keys,
                                  self.change_hotkey, config.ACTIVATION_KEY)

        r2b = row(c1, "Long-Press Threshold", "Hold time before recording starts (short presses pass through to OS).")
        lp_choices = ["100ms", "150ms", "200ms", "300ms", "500ms", "1000ms"]
        self.longpress_option = opt(r2b, lp_choices, self.change_longpress,
                                     f"{int(config.LONG_PRESS_THRESHOLD * 1000)}ms", w=120)

        r2c = row(c1, "Shortcut Mode", "Hold: hold to talk. Toggle: tap to start, tap again to finish, Esc to cancel.")
        self.mode_option = opt(r2c, ["Hold", "Toggle"], self.change_shortcut_mode,
                               config.SHORTCUT_MODE.capitalize(), w=120)

        from .mouse_hook import CHOICES as _MOUSE
        r2m = row(c1, "Mouse Button", "Also dictate with a mouse side button — works like the key above "
                  "(hold / toggle / double-tap). Bolo takes that button over, so it no longer goes Back/Forward.")
        self.mouse_option = opt(r2m, list(_MOUSE.values()), self.change_mouse_button,
                                _MOUSE.get(config.MOUSE_BUTTON, "Off"), w=180)

        r2d = row(c1, "Paste Last Dictation", "Press Ctrl+Alt+V to paste your last dictation again.")
        self.paste_last_switch = sw(r2d, self.toggle_paste_last, config.PASTE_LAST_ENABLED)

        r2p = row(c1, "Skip Password Fields", "Bolo doesn't record or paste while a password box has focus.")
        self.pw_switch = sw(r2p, lambda: self._bool_setting("BLOCK_PASSWORD_FIELDS", self.pw_switch, None),
                            config.BLOCK_PASSWORD_FIELDS)

        r2e = row(c1, "Double-Tap to Lock", "Hold mode: tap the key twice quickly to record hands-free; tap again to finish, Esc cancels.")
        self.double_tap_switch = sw(r2e, lambda: self._bool_setting("DOUBLE_TAP_LOCK", self.double_tap_switch, "double_tap"),
                                    config.DOUBLE_TAP_LOCK)

        r2f = row(c1, "Annotate (Ctrl+Alt+A)", "Freeze the screen, draw on it while you talk. Saves the picture + your note, copies the picture.")
        self.annotate_switch = sw(r2f, lambda: self._bool_setting("ANNOTATE_ENABLED", self.annotate_switch, "annotate"),
                                  config.ANNOTATE_ENABLED)

        r2g = row(c1, "Floating Status Pill",
                  "Small pill near the bottom of the screen while you dictate: listening, transcribing, inserted.")
        self.overlay_switch = sw(r2g, lambda: self._bool_setting("SHOW_OVERLAY", self.overlay_switch, None),
                                 config.SHOW_OVERLAY)

        r3 = row(c1, "Beep Sounds", "Audio feedback when recording starts and stops.", last=True)
        self.beep_switch = sw(r3, self.toggle_beeps, config.BEEP_ON_START)

        # ── Engine card ───────────────────────────────────────────────────
        tab("Speech")
        c2 = grp("TRANSCRIPTION ENGINE")
        eng_def = next((label for label, c in config.TRANSCRIPTION_ENGINES.items()
                         if c==config.TRANSCRIPTION_ENGINE),
                        list(config.TRANSCRIPTION_ENGINES)[0])
        r4 = row(c2, "Engine", "Google Speech (online) or Whisper AI (local, offline).", last=True)
        self.engine_option = opt(r4, list(config.TRANSCRIPTION_ENGINES.keys()),
                                  self.change_engine, eng_def, w=200)

        # ── Whisper model card ────────────────────────────────────────────
        c3 = grp("WHISPER MODEL")
        r5 = row(c3, "Model Size", "Larger models are slower but more accurate.")
        self.model_option = opt(r5, list(config.WHISPER_MODELS),
                                 self.change_model, config.WHISPER_MODEL)
        # Download row
        dl = ctk.CTkFrame(c3, fg_color="transparent")
        dl.pack(fill="x", padx=18, pady=(0,14))
        self.download_btn = ctk.CTkButton(dl, text="Download", width=100,
            fg_color=ACC, hover_color=ACC2, text_color="white",
            corner_radius=8, font=_f(11), height=28, command=self.download_whisper_model)
        self.download_btn.pack(side="left")
        self.model_desc_label = ctk.CTkLabel(dl, text="", font=_f(10), text_color=MUT)
        self.model_desc_label.pack(side="left", padx=10)

        self.refresh_download_button()
        self.update_model_description()
        self._toggle_whisper_ui(config.TRANSCRIPTION_ENGINE)

        # ── Hinglish model card ─────────────────────────────────────────
        c3b = grp("HINGLISH MODEL")
        r_hm = row(c3b, "Hinglish Speech Model",
                   "Used when language is Hinglish and engine is Whisper. Writes Roman Hinglish "
                   "directly (\"Kal ki meeting mein…\"). Runs on this PC.")
        self._hinglish_labels = dict(hinglish_models.CHOICES)
        self.hinglish_option = opt(r_hm, list(self._hinglish_labels.values()), self.change_hinglish_model,
                                   self._hinglish_labels.get(config.HINGLISH_MODEL, self._hinglish_labels["auto"]),
                                   w=300)
        r_gpu = row(c3b, "Free GPU Memory When Idle",
                    "Takes the speech model off the graphics card (~2 GB) when you haven't dictated for a while, "
                    "for games and video apps. It loads again (~2 s) while you speak.")
        opt(r_gpu, ["Never", "10 min", "20 min", "30 min", "60 min"], self.change_gpu_idle,
            f"{int(config.GPU_IDLE_UNLOAD_MIN)} min" if config.GPU_IDLE_UNLOAD_MIN else "Never", w=100)
        hdl = ctk.CTkFrame(c3b, fg_color="transparent")
        hdl.pack(fill="x", padx=18, pady=(0, 8))
        self.hinglish_btn = ctk.CTkButton(hdl, text="Download", width=140,
            fg_color=ACC, hover_color=ACC2, text_color="white",
            corner_radius=8, font=_f(11), height=28, command=self.download_hinglish)
        self.hinglish_btn.pack(side="left")
        self.hinglish_status = ctk.CTkLabel(hdl, text="", font=_f(10), text_color=MUT,
                                            wraplength=400, justify="left")
        self.hinglish_status.pack(side="left", padx=10)
        self.refresh_hinglish_button()
        ctk.CTkLabel(c3b, text="Old Zero-STT model (fallback while the new model downloads):",
                     font=_f(10), text_color=MUT).pack(anchor="w", padx=18)
        zdl = ctk.CTkFrame(c3b, fg_color="transparent")
        zdl.pack(fill="x", padx=18, pady=(0, 14))
        self.zero_stt_btn = ctk.CTkButton(zdl, text="Download", width=140,
            fg_color=ACC, hover_color=ACC2, text_color="white",
            corner_radius=8, font=_f(11), height=28, command=self.download_zero_stt)
        self.zero_stt_btn.pack(side="left")
        self.zero_stt_status = ctk.CTkLabel(zdl, text="", font=_f(10), text_color=MUT)
        self.zero_stt_status.pack(side="left", padx=10)
        self.refresh_zero_stt_button()

        # ── Text Processing card ────────────────────────────────────────
        c_text = grp("TEXT PROCESSING")
        r_ap = row(c_text, "Auto Punctuation", "Append '.' to transcriptions that don't end with punctuation.")
        self.auto_punct_switch = sw(r_ap, self.toggle_auto_punct, config.AUTO_PUNCTUATION)

        r_cap = row(c_text, "Capitalize First Letter", "Capitalize the first letter of every transcription.")
        self.capitalize_switch = sw(r_cap, self.toggle_capitalize, config.CAPITALIZE_FIRST)

        r_sc = row(c_text, "Spoken Commands",
                   'Say "comma", "full stop", "question mark", "new line" / "nayi line", "naya paragraph", '
                   '"open quote" or "open bracket" to type them.')
        self.spoken_cmd_switch = sw(r_sc, self.toggle_spoken_commands, config.SPOKEN_COMMANDS)

        r_un = row(c_text, "Scratch That",
                   'Say only "scratch that" or "ye hata do" to remove your last dictation (same window, '
                   "within 10 minutes).", last=True)
        self.undo_switch = sw(r_un, lambda: self._bool_setting("VOICE_UNDO", self.undo_switch, None),
                              config.VOICE_UNDO)

        # ── Words card (Hex-style vocabulary + replacements) ─────────────
        tab("Words & AI")
        c_words = grp("WORDS")
        r_voc = row(c_words, "Vocabulary",
                    "Names and terms Bolo should know. Whisper listens for them; every engine fixes their spelling.")
        self.vocab_btn = ctk.CTkButton(r_voc, text="Edit", width=72, height=28,
            fg_color=CRD2, hover_color=BDR, text_color=TXT, corner_radius=8, font=_f(11),
            command=self.edit_vocabulary)
        self.vocab_btn.pack(side="right", padx=(12, 0))
        r_rep = row(c_words, "Text Replacements",
                    'Rewrite phrases in every dictation, e.g. "mera email => me@example.com". Empty output deletes. '
                    "History → Fix adds rules here for words Bolo mishears.",
                    last=True)
        self.repl_btn = ctk.CTkButton(r_rep, text="Edit", width=72, height=28,
            fg_color=CRD2, hover_color=BDR, text_color=TXT, corner_radius=8, font=_f(11),
            command=self.edit_replacements)
        self.repl_btn.pack(side="right", padx=(12, 0))
        self._refresh_words_buttons()

        # ── Output modes card ───────────────────────────────────────────
        c_modes = grp("OUTPUT MODES (PER APP)")
        r_modes = row(c_modes, "Modes",
                      "Different steps per app or website: remove fillers, de-duplicate words, your own script, AI rewrite.",
                      last=True)
        ctk.CTkButton(r_modes, text="Edit", width=72, height=28, fg_color=CRD2, hover_color=BDR,
                      text_color=TXT, corner_radius=8, font=_f(11), command=self.edit_modes
                      ).pack(side="right", padx=(12, 0))

        # ── AI rewrite card ─────────────────────────────────────────────
        c_ai = grp("AI REWRITE (LOCAL MODEL)")
        r_ai = row(c_ai, "Rewrite with Local AI",
                   "Modes with ai = yes are cleaned up by a model running on this PC (LM Studio or Ollama). Cloud models are never used.")
        self.ai_switch = sw(r_ai, lambda: self._bool_setting("AI_ENABLED", self.ai_switch, "ai"), config.AI_ENABLED)
        r_aas = row(c_ai, "Start AI Automatically",
                    "No need to keep Ollama / LM Studio open: Bolo starts it in the background only when a "
                    "rewrite is needed, and stops it again when idle.")
        self.ai_auto_switch = sw(r_aas, lambda: self._bool_setting("AI_AUTO_START", self.ai_auto_switch, None),
                                 config.AI_AUTO_START)
        r_aid = row(c_ai, "Stop When Idle", "Frees the memory after this long without a rewrite "
                    "(only a server Bolo started; one you opened yourself is left alone).")
        opt(r_aid, ["5 min", "10 min", "20 min", "30 min", "60 min"], self.change_ai_idle,
            f"{int(config.AI_IDLE_STOP_MIN)} min", w=100)
        r_aim = row(c_ai, "Model", "Pick from the local models in Ollama / LM Studio.")
        self.ai_model_option = opt(r_aim, [config.AI_MODEL or "Auto (smallest)"], self.change_ai_model,
                                   config.AI_MODEL or "Auto (smallest)", w=230)
        ctk.CTkButton(r_aim, text="↻", width=30, height=28, fg_color=CRD2, hover_color=BDR, text_color=TXT,
                      corner_radius=8, font=_f(12), command=self.refresh_ai_models).pack(side="right", padx=(8, 0))
        r_ait = row(c_ai, "Time Limit", "If the model is slower than this, Bolo pastes the text without the rewrite.")
        opt(r_ait, ["5s", "10s", "15s", "20s", "30s", "60s"], self.change_ai_timeout, f"{int(config.AI_TIMEOUT)}s", w=100)
        aib = ctk.CTkFrame(c_ai, fg_color="transparent")
        aib.pack(fill="x", padx=18, pady=(10, 14))
        ctk.CTkButton(aib, text="Test", width=72, height=28, fg_color=ACC, hover_color=ACC2, text_color="white",
                      corner_radius=8, font=_f(11), command=self.test_ai).pack(side="left")
        self.ai_fast_btn = ctk.CTkButton(aib, text="Get faster model", width=120, height=28, fg_color=CRD2,
                                         hover_color=BDR, text_color=TXT, corner_radius=8, font=_f(11),
                                         command=self.get_faster_ai_model)
        self.ai_fast_btn.pack(side="left", padx=(8, 0))
        self.ai_status = ctk.CTkLabel(aib, text="", font=_f(10), text_color=MUT, wraplength=440, justify="left")
        self.ai_status.pack(side="left", padx=10)
        self.ai_modes_lbl = ctk.CTkLabel(c_ai, text="", font=_f(10), text_color=MUT,
                                         wraplength=520, justify="left")
        self.ai_modes_lbl.pack(anchor="w", padx=18, pady=(0, 12))
        self.refresh_ai_modes_hint()

        # ── Audio card ──────────────────────────────────────────────────
        tab("Audio")
        c4 = grp("AUDIO QUALITY")
        r_mic = row(c4, "Microphone", "Which microphone Bolo listens to.")
        self.mic_option = opt(r_mic, ["Windows default"], self.change_mic,
                              config.INPUT_DEVICE or "Windows default", w=230)
        r_lp = row(c4, "Live Preview", "Show words while you speak (Whisper engine; uses extra CPU/GPU).")
        self.live_switch = sw(r_lp, lambda: self._bool_setting("LIVE_PREVIEW", self.live_switch, None),
                              config.LIVE_PREVIEW)
        r6 = row(c4, "Auto Sensitivity", "Automatically adjust microphone threshold for background noise.")
        self.auto_energy_switch = sw(r6, self.toggle_auto_energy, config.AUTO_ENERGY_THRESHOLD)

        r7 = row(c4, "Start Buffer (Pre-roll)", "Captures extra audio before you speak to prevent cutting first words.")
        opt(r7, ["0.2s", "0.5s", "0.8s", "1.0s"], self.change_pre_roll, f"{config.PRE_ROLL_SECONDS}s", w=100)

        r8 = row(c4, "End Buffer (Post-roll)", "Keeps recording longer after release to prevent cutting last words.", last=True)
        opt(r8, ["0.2s", "0.5s", "0.8s", "1.0s"], self.change_post_roll, f"{config.POST_ROLL_SECONDS}s", w=100)

        # ── Advanced card ───────────────────────────────────────────────
        tab("Advanced")
        c_adv = grp("ADVANCED")
        r_api = row(c_adv, "Local API + bolo-cli",
                    tr("Lets your own tools and bolo-cli use Bolo on 127.0.0.1:{port} (token-protected).").format(
                        port=config.API_PORT))
        self.api_switch = sw(r_api, lambda: self._bool_setting("API_ENABLED", self.api_switch, "api"),
                             config.API_ENABLED)
        r_mcp = row(c_adv, "MCP Server", 'Give AI assistants your meetings, read-only: {"command": "bolo-cli", "args": ["mcp"]}')
        ctk.CTkButton(r_mcp, text="Copy", width=64, height=28, fg_color=CRD2, hover_color=BDR, text_color=TXT,
                      corner_radius=8, font=_f(11), command=self._copy_mcp_config).pack(side="right", padx=(12, 0))
        r_md = row(c_adv, "Detect Meetings",
                   "When Zoom, Teams, Meet (browser), WhatsApp, Slack or Webex starts using the mic, offer to "
                   "record the call — or record it automatically. A recording started this way stops when the call ends.")
        self._md_labels = {"off": "Off", "ask": "Ask me", "auto": "Record automatically"}
        self.md_option = opt(r_md, list(self._md_labels.values()), self.change_meeting_detect,
                             self._md_labels.get(config.MEETING_DETECT, "Ask me"), w=180)
        if config.MEETING_IGNORED_APPS:
            ctk.CTkButton(r_md, text="Ask again", width=84, height=28, fg_color=CRD2, hover_color=BDR,
                          text_color=TXT, corner_radius=8, font=_f(11),
                          command=lambda: config.save_setting("MEETING_IGNORED_APPS", [])).pack(side="right", padx=(8, 0))
        r_enc = row(c_adv, "Encrypt History & Meetings",
                    "History and meeting transcripts are encrypted with your Windows account (DPAPI): "
                    "other users and copied files can't read them. Meeting audio (.wav) is not encrypted.")
        self.enc_switch = sw(r_enc, self.toggle_encrypt_history, config.ENCRYPT_HISTORY)
        r_bak = row(c_adv, "Back Up & Restore Settings",
                    "Save your settings, vocabulary, text replacements and Output Modes to one file — for a new PC "
                    "or a fresh install. History and meetings are not included.")
        for label, fn in (("Restore…", self.restore_settings), ("Back up…", self.backup_settings)):
            ctk.CTkButton(r_bak, text=label, width=84, height=28, fg_color=CRD2, hover_color=BDR, text_color=TXT,
                          corner_radius=8, font=_f(11), command=fn).pack(side="right", padx=(8, 0))
        r_upd = row(c_adv, "Check for Updates",
                    "Updates come from the Microsoft Store." if config.IS_PACKAGED
                    else "Once a day, ask GitHub whether a newer Bolo release exists.", last=True)
        self.update_switch = sw(r_upd, lambda: self._bool_setting("CHECK_UPDATES", self.update_switch, None),
                                config.CHECK_UPDATES)
        if config.IS_PACKAGED:
            self.update_switch.pack_forget()

        # Reset button
        reset = ctk.CTkButton(sc, text="Reset to Defaults",
            fg_color="transparent", border_width=1, border_color=BDR,
            text_color=MUT, hover_color=CRD2, corner_radius=8,
            font=_f(11), height=30, command=self.reset_all_settings)
        self._sett_tabs["Advanced"].append((reset, dict(anchor="w", padx=18, pady=(12, 24))))

        tab("About")
        self._build_about(grp, row)

        self.sett_tabbar.set("General")
        self.show_settings_tab("General")
        return v

    def show_settings_tab(self, name: str) -> None:
        for items in self._sett_tabs.values():
            for w, _kw in items:
                w.pack_forget()
        for w, kw in self._sett_tabs.get(name, []):
            w.pack(**kw)
        if name == "Audio" and hasattr(self, "mic_option"):
            self._load_mics()          # earphones may have been plugged in since
        try:
            self._sett_scroll._parent_canvas.yview_moveto(0)
        except Exception:
            pass
        if self.sett_tabbar.get() != name:
            self.sett_tabbar.set(name)

    def _build_about(self, grp: Callable, row: Callable) -> None:
        import webbrowser
        card = grp("ABOUT")
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=18, pady=(16, 6))
        ctk.CTkLabel(top, text="Bolo", font=_f(26, "bold"), text_color=ACC).pack(anchor="w")
        ctk.CTkLabel(top, text=tr("Version {v} · voice typing for Windows").format(v=config.VERSION),
                     font=_f(12), text_color=TXT).pack(anchor="w")
        ctk.CTkLabel(top, text="Hold a key, speak in Hinglish, English or 10 Indian languages, "
                     "and Bolo types it into any app.", font=_f(11), text_color=MUT,
                     wraplength=560, justify="left").pack(anchor="w", pady=(4, 0))
        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(10, 16))

        def b(text, cmd, primary=False):
            ctk.CTkButton(btns, text=text, height=30, corner_radius=8, font=_f(11),
                          fg_color=ACC if primary else CRD2, hover_color=ACC2 if primary else BDR,
                          text_color="white" if primary else TXT, command=cmd).pack(side="left", padx=(0, 8))
        if not config.IS_PACKAGED:          # Store installs are updated by the Store
            b("Check for updates", self.check_updates_now, primary=True)
        b("Open data folder", lambda: os.startfile(config._get_user_data_dir()))
        b("Open logs", lambda: os.startfile(os.path.join(config._get_user_data_dir(), "logs")))
        b("Copy diagnostics", self.copy_diagnostics)
        b("GitHub", lambda: webbrowser.open("https://github.com/ssdevstudio/bolo-voice-to-text"))
        ctk.CTkLabel(card, text="Window shortcuts: Ctrl+,  Settings   ·   Ctrl+1–4  switch pages   ·   "
                     "Ctrl+W  hide to tray", font=_f(10), text_color=MUT).pack(anchor="w", padx=18, pady=(0, 6))
        self.about_update_lbl = ctk.CTkLabel(card, text="", font=_f(11), text_color=MUT)
        self.about_update_lbl.pack(anchor="w", padx=18, pady=(0, 12))

        priv = grp("PRIVACY")
        ctk.CTkLabel(priv, text=(
            "With the Whisper engine, speech, history and meetings never leave this PC. "
            "AI rewrite only talks to LM Studio / Ollama on 127.0.0.1 — cloud models are refused. "
            "The Google engine sends audio to Google for recognition; choose Whisper to stay offline. "
            "The only other network calls are model downloads and an optional daily update check."),
            font=_f(11), text_color=MUT, wraplength=600, justify="left").pack(anchor="w", padx=18, pady=14)

        cred = grp("CREDITS")
        ctk.CTkLabel(cred, text=(
            "Hinglish speech models: Oriserve Whisper-Hindi2Hinglish (Apex, Swift, Prime), Apache-2.0.\n"
            "Speech engine: faster-whisper / CTranslate2 (MIT). Whisper by OpenAI (MIT).\n"
            "Feature ideas: Hex by Anomaly Innovations (MIT).\n"
            "Bolo is open source under the MIT License."),
            font=_f(11), text_color=MUT, wraplength=600, justify="left").pack(anchor="w", padx=18, pady=14)

    def copy_diagnostics(self) -> None:
        """Versions, hardware, setup and recent errors to the clipboard, for a bug report."""
        self.about_update_lbl.configure(text="Collecting diagnostics…", text_color=MUT)

        def work() -> None:
            try:
                from . import diagnostics
                report = diagnostics.collect(self.app)
                pyperclip.copy(report)
                msg, color = (f"Diagnostics copied ({len(report.splitlines())} lines) — paste them into a "
                              "GitHub issue. No dictation text is included."), SUCCESS
            except Exception as e:
                msg, color = f"Couldn't collect diagnostics: {e}", ERROR
            self.after(0, lambda: self.about_update_lbl.configure(text=msg, text_color=color))
        threading.Thread(target=work, daemon=True).start()

    def check_updates_now(self) -> None:
        self.about_update_lbl.configure(text="Checking…", text_color=MUT)

        def run():
            try:
                from . import updates
                info = updates.check(force=True, raise_errors=True)
            except Exception as e:
                info = None
                err = str(e)
            else:
                err = ""

            def show():
                if info:
                    ver, url = info
                    self.about_update_lbl.configure(
                        text=tr("Bolo {v} is available — click to update.").format(v=ver), text_color=SUCCESS, cursor="hand2")
                    self.about_update_lbl.bind("<Button-1>", lambda _e: self.start_update(ver, url))
                    self.show_update_banner(ver, url)
                elif err:
                    msg = "GitHub is rate-limiting checks, try later" if "403" in err else "you seem to be offline"
                    self.about_update_lbl.configure(text=f"Couldn't check — {msg}.", text_color=ERROR)
                else:
                    self.about_update_lbl.configure(text="You're on the latest version.", text_color=SUCCESS)
            self.after(0, show)
        threading.Thread(target=run, daemon=True).start()


    # ── State ─────────────────────────────────────────────────────────────
    def set_listening_state(self, state: str, text: str = "") -> None:
        if state == "listening":
            self.mic_orb.start(); self.waveform.color=ACC; self.waveform.start()
            self.status_lbl.configure(text="Listening…", text_color=ACC)
            self.live_lbl.configure(text="")
            self.status_badge.configure(text="  ●  Recording  ", text_color=ACC, fg_color=config.TINT_RED)
        elif state == "processing":
            self.mic_orb.processing(); self.waveform.stop()
            self.status_lbl.configure(text="Processing…", text_color=WARN)
            self.status_badge.configure(text="  ●  Processing  ", text_color=WARN, fg_color=config.TINT_AMBER)
        else:
            self.mic_orb.stop(); self.waveform.stop()
            self.status_lbl.configure(text="Ready to transcribe", text_color=TXT)
            self.status_badge.configure(text="  ●  Idle  ", text_color=MUT, fg_color=CRD)

    def update_ui_language(self, lang_code: str) -> None:
        for label, c in config.SUPPORTED_LANGUAGES.items():
            if c == lang_code:
                try:
                    self.lang_option.set(label)
                except Exception:
                    pass
                # Update dashboard header badge — short form for compactness
                short = label.split(" (")[0]   # "English (India)" -> "English"
                try:
                    self.lang_badge.configure(text=f"  {short}  ")
                except Exception:
                    pass
                break

    # ── History ───────────────────────────────────────────────────────────
    def _on_history_search(self, _e: Optional[Any] = None) -> None:
        if self._search_job:
            self.after_cancel(self._search_job)
        self._search_job = self.after(200, self.refresh_history)

    def refresh_history(self) -> None:
        self._search_job = None
        items = config.secure_json_read(config._get_history_path(), default=[])
        if not isinstance(items, list):
            items = []
        query = self.history_search.get().strip().lower() if hasattr(self, "history_search") else ""
        total = len(items)
        if query:
            items = history.search(query, items)

        for w in self.history_scroll.winfo_children():
            w.destroy()
        if not items:
            msg = f"No matches for “{query}”." if query and total else "No transcriptions yet."
            ctk.CTkLabel(self.history_scroll, text=msg,
                font=_f(14), text_color=MUT).pack(pady=60)
            return
        for e in reversed(items[-200:]):  # newest first; cap widgets for speed
            HistoryCard(self.history_scroll, e.get("text", ""), e.get("time", ""), e,
                        on_fix=self._fix_history_entry).pack(fill="x", pady=5)

    def _fix_history_entry(self, entry: dict) -> None:
        """Correct a dictation; Bolo learns the misheard words for next time."""
        old = entry.get("text", "")

        def save(new: str) -> bool:
            new = new.strip()
            if not new or new == old:
                return True
            pairs = text_output.corrections_between(old, new)
            terms = text_output.vocabulary_from_correction(old, new)
            if pairs or terms:
                lines = [f"   “{h}”  →  “{m}”" for h, m in pairs[:12]]
                if terms:
                    lines.append("   Vocabulary: " + ", ".join(terms[:12]))
                if messagebox.askyesno(
                        "Learn from this fix?",
                        "Bolo will write these correctly from now on:\n\n" + "\n".join(lines) +
                        "\n\nYou can change them any time under Settings → Words & AI.", parent=self):
                    text_output.remember_corrections(pairs, terms)
            history.update_text(entry.get("time", ""), old, new)
            try:
                pyperclip.copy(new)
            except Exception:
                pass
            self.after(50, self.refresh_history)
            return True

        self._open_text_editor(
            "Fix this dictation",
            "Correct the words Bolo got wrong and click Save. Bolo remembers misheard words "
            "and names for next time, and copies the corrected text to the clipboard.",
            old, save)

    def clear_history(self) -> None:
        if not messagebox.askyesno("Clear History", "Delete all transcription history?\n\nThis cannot be undone."):
            return
        config.secure_json_write(config._get_history_path(), [])
        self.refresh_history()

    # ── Callbacks ─────────────────────────────────────────────────────────
    def change_language(self, choice: str) -> None:
        code = config.SUPPORTED_LANGUAGES[choice]
        config.save_setting("DEFAULT_LANGUAGE", code); self.on_settings_change("language", code)
        self.update_engine_info()

    def change_hotkey(self, choice: str) -> None:
        # Validate hotkey before saving
        if not config.save_setting("ACTIVATION_KEY", choice):
            # Show error message to user
            self._show_hotkey_error(choice)
            # Reset to current valid hotkey
            self.hotkey_option.set(config.ACTIVATION_KEY)
            return
        self.on_settings_change("hotkey", choice)
        self.refresh_hotkey_hint()

    def refresh_hotkey_hint(self) -> None:
        key = config.ACTIVATION_KEY.upper()
        if config.MOUSE_BUTTON in ("x1", "x2"):
            key += tr(" or MOUSE ") + tr("BACK" if config.MOUSE_BUTTON == "x1" else "FORWARD")
        if config.SHORTCUT_MODE == "toggle":
            self.hotkey_lbl.configure(text=tr("Tap  {key}  to start / stop").format(key=key))
        else:
            self.hotkey_lbl.configure(text=tr("Hold  {key}  to record").format(key=key))

    def change_mouse_button(self, choice: str) -> None:
        from .mouse_hook import CHOICES as _MOUSE
        value = next((k for k, v in _MOUSE.items() if v == choice), "off")
        if not config.save_setting("MOUSE_BUTTON", value):
            self.mouse_option.set(_MOUSE.get(config.MOUSE_BUTTON, "Off"))
            return
        self.on_settings_change("mouse_button", value)

    def change_shortcut_mode(self, choice: str) -> None:
        mode = choice.lower()
        if not config.save_setting("SHORTCUT_MODE", mode):
            self.mode_option.set(config.SHORTCUT_MODE.capitalize())
            return
        self.on_settings_change("shortcut_mode", mode)

    def toggle_paste_last(self) -> None:
        v = bool(self.paste_last_switch.get())
        if not config.save_setting("PASTE_LAST_ENABLED", v):
            self._flash_save_error("PASTE_LAST_ENABLED", self.paste_last_switch, v)
            return
        self.on_settings_change("paste_last", v)

    def change_retention(self, choice: str) -> None:
        try:
            days = int(choice.split()[0])
        except (ValueError, IndexError):
            return
        if config.save_setting("HISTORY_RETENTION_DAYS", days):
            from .utils import purge_old_history
            purge_old_history(days)
            self.refresh_history()

    def _bool_setting(self, key: str, switch: Any, event: Optional[str]) -> None:
        v = bool(switch.get())
        if not config.save_setting(key, v):
            self._flash_save_error(key, switch, v)
            return
        if event:
            self.on_settings_change(event, v)

    def change_mic(self, choice: str) -> None:
        name = "" if choice == "Windows default" else choice
        if config.save_setting("INPUT_DEVICE", name):
            self.on_settings_change("mic", name)

    def _load_mics(self) -> None:
        def work() -> None:
            try:
                from .audio_engine import AudioEngine
                names = ["Windows default"] + AudioEngine.list_input_devices()
            except Exception:
                names = ["Windows default"]
            self.after(0, lambda: self.mic_option.configure(values=names))
        threading.Thread(target=work, daemon=True).start()

    def change_ai_model(self, choice: str) -> None:
        name = "" if choice.startswith("Auto") else choice
        if config.save_setting("AI_MODEL", name):
            from .ai_rewrite import REWRITER
            REWRITER.reset()

    def backup_settings(self) -> None:
        from tkinter import filedialog

        from . import backup
        path = filedialog.asksaveasfilename(parent=self, title=tr("Back up settings"),
                                            initialfile=backup.default_filename(), defaultextension=".json",
                                            filetypes=[(tr("Bolo settings"), "*.bolo.json"), ("JSON", "*.json")])
        if not path:
            return
        try:
            backup.export_file(path)
            messagebox.showinfo(tr("Back up settings"), tr("Saved:") + f"\n{path}")
        except Exception as e:
            messagebox.showerror(tr("Back up settings"), str(e))

    def restore_settings(self) -> None:
        from tkinter import filedialog

        from . import backup
        path = filedialog.askopenfilename(parent=self, title=tr("Restore settings"),
                                          filetypes=[(tr("Bolo settings"), "*.bolo.json *.json")])
        if not path:
            return
        if not messagebox.askyesno(tr("Restore settings"), tr(
                "Replace your current settings, vocabulary, text replacements and Output Modes with this backup?\n\n"
                "A copy of your current setup is saved first.")):
            return
        try:
            rep = backup.import_file(path)
        except Exception as e:
            messagebox.showerror(tr("Restore settings"), str(e))
            return
        msg = tr("Restored {n} settings, {v} vocabulary terms and {r} replacements.").format(
            n=rep["settings"], v=rep["vocabulary"], r=rep["replacements"])
        if rep["skipped"]:
            msg += "\n\n" + tr("Skipped:") + "\n" + "\n".join(f"• {k}: {why}" for k, why in rep["skipped"][:8])
        msg += "\n\n" + tr("Restart Bolo now so everything takes effect?")
        if messagebox.askyesno(tr("Restore settings"), msg) and self.app is not None:
            self.app.restart_app()

    def _needs_restart(self) -> None:
        if not self.restart_row.winfo_ismapped():
            self.restart_row.pack(fill="x", padx=18, pady=(0, 12))

    def change_theme(self, choice: str) -> None:
        value = next((k for k, v in self._theme_labels.items() if v == choice), "dark")
        if config.save_setting("UI_THEME", value) and config.theme_name(value) != config.ACTIVE_THEME:
            self._needs_restart()

    def change_ui_language(self, choice: str) -> None:
        from .i18n import LANGUAGES, active
        value = next((k for k, v in LANGUAGES.items() if v == choice), "en")
        if config.save_setting("UI_LANGUAGE", value) and value != getattr(self, "_built_language", active()):
            self._needs_restart()

    def change_meeting_detect(self, choice: str) -> None:
        value = next((k for k, v in self._md_labels.items() if v == choice), "ask")
        if not config.save_setting("MEETING_DETECT", value):
            self.md_option.set(self._md_labels.get(config.MEETING_DETECT, "Ask me"))

    def toggle_encrypt_history(self) -> None:
        v = bool(self.enc_switch.get())
        if not config.save_setting("ENCRYPT_HISTORY", v):
            self._flash_save_error("ENCRYPT_HISTORY", self.enc_switch, v)
            return

        def work() -> None:
            from . import history as _h
            n = _h.reencrypt()
            print(f"[Privacy] Encryption {'on' if v else 'off'}: rewrote {n} file(s)")
        threading.Thread(target=work, daemon=True).start()

    def change_gpu_idle(self, choice: str) -> None:
        config.save_setting("GPU_IDLE_UNLOAD_MIN", 0 if choice == "Never" else int(choice.split()[0]))

    def change_ai_idle(self, choice: str) -> None:
        config.save_setting("AI_IDLE_STOP_MIN", int(choice.split()[0]))

    def change_ai_timeout(self, choice: str) -> None:
        config.save_setting("AI_TIMEOUT", float(choice.rstrip("s")))

    def refresh_ai_models(self) -> None:
        self.ai_status.configure(text="Looking for LM Studio / Ollama…", text_color=MUT)

        def work() -> None:
            from . import ai_rewrite, ai_server
            ep = ai_rewrite.detect_endpoint()
            models = ai_rewrite.list_models(ep) if ep else None
            # Not running? Ollama's models can be listed from disk without starting it.
            offline = ai_server.ollama_models_offline() if models is None else []
            def done() -> None:
                if models is None:
                    if offline:
                        self.ai_model_option.configure(values=["Auto (smallest)"] + offline)
                    ok = ai_server.SERVER.backend() is not None
                    self.ai_status.configure(text=ai_server.SERVER.describe(),
                                             text_color=MUT if ok else WARN)
                    return
                self.ai_model_option.configure(values=["Auto (smallest)"] + models)
                self.ai_status.configure(text=f"{ep.label}: {len(models)} local model(s)", text_color=SUCCESS)
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def get_faster_ai_model(self) -> None:
        """One click to the recommended small model (fits in GPU memory next to
        the speech model, so rewrites take ~1-3 s instead of ~10-30 s)."""
        from . import ai_server
        from .ai_rewrite import REWRITER
        name, size = ai_server.RECOMMENDED_OLLAMA_MODEL, ai_server.RECOMMENDED_OLLAMA_SIZE_GB

        def use_it() -> None:
            config.save_setting("AI_MODEL", name)
            REWRITER.reset()
            self.ai_model_option.set(name)
            self.ai_status.configure(text=f"Using {name}. Click Test to try it.", text_color=SUCCESS)

        if not ai_server.ollama_exe():
            self.ai_status.configure(text="The faster model comes from Ollama — install it from ollama.com first.",
                                     text_color=WARN)
            return
        if name in ai_server.ollama_models_offline():
            use_it()
            return
        if not messagebox.askyesno(
                "Get a faster AI model",
                f"Download {name} (about {size:.1f} GB) through Ollama?\n\n"
                "It fits in your GPU next to the speech model, so AI rewrites take a couple of seconds. "
                "Runs fully on this PC.", parent=self):
            return
        self.ai_fast_btn.configure(state="disabled")

        def work() -> None:
            def prog(frac: float, text: str) -> None:
                self.after(0, lambda: self.ai_status.configure(
                    text=f"Downloading {name}: {frac * 100:.0f}%  ({text})", text_color=MUT))
            ok = ai_server.pull_ollama_model(name, prog)
            def done() -> None:
                self.ai_fast_btn.configure(state="normal")
                if ok:
                    use_it()
            self.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def test_ai(self) -> None:
        self.ai_status.configure(text="Testing… (starts the AI server and loads the model if needed, "
                                      "can take ~40 s)", text_color=MUT)
        sample = "um toh kal ki meeting me hum log ne decide kiya ki uh project friday tak ship karenge"

        def work() -> None:
            import time as _t
            from .ai_rewrite import REWRITER
            REWRITER.reset()
            t0 = _t.time()
            out = REWRITER.rewrite(sample, timeout=180)
            dt = _t.time() - t0
            ok = out != sample
            msg = (f"{REWRITER.last_status} — {dt:.1f}s\n“{out}”" if ok else REWRITER.last_status)
            self.after(0, lambda: self.ai_status.configure(text=msg, text_color=SUCCESS if ok else WARN))
        threading.Thread(target=work, daemon=True).start()

    def _copy_mcp_config(self) -> None:
        import json as _json
        cfg = {"mcpServers": {"bolo": {"command": "bolo-cli", "args": ["mcp"]}}}
        pyperclip.copy(_json.dumps(cfg, indent=2))
        self.status_lbl.configure(text="MCP config copied", text_color=SUCCESS)
        self.after(2000, lambda: self.status_lbl.configure(text="Ready to transcribe", text_color=TXT))

    def edit_modes(self) -> None:
        def save(text: str) -> bool:
            err = modes.save_modes_text(text)
            if err:
                messagebox.showerror("Output Modes", err)
                return False
            self.refresh_ai_modes_hint()
            return True
        self._open_text_editor(
            "Output Modes",
            "One [section] per mode. apps = exe names (chrome.exe) or title:<words in the window title>. "
            "fillers / dedupe / ai = yes|no. ai_prompt = what the local AI should do. "
            "vocabulary = names/terms for these apps only (comma separated). "
            "script = a command that reads the text on stdin and prints the new text. [Default] runs everywhere else.",
            modes.load_modes_text(), save)

    # ── Words editors ─────────────────────────────────────────────────────
    def _refresh_words_buttons(self) -> None:
        n_v, n_r = len(text_output.load_vocabulary()), len(text_output.load_replacements())
        self.vocab_btn.configure(text=f"{tr('Edit')} ({n_v})" if n_v else "Edit")
        self.repl_btn.configure(text=f"{tr('Edit')} ({n_r})" if n_r else "Edit")

    def _open_text_editor(self, title: str, hint: str, initial: str,
                          on_save: Callable[[str], bool]) -> None:
        win = ctk.CTkToplevel(self)
        win.title(title)
        win.geometry("520x460")
        win.configure(fg_color=BG)
        win.transient(self)
        win.after(50, win.grab_set)
        ctk.CTkLabel(win, text=title, font=_f(15, "bold"), text_color=TXT, anchor="w").pack(fill="x", padx=18, pady=(16, 2))
        ctk.CTkLabel(win, text=hint, font=_f(11), text_color=MUT, anchor="w", justify="left",
                     wraplength=480).pack(fill="x", padx=18)
        box = ctk.CTkTextbox(win, fg_color=CRD, border_color=BDR, border_width=1, text_color=TXT,
                             corner_radius=10, font=ctk.CTkFont(family="Consolas", size=13))
        box.pack(fill="both", expand=True, padx=18, pady=12)
        box.insert("1.0", initial)
        bar = ctk.CTkFrame(win, fg_color="transparent")
        bar.pack(fill="x", padx=18, pady=(0, 16))
        status = ctk.CTkLabel(bar, text="", font=_f(11), text_color=MUT)
        status.pack(side="left")

        def save() -> None:
            if on_save(box.get("1.0", "end")):
                self._refresh_words_buttons()
                win.destroy()
            else:
                status.configure(text="Could not save — check the log.", text_color=ERROR)

        ctk.CTkButton(bar, text="Save", width=90, fg_color=ACC, hover_color=ACC2, text_color="white",
                      corner_radius=8, font=_f(12), command=save).pack(side="right")
        ctk.CTkButton(bar, text="Cancel", width=90, fg_color=CRD2, hover_color=BDR, text_color=TXT,
                      corner_radius=8, font=_f(12), command=win.destroy).pack(side="right", padx=8)

    def edit_vocabulary(self) -> None:
        self._open_text_editor(
            "Vocabulary",
            "One name or term per line (max 500). Whisper reads them while transcribing, "
            "and Bolo fixes their spelling/casing in every engine's output — e.g. GitHub, WhatsApp, Sharma ji.",
            "\n".join(text_output.load_vocabulary()),
            lambda t: text_output.save_vocabulary(t.splitlines()))

    def edit_replacements(self) -> None:
        self._open_text_editor(
            "Text Replacements",
            "One rule per line:  phrase => output.  Case-insensitive, whole words only, longest match wins. "
            "Leave the output empty to delete a filler (um =>). Use \\n for a new line. Lines starting with # are ignored.",
            text_output.format_replacement_lines(text_output.load_replacements()) or
            "# examples\n# mera email => me@example.com\n# um =>\n",
            lambda t: text_output.save_replacements(text_output.parse_replacement_lines(t)))

    def _show_hotkey_error(self, invalid_choice: str) -> None:
        """Show error message when hotkey validation fails."""
        valid_list = ", ".join(sorted(config.VALID_HOTKEYS))
        msg = f"Invalid hotkey: '{invalid_choice}' — valid: {valid_list}"
        # Update status label with error
        self.status_lbl.configure(text=msg, text_color=ERROR)
        # Schedule status reset after 3 seconds
        self.after(3000, lambda: self.status_lbl.configure(
            text="Ready to transcribe", text_color=TXT))
        print(f"[GUI] Hotkey validation failed for: {invalid_choice}")

    def _flash_save_error(self, setting: str, switch: Optional[Any] = None, value: bool = False) -> None:
        """Revert a toggle switch and flash a transient error if save_setting fails.

        Without this, a disk/permissions failure leaves the switch flipped in
        the UI while config stays at the old value — silent UI/config desync.
        """
        if switch is not None:
            (switch.select if not value else switch.deselect)()
        self.status_lbl.configure(
            text=f"Couldn't save '{setting}' (disk write failed)", text_color=ERROR)
        self.after(3000, lambda: self.status_lbl.configure(
            text="Ready to transcribe", text_color=TXT))
        print(f"[GUI] Save failed for {setting}")

    def toggle_beeps(self) -> None:
        v = bool(self.beep_switch.get())
        if config.save_setting("BEEP_ON_START", v) and config.save_setting("BEEP_ON_END", v):
            return
        self._flash_save_error("BEEP_ON_START", self.beep_switch, v)

    def change_engine(self, choice: str) -> None:
        code = config.TRANSCRIPTION_ENGINES[choice]
        config.save_setting("TRANSCRIPTION_ENGINE", code)
        self.on_settings_change("engine", code)
        self._toggle_whisper_ui(code); self.update_engine_info()

    def change_model(self, choice: str) -> None:
        config.save_setting("WHISPER_MODEL", choice); self.on_settings_change("model", choice)
        self.refresh_download_button(); self.update_model_description(); self.update_engine_info()

    def update_model_description(self) -> None:
        self.model_desc_label.configure(
            text=config.WHISPER_MODEL_DESCRIPTIONS.get(config.WHISPER_MODEL, ""))

    def update_engine_info(self) -> None:
        e = config.TRANSCRIPTION_ENGINE
        if e == "google":
            t = tr("Engine: Google Speech (online)")
        elif config.DEFAULT_LANGUAGE == "xx-HI":
            m = hinglish_models.MODELS.get(self._hinglish_target())
            name = m.label.split(" —")[0] if m else "Zero-STT"
            t = tr("Engine: {name} Hinglish model · on this PC").format(name=name)
        else:
            t = tr("Engine: Whisper {m} · on this PC").format(m=config.WHISPER_MODEL)
        if hasattr(self, "engine_info_label"): self.engine_info_label.configure(text=t)

    def _toggle_whisper_ui(self, engine: str) -> None:
        s = "normal" if engine == "whisper" else "disabled"
        self.model_option.configure(state=s); self.download_btn.configure(state=s)
        self.model_desc_label.configure(text_color=MUT if engine != "whisper" else MUT)

    def download_whisper_model(self) -> None:
        # CRITICAL: Prevent multiple simultaneous downloads
        if hasattr(self, '_is_downloading') and self._is_downloading:
            print("[GUI] Download already in progress, ignoring duplicate request")
            return
        self._is_downloading = True
        self.download_btn.configure(text="Downloading...", state="disabled", fg_color=config.DISABLED_BG)
        self.on_settings_change("download_model", None)

    def on_download_progress(self, mb: float, status_text: str) -> None:
        """Called from poller thread; schedule a GUI update on the main thread."""
        def update():
            try:
                self.download_btn.configure(text=f"{mb:.0f} MB")
                if hasattr(self, 'model_desc_label'):
                    self.model_desc_label.configure(text=status_text)
            except Exception:
                pass
        try:
            self.after(0, update)
        except Exception:
            pass

    def on_zero_stt_progress(self, mb: float, status_text: str) -> None:
        """Called from poller thread; schedule a GUI update on the main thread."""
        def update():
            try:
                if isinstance(mb, (int, float)) and mb > 0:
                    self.zero_stt_btn.configure(text=f"{mb:.0f} MB")
                self.zero_stt_status.configure(text=status_text)
            except Exception:
                pass
        try:
            self.after(0, update)
        except Exception:
            pass

    def refresh_download_button(self) -> None:
        try:
            if is_whisper_model_downloaded(config.WHISPER_MODEL):
                self.download_btn.configure(text="✓ Downloaded", state="disabled",
                    fg_color=CRD2, text_color=MUT)
            else:
                self.download_btn.configure(text="Download", state="normal",
                    fg_color=ACC, text_color="white")
        except OSError: pass

    def toggle_startup(self) -> None:
        v = bool(self.startup_switch.get())
        saved = config.save_setting("RUN_ON_STARTUP", v)
        if not set_run_on_startup(config.APP_NAME, v):
            saved = False
        if not saved:
            self._flash_save_error("RUN_ON_STARTUP", self.startup_switch, v)

    def toggle_auto_energy(self) -> None:
        v = bool(self.auto_energy_switch.get())
        if config.save_setting("AUTO_ENERGY_THRESHOLD", v):
            self.on_settings_change("auto_energy", v)
        else:
            self._flash_save_error("AUTO_ENERGY_THRESHOLD", self.auto_energy_switch, v)

    def change_pre_roll(self, choice: str) -> None:
        v = float(choice.replace("s", ""))
        config.save_setting("PRE_ROLL_SECONDS", v)
        self.on_settings_change("pre_roll", v)

    def change_post_roll(self, choice: str) -> None:
        v = float(choice.replace("s", ""))
        config.save_setting("POST_ROLL_SECONDS", v)
        self.on_settings_change("post_roll", v)

    def change_longpress(self, choice: str) -> None:
        v = int(choice.replace("ms", "")) / 1000.0
        config.save_setting("LONG_PRESS_THRESHOLD", v)
        self.on_settings_change("longpress", v)

    def toggle_auto_punct(self) -> None:
        v = bool(self.auto_punct_switch.get())
        if not config.save_setting("AUTO_PUNCTUATION", v):
            self._flash_save_error("AUTO_PUNCTUATION", self.auto_punct_switch, v)

    def toggle_capitalize(self) -> None:
        v = bool(self.capitalize_switch.get())
        if not config.save_setting("CAPITALIZE_FIRST", v):
            self._flash_save_error("CAPITALIZE_FIRST", self.capitalize_switch, v)

    def toggle_spoken_commands(self) -> None:
        v = bool(self.spoken_cmd_switch.get())
        if not config.save_setting("SPOKEN_COMMANDS", v):
            self._flash_save_error("SPOKEN_COMMANDS", self.spoken_cmd_switch, v)

    # ── Hinglish model ────────────────────────────────────────────────
    def change_hinglish_model(self, label: str) -> None:
        key = next((k for k, v in self._hinglish_labels.items() if v == label), "auto")
        if not config.save_setting("HINGLISH_MODEL", key):
            return
        self.refresh_hinglish_button()
        self.on_settings_change("hinglish_model", key)
        self.update_engine_info()

    def _hinglish_target(self) -> str:
        app = getattr(self, "app", None)
        eng = getattr(app, "audio_engine", None)
        if eng is not None:
            return eng.preferred_hinglish_key()
        return hinglish_models.resolve(config.HINGLISH_MODEL, False)

    def refresh_hinglish_button(self) -> None:
        try:
            key = self._hinglish_target()
            m = hinglish_models.MODELS.get(key)
            if m is None:
                self.hinglish_btn.configure(text="Not needed", state="disabled", fg_color=CRD2, text_color=MUT)
                self.hinglish_status.configure(text="Using the old Zero-STT model.")
            elif hinglish_models.is_downloaded(key):
                self.hinglish_btn.configure(text="✓ Ready", state="disabled", fg_color=CRD2, text_color=MUT)
                self.hinglish_status.configure(text=f"{m.label} · {m.description}")
            elif hinglish_models.is_downloading(key):
                self.hinglish_btn.configure(text="Downloading…", state="disabled", fg_color=config.DISABLED_BG)
            else:
                self.hinglish_btn.configure(text=tr("Download {n} MB").format(n=m.size_mb), state="normal",
                                            fg_color=ACC, text_color="white")
                self.hinglish_status.configure(text=f"{m.label} · {m.description}")
        except Exception:
            pass

    def download_hinglish(self) -> None:
        self.hinglish_btn.configure(text="Downloading…", state="disabled", fg_color=config.DISABLED_BG)
        self.on_settings_change("download_hinglish", None)

    def on_hinglish_progress(self, mb: float, status: str) -> None:
        try:
            self.hinglish_btn.configure(text=f"{mb:.0f} MB", state="disabled", fg_color=config.DISABLED_BG)
            self.hinglish_status.configure(text=status, text_color=MUT)
        except Exception:
            pass

    def on_hinglish_complete(self, ok: bool) -> None:
        try:
            if not ok:
                self.hinglish_status.configure(text="Download failed — check your internet and try again.",
                                               text_color=ERROR)
            self.refresh_hinglish_button()
            if ok:
                self.hinglish_status.configure(text_color=SUCCESS)
                self.after(4000, lambda: self.hinglish_status.configure(text_color=MUT))
        except Exception:
            pass

    def refresh_ai_modes_hint(self) -> None:
        try:
            names = modes.modes_using_ai()
            if names:
                txt = tr("AI runs only in these Output Modes: {names}. Other apps get the text straight from the "
                         "speech model. Change this under Output Modes (ai = yes).").format(names=", ".join(names))
            else:
                txt = tr("No Output Mode has ai = yes, so AI never runs. Edit Output Modes to turn it on.")
            self.ai_modes_lbl.configure(text=txt)
        except Exception:
            pass

    def download_zero_stt(self) -> None:
        """Trigger zero-stt download via main app callback."""
        if getattr(self, '_zero_stt_downloading', False):
            return
        self._zero_stt_downloading = True
        self.zero_stt_btn.configure(text="Downloading...", state="disabled", fg_color=config.DISABLED_BG)
        self.zero_stt_status.configure(text="This can take a few minutes...")
        self.on_settings_change("download_zero_stt", None)

    def on_zero_stt_complete(self, success: bool) -> None:
        """Called from main app after zero-stt download finishes."""
        self._zero_stt_downloading = False
        if success:
            self.zero_stt_status.configure(text="Downloaded successfully.", text_color=SUCCESS)
        else:
            self.zero_stt_status.configure(text="Download failed. Check console / network.", text_color=ERROR)
        self.refresh_zero_stt_button()
        self.after(4000, lambda: self.zero_stt_status.configure(text="", text_color=MUT))

    def refresh_zero_stt_button(self) -> None:
        try:
            from .audio_engine import is_zero_stt_downloaded
            if is_zero_stt_downloaded():
                self.zero_stt_btn.configure(text="✓ Downloaded", state="disabled",
                    fg_color=CRD2, text_color=MUT)
            else:
                self.zero_stt_btn.configure(text="Download (~1 GB)", state="normal",
                    fg_color=ACC, text_color="white")
        except Exception:
            pass

    def reset_all_settings(self) -> None:
        """Reset all settings to defaults, then sync GUI controls.

        Avoids triggering the change_* callbacks (which would each write to
        disk separately). config.reset_settings() removes the file in one go.
        """
        if not messagebox.askyesno("Reset Settings", "Reset all settings to defaults?\n\nThis does not delete history."):
            return
        config.reset_settings()
        # Sync GUI without firing callbacks
        self.hotkey_option.set(config.ACTIVATION_KEY)
        self.longpress_option.set(f"{int(config.LONG_PRESS_THRESHOLD * 1000)}ms")
        (self.beep_switch.select if config.BEEP_ON_START else self.beep_switch.deselect)()
        (self.paste_last_switch.select if config.PASTE_LAST_ENABLED else self.paste_last_switch.deselect)()
        self.mode_option.set(config.SHORTCUT_MODE.capitalize())
        self.mouse_option.set("Off")
        self.on_settings_change("mouse_button", config.MOUSE_BUTTON)
        for sw_, val in ((self.double_tap_switch, config.DOUBLE_TAP_LOCK), (self.annotate_switch, config.ANNOTATE_ENABLED),
                         (self.live_switch, config.LIVE_PREVIEW), (self.ai_switch, config.AI_ENABLED),
                         (self.overlay_switch, config.SHOW_OVERLAY),
                         (self.api_switch, config.API_ENABLED), (self.update_switch, config.CHECK_UPDATES)):
            (sw_.select if val else sw_.deselect)()
        self.mic_option.set("Windows default")
        self.ai_model_option.set("Auto (smallest)")
        self.hinglish_option.set(self._hinglish_labels.get(config.HINGLISH_MODEL, self._hinglish_labels["auto"]))
        self.refresh_hinglish_button()
        for ev, val in (("double_tap", config.DOUBLE_TAP_LOCK), ("annotate", config.ANNOTATE_ENABLED),
                        ("ai", config.AI_ENABLED), ("api", config.API_ENABLED), ("mic", "")):
            self.on_settings_change(ev, val)
        self.on_settings_change("shortcut_mode", config.SHORTCUT_MODE)
        self.on_settings_change("paste_last", config.PASTE_LAST_ENABLED)
        (self.startup_switch.select if config.RUN_ON_STARTUP else self.startup_switch.deselect)()
        (self.auto_energy_switch.select if config.AUTO_ENERGY_THRESHOLD else self.auto_energy_switch.deselect)()
        (self.auto_punct_switch.select if config.AUTO_PUNCTUATION else self.auto_punct_switch.deselect)()
        (self.capitalize_switch.select if config.CAPITALIZE_FIRST else self.capitalize_switch.deselect)()
        (self.spoken_cmd_switch.select if config.SPOKEN_COMMANDS else self.spoken_cmd_switch.deselect)()
        self.update_ui_language(config.DEFAULT_LANGUAGE)
        eng = next((label for label, c in config.TRANSCRIPTION_ENGINES.items()
                    if c == config.TRANSCRIPTION_ENGINE), "")
        if eng:
            self.engine_option.set(eng)
        self.model_option.set(config.WHISPER_MODEL)
        self._toggle_whisper_ui(config.TRANSCRIPTION_ENGINE)
        self.update_engine_info()
        self.update_model_description()
        self.refresh_hotkey_hint()
        # Sync OS-level state that doesn't live in settings.json
        set_run_on_startup(config.APP_NAME, config.RUN_ON_STARTUP)
        self.on_settings_change("hotkey", config.ACTIVATION_KEY)
        self.on_settings_change("longpress", config.LONG_PRESS_THRESHOLD)
        self.on_settings_change("language", config.DEFAULT_LANGUAGE)

    # ── Window ────────────────────────────────────────────────────────────
    def _initial_geometry(self) -> str:
        """Last size/position if it still fits on a screen, else 960x660 centred."""
        import re as _re
        w, h = 960, 660
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        m = _re.fullmatch(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", config.WINDOW_GEOMETRY or "")
        if m:
            gw, gh, gx, gy = map(int, m.groups())
            # Accept it if the title bar is reachable on the virtual desktop
            vx, vy, vw, vh = self._virtual_screen()
            if 820 <= gw <= vw and 560 <= gh <= vh and vx - gw + 120 <= gx <= vx + vw - 120 and vy <= gy <= vy + vh - 60:
                return f"{gw}x{gh}+{gx}+{gy}"
        return f"{w}x{h}+{max(0, (sw - w) // 2)}+{max(0, (sh - h) // 3)}"

    @staticmethod
    def _virtual_screen() -> tuple:
        try:
            import ctypes
            u = ctypes.windll.user32
            return (u.GetSystemMetrics(76), u.GetSystemMetrics(77),   # SM_X/YVIRTUALSCREEN
                    u.GetSystemMetrics(78), u.GetSystemMetrics(79))   # SM_CX/CYVIRTUALSCREEN
        except Exception:
            return (0, 0, 3840, 2160)

    def save_geometry(self) -> None:
        try:
            if self.state() == "normal" and self.winfo_viewable():
                g = self.geometry()
                if g != config.WINDOW_GEOMETRY:
                    config.save_setting("WINDOW_GEOMETRY", g)
        except Exception:
            pass

    def hide_window(self) -> None:
        self.save_geometry()
        self.withdraw()

    def on_close_clicked(self) -> None:
        self.hide_window()
        if self.on_hidden:
            try:
                self.on_hidden()
            except Exception as e:
                print(f"[GUI] on_hidden failed: {e}")
    def show_window(self) -> None:
        self.deiconify(); self.lift(); self.focus_force()
        # Re-raise the correct view after restore
        self.after(50, self._on_restore)


def start_gui(on_settings_change: Callable[..., None], on_exit: Callable[..., None]) -> BildGUI:
    return BildGUI(on_settings_change, on_exit)
