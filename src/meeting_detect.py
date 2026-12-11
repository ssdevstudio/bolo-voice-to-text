"""Notice when a call starts (Zoom, Teams, Meet, WhatsApp…) and offer to record it.

Windows keeps a per-app record of microphone use for its privacy indicator:
``HKCU\\...\\CapabilityAccessManager\\ConsentStore\\microphone`` has one key per
app (packaged apps by package family, desktop apps under ``NonPackaged`` by
exe path) with ``LastUsedTimeStart`` / ``LastUsedTimeStop``. A stop time of 0
means the app is using the mic right now. Reading it is cheap and needs no
permissions, so a small thread polls it every few seconds.

Only call apps from CALL_APPS count (Discord, games, OBS etc. are ignored so
gaming voice chat doesn't trigger it), plus anything you add. Bolo's own mic
use is never counted.
"""
from __future__ import annotations

import sys
import threading
import time
from collections.abc import Callable

from . import config

_BASE = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone"

# token found in the exe name / package family (lower case) → name shown to you
CALL_APPS: dict[str, str] = {
    "zoom": "Zoom",
    "ms-teams": "Microsoft Teams", "msteams": "Microsoft Teams", "teams": "Microsoft Teams",
    "webex": "Webex", "skype": "Skype", "slack": "Slack",
    "whatsapp": "WhatsApp", "telegram": "Telegram", "signal": "Signal",
    "chrome": "your browser (Meet / Teams web)", "msedge": "your browser (Meet / Teams web)",
    "firefox": "your browser (Meet / Teams web)", "brave": "your browser (Meet / Teams web)",
    "opera": "your browser (Meet / Teams web)", "vivaldi": "your browser (Meet / Teams web)",
}
# one key per app, so "Never for this app" covers all its variants
_KEY = {"ms-teams": "teams", "msteams": "teams", **{b: "browser" for b in
        ("chrome", "msedge", "firefox", "brave", "opera", "vivaldi")}}
_SELF = ("bolo.exe", "bolo-cli.exe", "python.exe", "pythonw.exe")
POLL_S = 3.0
CONFIRM_S = 6.0           # in use this long before we ask (skips a quick voice search)
END_GRACE_S = 12.0        # mic released this long = call over (survives a quick mute/rejoin)


def mic_users() -> list[str]:
    """Apps using the microphone right now: exe names (``zoom.exe``) and
    package families (``MSTeams_8wekyb3d8bbwe``)."""
    if sys.platform != "win32":
        return []
    import winreg
    users: list[str] = []

    def scan(path: str, nonpackaged: bool) -> None:
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with key:
            i = 0
            while True:
                try:
                    name = winreg.EnumKey(key, i)
                except OSError:
                    break
                i += 1
                if name == "NonPackaged" and not nonpackaged:
                    scan(path + "\\NonPackaged", True)
                    continue
                try:
                    with winreg.OpenKey(key, name) as sub:
                        start = winreg.QueryValueEx(sub, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(sub, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and not stop:
                    users.append(name.split("#")[-1] if nonpackaged else name)

    scan(_BASE, False)
    return users


def call_app(users: list[str], ignored: list[str] | None = None) -> tuple[str, str] | None:
    """(key, display name) of the first call app in ``users``, or None."""
    ignored = [i.lower() for i in (ignored or [])]
    for u in users:
        low = u.lower()
        if low.endswith(_SELF) or low in _SELF:
            continue
        for token, label in CALL_APPS.items():
            if token in low:
                key = _KEY.get(token, token)
                if key in ignored:
                    break
                return key, label
    return None


class MeetingDetector:
    """Polls mic use; calls ``on_start(key, name)`` once a call app has held the
    mic for CONFIRM_S, and ``on_end(key)`` once it let go for END_GRACE_S."""

    def __init__(self, on_start: Callable[[str, str], None], on_end: Callable[[str], None],
                 users: Callable[[], list[str]] = mic_users) -> None:
        self.on_start, self.on_end, self._users = on_start, on_end, users
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.active: str | None = None          # key of the call we told the app about
        self._seen_since: dict[str, float] = {}
        self._gone_since: float = 0.0

    def start(self) -> None:
        if self._thread is None and sys.platform == "win32":
            self._stop.clear()
            self._thread = threading.Thread(target=self._run, daemon=True, name="meeting-detect")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread = None

    def _run(self) -> None:
        while not self._stop.wait(POLL_S):
            if config.MEETING_DETECT == "off":
                self.active, self._seen_since = None, {}
                continue
            try:
                self.tick(time.time())
            except Exception as e:
                print(f"[MeetingDetect] {e}")

    def tick(self, now: float) -> None:
        hit = call_app(self._users(), config.MEETING_IGNORED_APPS)
        if self.active:
            if hit and hit[0] == self.active:
                self._gone_since = 0.0
            elif not self._gone_since:
                self._gone_since = now
            elif now - self._gone_since >= END_GRACE_S:
                key, self.active, self._gone_since = self.active, None, 0.0
                self._seen_since = {}
                print(f"[MeetingDetect] Call ended ({key})")
                self.on_end(key)
            return
        if not hit:
            self._seen_since = {}
            return
        key, name = hit
        first = self._seen_since.setdefault(key, now)
        if now - first >= CONFIRM_S:
            self.active, self._gone_since = key, 0.0
            print(f"[MeetingDetect] Call started in {name}")
            self.on_start(key, name)
