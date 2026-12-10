"""Once-a-day check for a newer Bolo release on GitHub (Hex keeps itself
current through a signed feed; Bolo just tells you and links the download).
Sends one anonymous GET to api.github.com — no dictation data."""
from __future__ import annotations

import json
import os
import re
import time
import urllib.request

from . import config

RELEASES_API = "https://api.github.com/repos/ssdevstudio/bolo-voice-to-text/releases/latest"
RELEASES_PAGE = "https://github.com/ssdevstudio/bolo-voice-to-text/releases/latest"
_STATE = "update_check.json"


def _ver(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def is_newer(remote: str, local: str = config.VERSION) -> bool:
    return _ver(remote) > _ver(local)


def check(force: bool = False, timeout: float = 5.0, raise_errors: bool = False) -> tuple[str, str] | None:
    """(version, url) when a newer release exists; None otherwise/offline."""
    state_path = os.path.join(config._get_user_data_dir(), _STATE)
    state = config.atomic_json_read(state_path, default={}) or {}
    if not force and time.time() - float(state.get("checked", 0)) < 86400:
        latest = state.get("latest", "")
        return (latest, state.get("url", RELEASES_PAGE)) if latest and is_newer(latest) else None
    try:
        req = urllib.request.Request(RELEASES_API, headers={
            "Accept": "application/vnd.github+json", "User-Agent": f"Bolo/{config.VERSION}"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        latest = str(data.get("tag_name", "")).lstrip("vV")
        url = data.get("html_url") or RELEASES_PAGE
    except Exception as e:
        print(f"[Update] check failed: {e}")
        if raise_errors:
            raise
        return None
    config.atomic_json_write(state_path, {"checked": time.time(), "latest": latest, "url": url})
    return (latest, url) if latest and is_newer(latest) else None
