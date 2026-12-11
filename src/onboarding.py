"""First-launch onboarding wizard for Bolo.

Four pages:
    1. Welcome    — what Bolo does, what hotkey
    2. Microphone — live volume meter, confirm mic works
    3. Language   — pick primary language
    4. Practice   — try the hotkey once, see transcribed text

Shown only when config.ONBOARDING_COMPLETED is False. Sets the flag on
"Get started" so it never re-appears (unless user manually resets).
"""

import customtkinter as ctk
from typing import Any, Optional

from . import config

# Reuse GUI colours for visual consistency
BG = config.CONTENT_BG
SB = config.SIDEBAR_BG
CRD = config.CARD_BG
ACC = config.ACCENT_COLOR
TXT = config.TEXT_PRIMARY
MUT = config.TEXT_MUTED
BDR = config.BORDER_COLOR
FONT = config.FONT_FAMILY


def _f(sz: int, w: str = "normal") -> Any:
    return ctk.CTkFont(family=FONT, size=sz, weight=w)


class OnboardingWizard(ctk.CTkToplevel):
    """Modal first-run wizard. Parent is the main BildGUI window."""

    def __init__(self, parent: Any, audio_engine: Any) -> None:
        super().__init__(parent)
        self.parent = parent
        self.audio_engine = audio_engine
        self._volume_anim_running = False
        self._chosen_lang = config.DEFAULT_LANGUAGE
        self._chosen_engine = "whisper"   # private, on-device by default

        self.title(f"Welcome to {config.APP_NAME}")
        self.geometry("600x470")
        self.resizable(False, False)
        self.configure(fg_color=BG)
        self.transient(parent)
        try:
            self.grab_set()
        except Exception:
            pass

        # Build pages
        self._pages = [
            self._build_welcome,
            self._build_mic,
            self._build_language,
            self._build_engine,
            self._build_practice,
        ]
        self._page_idx = 0

        # Page container + nav bar
        self._page_container = ctk.CTkFrame(self, fg_color=BG)
        self._page_container.pack(fill="both", expand=True)

        nav = ctk.CTkFrame(self, fg_color=SB, height=56)
        nav.pack(fill="x", side="bottom")
        nav.pack_propagate(False)
        ctk.CTkFrame(nav, height=1, fg_color=BDR).pack(fill="x")

        self._step_label = ctk.CTkLabel(nav, text="", font=_f(10), text_color=MUT)
        self._step_label.pack(side="left", padx=20)

        self._next_btn = ctk.CTkButton(
            nav, text="Next  >", width=110, height=34,
            fg_color=ACC, hover_color=config.ACCENT_HOVER, text_color="white",
            corner_radius=8, font=_f(12, "bold"),
            command=self._on_next,
        )
        self._next_btn.pack(side="right", padx=14, pady=10)

        self._back_btn = ctk.CTkButton(
            nav, text="<  Back", width=90, height=34,
            fg_color="transparent", hover_color=CRD, text_color=MUT,
            border_width=1, border_color=BDR,
            corner_radius=8, font=_f(12),
            command=self._on_back,
        )
        self._back_btn.pack(side="right", padx=(0, 4), pady=10)

        self._skip_btn = ctk.CTkButton(
            nav, text="Skip", width=70, height=34,
            fg_color="transparent", hover_color=CRD, text_color=MUT,
            corner_radius=8, font=_f(11),
            command=self._on_skip,
        )
        self._skip_btn.pack(side="right", padx=(0, 4), pady=10)

        self._show_page(0)
        self.protocol("WM_DELETE_WINDOW", self._on_skip)

    # ── Page navigation ────────────────────────────────────────────────────
    def _show_page(self, idx: int) -> None:
        # Stop any background polling from the previous page
        self._volume_anim_running = False

        for w in self._page_container.winfo_children():
            w.destroy()
        self._page_idx = idx
        self._pages[idx]()

        # Update step label + button text
        self._step_label.configure(text=f"Step {idx + 1} of {len(self._pages)}")
        self._back_btn.configure(state="normal" if idx > 0 else "disabled")
        self._next_btn.configure(text="Finish" if idx == len(self._pages) - 1 else "Next  >")

    def _on_next(self) -> None:
        if self._page_idx == len(self._pages) - 1:
            self._finish()
        else:
            self._show_page(self._page_idx + 1)

    def _on_back(self) -> None:
        if self._page_idx > 0:
            self._show_page(self._page_idx - 1)

    def _on_skip(self) -> None:
        # User dismissed wizard — mark complete so it doesn't reopen
        self._finish()

    def _finish(self) -> None:
        config.save_setting("ONBOARDING_COMPLETED", True)
        if self._chosen_engine != config.TRANSCRIPTION_ENGINE:
            config.save_setting("TRANSCRIPTION_ENGINE", self._chosen_engine)
            try:
                self.parent.on_settings_change("engine", self._chosen_engine)
                self.parent.update_engine_info()
            except Exception:
                pass
        if self._chosen_lang and self._chosen_lang != config.DEFAULT_LANGUAGE:
            config.save_setting("DEFAULT_LANGUAGE", self._chosen_lang)
            # Notify main app so audio engine / tray update
            try:
                self.parent.update_ui_language(self._chosen_lang)
                self.parent.on_settings_change("language", self._chosen_lang)
            except Exception:
                pass
        self._volume_anim_running = False
        try:
            self.grab_release()
        except Exception:
            pass
        self.destroy()

    # ── Page 1: Welcome ───────────────────────────────────────────────────
    def _build_welcome(self) -> None:
        f = ctk.CTkFrame(self._page_container, fg_color=BG)
        f.pack(fill="both", expand=True, padx=40, pady=(40, 20))

        ctk.CTkLabel(f, text=f"Welcome to {config.APP_NAME}",
                     font=_f(26, "bold"), text_color=ACC).pack(anchor="w")
        ctk.CTkLabel(f, text="Voice-to-text for India",
                     font=_f(12), text_color=MUT).pack(anchor="w", pady=(2, 24))

        body = (
            "Bolo lets you dictate text into any application — email, browser,\n"
            "code editor, chat — using your voice in 12 Indian languages plus\n"
            "Hinglish.\n\n"
            f"How it works:\n"
            f"   1.  Click into any text field\n"
            f"   2.  Hold the {config.ACTIVATION_KEY.upper()} key and speak\n"
            f"   3.  Release — your words appear where the cursor is\n\n"
            "No typing. No copy-paste. Just hold and speak."
        )
        ctk.CTkLabel(f, text=body, font=_f(13), text_color=TXT,
                     justify="left", anchor="w").pack(anchor="w")

    # ── Page 2: Microphone check ──────────────────────────────────────────
    def _build_mic(self) -> None:
        f = ctk.CTkFrame(self._page_container, fg_color=BG)
        f.pack(fill="both", expand=True, padx=40, pady=(40, 20))

        ctk.CTkLabel(f, text="Check your microphone",
                     font=_f(22, "bold"), text_color=TXT).pack(anchor="w")
        ctk.CTkLabel(f, text="Speak now — you should see the bar move.",
                     font=_f(12), text_color=MUT).pack(anchor="w", pady=(2, 24))

        # Live volume bar (canvas)
        self._vol_canvas = ctk.CTkCanvas(f, width=460, height=40,
                                         bg=BG, highlightthickness=0)
        self._vol_canvas.pack(pady=(8, 16))

        self._mic_hint = ctk.CTkLabel(f, text="Waiting for input...",
                                      font=_f(11), text_color=MUT)
        self._mic_hint.pack(anchor="w")

        self._volume_anim_running = True
        self._animate_volume()

    def _animate_volume(self) -> None:
        """Pulled from audio_engine.current_volume; refreshed at ~30 Hz."""
        if not self._volume_anim_running:
            return
        try:
            vol = float(getattr(self.audio_engine, "current_volume", 0))
            # Normalize: typical speech RMS ~500-3000
            norm = min(1.0, vol / 3000.0)
            c = self._vol_canvas
            c.delete("all")
            w, h = 460, 40
            # Background
            c.create_rectangle(0, h // 2 - 6, w, h // 2 + 6,
                               fill=CRD, outline="")
            # Filled portion
            fill_w = int(w * norm)
            c.create_rectangle(0, h // 2 - 6, fill_w, h // 2 + 6,
                               fill=ACC, outline="")
            # Update hint
            if norm > 0.05:
                self._mic_hint.configure(
                    text=f"Good signal detected ({int(norm * 100)}%)",
                    text_color=config.SUCCESS_COLOR,
                )
            else:
                self._mic_hint.configure(
                    text="No signal — try speaking louder or check mic permissions.",
                    text_color=MUT,
                )
        except Exception:
            pass
        if self._volume_anim_running:
            self.after(33, self._animate_volume)

    # ── Page 3: Language ──────────────────────────────────────────────────
    def _build_language(self) -> None:
        f = ctk.CTkFrame(self._page_container, fg_color=BG)
        f.pack(fill="both", expand=True, padx=40, pady=(40, 20))

        ctk.CTkLabel(f, text="Pick your main language",
                     font=_f(22, "bold"), text_color=TXT).pack(anchor="w")
        ctk.CTkLabel(f, text="You can switch any time from the dashboard or system tray.",
                     font=_f(12), text_color=MUT).pack(anchor="w", pady=(2, 24))

        self._lang_var = ctk.StringVar(value=self._lang_label_for(self._chosen_lang))
        opts = list(config.SUPPORTED_LANGUAGES.keys())
        menu = ctk.CTkOptionMenu(
            f, values=opts, variable=self._lang_var,
            fg_color=CRD, button_color=ACC, button_hover_color=config.ACCENT_HOVER,
            dropdown_fg_color=SB, dropdown_text_color=TXT,
            text_color=TXT, corner_radius=8, font=_f(13),
            dropdown_font=_f(12), width=280, height=38,
            command=self._on_lang_pick,
        )
        menu.pack(anchor="w", pady=(8, 4))

        ctk.CTkLabel(f, text="Hinglish is recommended for Hindi+English mix.",
                     font=_f(10), text_color=MUT).pack(anchor="w", pady=(12, 0))

    def _lang_label_for(self, code: str) -> str:
        for label, c in config.SUPPORTED_LANGUAGES.items():
            if c == code:
                return label
        return next(iter(config.SUPPORTED_LANGUAGES.keys()))

    def _on_lang_pick(self, label: str) -> None:
        self._chosen_lang = config.SUPPORTED_LANGUAGES.get(label, self._chosen_lang)

    # ── Page 4: Where speech recognition runs ─────────────────────────────
    def _build_engine(self) -> None:
        f = ctk.CTkFrame(self._page_container, fg_color=BG)
        f.pack(fill="both", expand=True, padx=40, pady=(34, 16))
        ctk.CTkLabel(f, text="Where should Bolo listen?", font=_f(22, "bold"), text_color=TXT).pack(anchor="w")
        ctk.CTkLabel(f, text="You can change this later in Settings → Speech.",
                     font=_f(12), text_color=MUT).pack(anchor="w", pady=(2, 16))
        hinglish = self._chosen_lang == "xx-HI"
        local_note = ("Best for Hinglish: a Hinglish-trained model (~800 MB, downloads in the background "
                      "on first start)." if hinglish else
                      "Downloads a Whisper speech model in the background on first use.")
        options = (
            ("whisper", "On this PC  ·  recommended", "Private and works offline. " + local_note),
            ("google", "Google Speech  ·  online", "No download, but your audio is sent to Google."),
        )
        self._engine_cards = {}
        for key, title, sub in options:
            card = ctk.CTkFrame(f, fg_color=CRD, corner_radius=12, border_width=2, border_color=BDR,
                                cursor="hand2")
            card.pack(fill="x", pady=5)
            t = ctk.CTkLabel(card, text=title, font=_f(14, "bold"), text_color=TXT, anchor="w")
            t.pack(anchor="w", padx=16, pady=(12, 0))
            d = ctk.CTkLabel(card, text=sub, font=_f(11), text_color=MUT, anchor="w",
                             wraplength=470, justify="left")
            d.pack(anchor="w", padx=16, pady=(2, 12))
            for w in (card, t, d):
                w.bind("<Button-1>", lambda _e, k=key: self._pick_engine(k))
            self._engine_cards[key] = card
        self._pick_engine(self._chosen_engine)

    def _pick_engine(self, key: str) -> None:
        self._chosen_engine = key
        for k, card in self._engine_cards.items():
            card.configure(border_color=ACC if k == key else BDR)

    # ── Page 5: Practice ──────────────────────────────────────────────────
    def _build_practice(self) -> None:
        f = ctk.CTkFrame(self._page_container, fg_color=BG)
        f.pack(fill="both", expand=True, padx=40, pady=(40, 20))

        ctk.CTkLabel(f, text="Try it out",
                     font=_f(22, "bold"), text_color=TXT).pack(anchor="w")
        ctk.CTkLabel(
            f,
            text=(f"Open Notepad (or any app), click where you want to type, hold "
                  f"{config.ACTIVATION_KEY.upper()},\nsay a short sentence and release. Bolo types it for you."),
            font=_f(12), text_color=MUT, justify="left",
        ).pack(anchor="w", pady=(2, 16))

        # Hint card
        card = ctk.CTkFrame(f, fg_color=CRD, corner_radius=10,
                            border_width=1, border_color=BDR)
        card.pack(fill="x", pady=(8, 4))
        ctk.CTkLabel(card, text="Suggested phrase to dictate:",
                     font=_f(10), text_color=MUT, anchor="w").pack(anchor="w", padx=14, pady=(10, 2))
        ctk.CTkLabel(card, text="\"Aaj ka mausam kaisa hai\"",
                     font=_f(14, "bold"), text_color=ACC, anchor="w").pack(anchor="w", padx=14, pady=(0, 10))

        ctk.CTkLabel(f, text=("Tip: tap the key twice quickly for hands-free recording, Esc cancels. "
                              "Ctrl+Alt+V pastes your last dictation again."),
                     font=_f(11), text_color=MUT, wraplength=500, justify="left").pack(anchor="w", pady=(16, 0))


def maybe_show(parent_gui: Any, audio_engine: Any) -> Optional[OnboardingWizard]:
    """Open the wizard on first launch. No-op if already completed."""
    if config.ONBOARDING_COMPLETED:
        return None
    return OnboardingWizard(parent_gui, audio_engine)
