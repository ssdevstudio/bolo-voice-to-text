"""System-tray icon: tooltip with live status, menu, and Windows notifications."""
import threading
from typing import Any, Callable, Optional

import pystray
from PIL import Image, ImageDraw

from . import config
from .i18n import tr

# Tray icon colour per state; the tooltip says the same in words.
_STATE_COLORS = {
    "idle": None,                 # config.ACCENT_COLOR
    "recording": None,            # config.RECORDING_COLOR
    "processing": "#f59e0b",
}
_STATE_TEXT = {
    "idle": "Ready",
    "listening": "Listening…",
    "locked": "Listening (hands-free)…",
    "processing": "Transcribing…",
    "rewriting": "AI is rewriting…",
}
_TIP_MAX = 127                    # Windows tray tooltips are capped at 128 characters


class TrayIcon:
    def __init__(self, on_exit: Callable[..., None], on_lang_change: Callable[..., None]) -> None:
        self.on_exit = on_exit
        self.on_lang_change = on_lang_change
        self.on_show_gui = None
        self.on_show_settings = None
        self.on_reconnect = None
        self.on_meeting = None          # start/stop meeting recording
        self.meeting_active = lambda: False
        self.current_lang_label = "English (India)"
        for label, code in config.SUPPORTED_LANGUAGES.items():
            if code == config.DEFAULT_LANGUAGE:
                self.current_lang_label = label
                break
        self.icon = None
        self._lock = threading.Lock()
        self.volume_provider = None
        self._state = "idle"
        self._images: dict[str, Any] = {}

    # ── Icon ──────────────────────────────────────────────────────────────
    def create_icon_image(self, color: str) -> Any:
        """Five rounded waveform bars, drawn 4× and downsampled (crisp at 16–32 px)."""
        if color in self._images:
            return self._images[color]
        k, n = 4, 64
        big = Image.new("RGBA", (n * k, n * k), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        heights = (0.30, 0.58, 0.86, 0.58, 0.30)
        bar_w, gap = 8.5, 3.6
        total = len(heights) * bar_w + (len(heights) - 1) * gap
        x = (n - total) / 2
        for h in heights:
            top, bottom = (n - n * h) / 2, (n + n * h) / 2
            d.rounded_rectangle((x * k, top * k, (x + bar_w) * k, bottom * k),
                                radius=bar_w * k / 2, fill=color)
            x += bar_w + gap
        img = big.resize((n, n), Image.LANCZOS)
        self._images[color] = img
        return img

    def _color_for(self, state: str) -> str:
        if state in ("listening", "locked", "recording"):
            return config.RECORDING_COLOR
        if state in ("processing", "rewriting"):
            return _STATE_COLORS["processing"]
        return config.ACCENT_COLOR

    # ── Tooltip ───────────────────────────────────────────────────────────
    def tooltip(self, state: Optional[str] = None) -> str:
        state = state or self._state
        lines = [f"{config.APP_NAME} — {tr(_STATE_TEXT.get(state, 'Ready'))}"]
        if state == "idle":
            key = (config.ACTIVATION_KEY or "").upper()
            how = "Tap" if config.SHORTCUT_MODE == "toggle" else "Hold"
            lines.append(f"{self.current_lang_label} · {how} {key} to dictate")
        tip = "\n".join(lines)
        return tip if len(tip) <= _TIP_MAX else tip[:_TIP_MAX - 1] + "…"

    def set_status(self, state: str) -> None:
        """Update tooltip + icon colour. state: idle | listening | locked | processing | rewriting."""
        if state not in _STATE_TEXT:
            state = "idle"
        self._state = state
        if self.icon:
            try:
                self.icon.icon = self.create_icon_image(self._color_for(state))
                self.icon.title = self.tooltip(state)
            except Exception as e:
                print(f"[Tray] status update failed: {e}")

    def refresh_tooltip(self) -> None:
        self.set_status(self._state)

    def notify(self, title: str, message: str) -> None:
        """Windows notification from the tray icon (silently skipped if unsupported)."""
        if not self.icon:
            return
        try:
            self.icon.notify(message, title)
        except Exception as e:
            print(f"[Tray] notify failed: {e}")

    # ── Menu ──────────────────────────────────────────────────────────────
    def _setup_menu(self) -> Any:
        lang_menu = []
        for label, code in config.SUPPORTED_LANGUAGES.items():
            lang_menu.append(pystray.MenuItem(
                label,
                self._make_lang_setter(label, code),
                checked=lambda item, it=label: self.current_lang_label == it,
                radio=True,
            ))

        return pystray.Menu(
            pystray.MenuItem(lambda item: f"{config.APP_NAME} {config.VERSION} — {tr(_STATE_TEXT.get(self._state, 'Ready'))}",
                             None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(tr("Open Bolo"), self._on_dashboard_clicked, default=True),
            pystray.MenuItem(tr("Settings"), self._on_settings_clicked),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(tr("Language"), pystray.Menu(*lang_menu)),
            pystray.MenuItem(
                lambda item: tr("Stop meeting recording" if self.meeting_active() else "Record a meeting"),
                self._on_meeting_clicked),
            pystray.MenuItem(tr("Reconnect microphone"), self._on_reconnect_clicked),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem(tr("Quit Bolo"), self._on_exit_clicked),
        )

    def _on_dashboard_clicked(self, icon: Any, item: Any) -> None:
        if self.on_show_gui:
            self.on_show_gui()

    def _on_settings_clicked(self, icon: Any, item: Any) -> None:
        cb = self.on_show_settings or self.on_show_gui
        if cb:
            cb()

    def _on_reconnect_clicked(self, icon: Any, item: Any) -> None:
        if self.on_reconnect:
            success = self.on_reconnect()
            print(f"[Tray] Mic reconnect {'succeeded' if success else 'failed'}")

    def _on_meeting_clicked(self, icon: Any, item: Any) -> None:
        if self.on_meeting:
            threading.Thread(target=self.on_meeting, daemon=True).start()

    def _make_lang_setter(self, label: str, code: str) -> Callable[[Any, Any], None]:
        def set_lang(icon: Any, item: Any) -> None:
            self.current_lang_label = label
            self.on_lang_change(code)
            self.refresh_tooltip()
        return set_lang

    def _on_exit_clicked(self, icon: Any, item: Any) -> None:
        try:
            self.icon.stop()
        except Exception:
            pass
        try:
            self.on_exit()
        except Exception as e:
            print(f"Exit error: {e}")

    def run(self) -> None:
        self.icon = pystray.Icon(
            config.APP_NAME,
            self.create_icon_image(self._color_for(self._state)),
            title=self.tooltip(),
            menu=self._setup_menu(),
        )
        self.icon.run()

    # ── Compatibility ─────────────────────────────────────────────────────
    def show_status(self, text: str, color: Optional[str] = None) -> None:
        """Kept for compatibility; the floating status lives in src/overlay.py now."""

    def hide_status(self) -> None:
        """Kept for compatibility; see src/overlay.py."""

    def set_icon_state(self, recording: bool = False) -> None:
        if recording:
            if self._state not in ("listening", "locked"):
                self.set_status("listening")
        elif self._state in ("listening", "locked"):
            self.set_status("processing")
        else:
            self.set_status(self._state)

    def update_language_state(self, lang_code: str) -> None:
        with self._lock:
            for label, code in config.SUPPORTED_LANGUAGES.items():
                if code == lang_code:
                    self.current_lang_label = label
                    if self.icon:
                        try:
                            self.icon.menu = self._setup_menu()
                        except Exception:
                            pass
                    break
        self.refresh_tooltip()
