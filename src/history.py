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
        hist = config.atomic_json_read(path, default=[])
        if not isinstance(hist, list):
            hist = []
        hist.append(entry)
        if len(hist) > config.MAX_HISTORY:
            hist = hist[-config.MAX_HISTORY:]
        config.atomic_json_write(path, hist)


def load() -> list[dict[str, Any]]:
    h = config.atomic_json_read(config._get_history_path(), default=[])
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
        hist = config.atomic_json_read(path, default=[])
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
            config.atomic_json_write(path, kept)
        return len(hist) - len(kept)
