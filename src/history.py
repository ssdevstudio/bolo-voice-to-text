"""Dictation history (Hex-style): what was pasted, the raw transcript, the app,
model and output mode — searchable, kept for HISTORY_RETENTION_DAYS."""
from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

from . import config


def add_entry(final: str, raw: str, lang: str, app: str = "", engine: str = "",
              mode: str = "", steps: list[str] | None = None, seconds: float = 0.0) -> None:
    entry: dict[str, Any] = {
        "time": time.strftime("%Y-%m-%d %H:%M:%S"),
        "text": final,
        "lang": lang,
    }
    if raw and raw != final:
        entry["raw"] = raw
    if app:
        entry["app"] = app
    if engine:
        entry["engine"] = engine
    if mode:
        entry["mode"] = mode
    if steps:
        entry["steps"] = steps
    if seconds:
        entry["seconds"] = round(seconds, 1)
    path = config._get_history_path()
    with config._lock_for(path):
        hist = config.secure_json_read(path, default=[])
        if not isinstance(hist, list):
            hist = []
        hist.append(entry)
        if len(hist) > config.MAX_HISTORY:
            hist = hist[-config.MAX_HISTORY:]
        config.secure_json_write(path, hist)
    if app != "annotate":
        _bump_stats(final, seconds)


# ── Lifetime stats (kept even after history entries are purged) ───────────
TYPING_WPM = 40  # average typing speed used for "time saved"


def _stats_path() -> str:
    import os
    return os.path.join(config._get_user_data_dir(), "stats.json")


def _seed() -> dict[str, Any]:
    """First run of the stats feature: start from whatever history is still on disk."""
    st: dict[str, Any] = {"words": 0, "dictations": 0, "seconds": 0.0, "days": {}}
    for e in load():
        if e.get("app") == "annotate":
            continue
        n = len(str(e.get("text", "")).split())
        st["words"] += n
        st["dictations"] += 1
        st["seconds"] += float(e.get("seconds", 0.0) or 0.0)
        day = str(e.get("time", ""))[:10]
        if day:
            st["days"][day] = st["days"].get(day, 0) + n
    return st


def _bump_stats(text: str, seconds: float) -> None:
    import os
    words = len(text.split())
    if not words:
        return
    path = _stats_path()
    with config._lock_for(path):
        if not os.path.exists(path):
            st = _seed()   # history already holds this entry
            config.atomic_json_write(path, st)
            return
        st = config.atomic_json_read(path, default={})
        if not isinstance(st, dict):
            st = {}
        st["words"] = int(st.get("words", 0)) + words
        st["dictations"] = int(st.get("dictations", 0)) + 1
        st["seconds"] = round(float(st.get("seconds", 0.0)) + float(seconds or 0.0), 1)
        days = st.get("days") if isinstance(st.get("days"), dict) else {}
        today = time.strftime("%Y-%m-%d")
        days[today] = int(days.get(today, 0)) + words
        st["days"] = dict(sorted(days.items())[-60:])  # keep two months for streaks
        config.atomic_json_write(path, st)


def stats() -> dict[str, Any]:
    """Words today / this week / all time, dictations, minutes saved, day streak."""
    import os
    st = config.atomic_json_read(_stats_path(), default={}) if os.path.exists(_stats_path()) else _seed()
    if not isinstance(st, dict):
        st = {}
    days = st.get("days") if isinstance(st.get("days"), dict) else {}
    today = datetime.now().date()
    week = sum(int(days.get((today - timedelta(days=i)).isoformat(), 0)) for i in range(7))
    streak = 0
    d = today if days.get(today.isoformat()) else today - timedelta(days=1)
    while days.get(d.isoformat()):
        streak += 1
        d -= timedelta(days=1)
    words = int(st.get("words", 0))
    spoken_min = float(st.get("seconds", 0.0)) / 60.0
    saved = max(0.0, words / TYPING_WPM - spoken_min)
    return {
        "today": int(days.get(today.isoformat(), 0)),
        "week": week,
        "words": words,
        "dictations": int(st.get("dictations", 0)),
        "minutes_saved": round(saved),
        "streak": streak,
    }


def update_text(when: str, old_text: str, new_text: str) -> bool:
    """Replace the text of one entry (matched by time + text) after the user fixed it."""
    path = config._get_history_path()
    with config._lock_for(path):
        hist = config.secure_json_read(path, default=[])
        if not isinstance(hist, list):
            return False
        for e in reversed(hist):
            if isinstance(e, dict) and e.get("time") == when and e.get("text") == old_text:
                e.setdefault("raw", old_text)
                e["text"] = new_text
                e["edited"] = True
                return config.secure_json_write(path, hist)
    return False


def remove_last(text: str) -> bool:
    """Drop the newest entry if it is ``text`` (the user said "scratch that")."""
    path = config._get_history_path()
    with config._lock_for(path):
        hist = config.secure_json_read(path, default=[])
        if isinstance(hist, list) and hist and isinstance(hist[-1], dict) and hist[-1].get("text") == text:
            hist.pop()
            return config.secure_json_write(path, hist)
    return False


def reencrypt() -> int:
    """Rewrite history (and meetings) in the current ENCRYPT_HISTORY format.
    Called at startup and when the setting changes; returns files rewritten."""
    n = 0
    path = config._get_history_path()
    import os
    if os.path.exists(path):
        with config._lock_for(path):
            raw = config.atomic_json_read(path, default=None)
            if raw is not None and config.is_encrypted(raw) != bool(config.ENCRYPT_HISTORY):
                data = config.secure_json_read(path, default=None)
                if data is not None and config.secure_json_write(path, data):
                    n += 1
    from . import meeting_store
    n += meeting_store.reencrypt_all()
    return n


def load() -> list[dict[str, Any]]:
    h = config.secure_json_read(config._get_history_path(), default=[])
    return [e for e in h if isinstance(e, dict)] if isinstance(h, list) else []


def search(query: str, items: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    items = load() if items is None else items
    words = query.lower().split()
    if not words:
        return items
    def hay(e: dict[str, Any]) -> str:
        return " ".join(str(e.get(k, "")) for k in ("text", "raw", "app", "mode")).lower()
    return [e for e in items if all(w in hay(e) for w in words)]


def last_text() -> str | None:
    h = load()
    return h[-1].get("text") if h else None


def purge(days: int) -> int:
    path = config._get_history_path()
    with config._lock_for(path):
        hist = config.secure_json_read(path, default=[])
        if not isinstance(hist, list) or not hist:
            return 0
        cutoff = datetime.now() - timedelta(days=days)
        kept = []
        for e in hist:
            try:
                if datetime.strptime(e.get("time", ""), "%Y-%m-%d %H:%M:%S") > cutoff:
                    kept.append(e)
            except (ValueError, AttributeError):
                kept.append(e)
        if len(kept) != len(hist):
            config.secure_json_write(path, kept)
        return len(hist) - len(kept)
