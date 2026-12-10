import threading
from typing import Any, Callable, Optional

import pystray
from PIL import Image, ImageDraw

from . import config


class TrayIcon:
    def __init__(self, on_exit: Callable[..., None], on_lang_change: Callable[..., None]) -> None:
        self.on_exit = on_exit
        self.on_lang_change = on_lang_change
        self.on_show_gui = None
        self.on_reconnect = None
        self.on_meeting = None          # start/stop meeting recording
        self.meeting_active = lambda: False
        self.current_lang_label = "English (India)"
        for label, code in config.SUPPORTED_LANGUAGES.items():
            if code == config.DEFAULT_LANGUAGE:
                self.current_lang_label = label
                break
        self.icon = None
        self._status_visible = False
        self._status_window = None
        self._tk_root = None
        self._lock = threading.Lock()
        self.smoothed_vol = 0.0
        self.time_step = 0.0
        self.volume_provider = None
        self._tk_thread = None
        self._update_scheduled = False

    def create_icon_image(self, color: str) -> Any:
        image = Image.new('RGBA', (64, 64), color=(0, 0, 0, 0))
        dc = ImageDraw.Draw(image)
        dc.rectangle((27, 8, 37, 56), fill=color)
        dc.rectangle((14, 20, 24, 44), fill=color)
        dc.rectangle((40, 20, 50, 44), fill=color)
        dc.rectangle((1, 28, 11, 36), fill=color)
        dc.rectangle((53, 28, 63, 36), fill=color)
        return image

    def _setup_menu(self) -> Any:
        lang_menu = []
        for label, code in config.SUPPORTED_LANGUAGES.items():
            lang_menu.append(pystray.MenuItem(
                label,
                self._make_lang_setter(label, code),
                checked=lambda item, it=label: self.current_lang_label == it
            ))

        return pystray.Menu(
            pystray.MenuItem("Dashboard", self._on_dashboard_clicked, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Language", pystray.Menu(*lang_menu)),
            pystray.MenuItem(
                lambda item: "Stop Meeting Recording" if self.meeting_active() else "Record Meeting",
                self._on_meeting_clicked),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Reconnect Mic", self._on_reconnect_clicked),
            pystray.MenuItem("Exit", self._on_exit_clicked)
        )

    def _on_dashboard_clicked(self, icon: Any, item: Any) -> None:
        if self.on_show_gui:
            self.on_show_gui()

    def _on_reconnect_clicked(self, icon: Any, item: Any) -> None:
        if self.on_reconnect:
            success = self.on_reconnect()
            if success:
                print("[Tray] Mic reconnected successfully")
            else:
                print("[Tray] Mic reconnection failed")

    def _on_meeting_clicked(self, icon: Any, item: Any) -> None:
        if self.on_meeting:
            threading.Thread(target=self.on_meeting, daemon=True).start()

    def _make_lang_setter(self, label: str, code: str) -> Callable[[Any, Any], None]:
        def set_lang(icon: Any, item: Any) -> None:
            self.current_lang_label = label
            self.on_lang_change(code)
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
            self.create_icon_image(config.ACCENT_COLOR),
            menu=self._setup_menu()
        )
        self.icon.run()

    def show_status(self, text: str, color: Optional[str] = None) -> None:
        """Kept for compatibility; the floating status lives in src/overlay.py now."""

    def hide_status(self) -> None:
        """Kept for compatibility; see src/overlay.py."""

    def set_icon_state(self, recording: bool = False) -> None:
        color = config.RECORDING_COLOR if recording else config.ACCENT_COLOR
        if self.icon:
            self.icon.icon = self.create_icon_image(color)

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
