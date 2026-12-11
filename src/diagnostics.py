"""Copy diagnostics: a short, privacy-safe report for bug reports.

It holds versions, hardware, the speech/AI setup, settings and recent
warnings/errors from the log. It never holds what you dictated: no history,
no meeting text, no vocabulary or replacements (only how many there are),
and log lines that carry transcripts are left out. Your Windows user name
is replaced with ``<user>``.
"""
from __future__ import annotations

import os
import platform
import re
import subprocess
import sys
from typing import Any

from . import config

# Log lines that can contain dictated text, meeting titles or rewrites.
_PRIVATE_LINE = re.compile(
    r"Transcription:|Transliterated:|Hinglish \(|Whisper Hinglish|Whisper Result:|Raw Google result:|"
    r"\[Meeting\] Notes:|preview|Learn|Corrections?:|\[Undo\]", re.IGNORECASE)
# Log lines worth sending: problems and the setup facts that explain them.
_USEFUL_LINE = re.compile(
    r"error|warn|fail|traceback|exception|refus|timed? ?out|unavailable|not found|"
    r"starting\.\.\.|Listening on:|Mic switched|model .* loaded|Loading .*model|Speech model back|"
    r"freed GPU|\[Hardware\]|\[AI-Server\]|\[AI\] Skipped|Stream (initialized|recovered)", re.IGNORECASE)
# Settings that are never copied.
_SECRET_KEY = re.compile(r"token|secret|password|api_?key", re.IGNORECASE)
MAX_LOG_LINES = 60


def _redact(text: str) -> str:
    home = os.path.expanduser("~")
    user = os.environ.get("USERNAME") or os.path.basename(home)
    for v in {home, home.replace("\\", "/")}:
        if v:
            text = text.replace(v, "<home>")
    if user and len(user) > 2:
        text = re.sub(re.escape(user), "<user>", text, flags=re.IGNORECASE)
    short = re.sub(r"[^A-Z0-9]", "", user.upper())[:6]
    if len(short) > 2:                                  # 8.3 names: C:\Users\JOHNDO~1
        text = re.sub(re.escape(short) + r"~\d", "<user>", text, flags=re.IGNORECASE)
    return text


def _gpu() -> str:
    try:
        r = subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version,memory.total,memory.used",
                            "--format=csv,noheader"], capture_output=True, text=True, timeout=4,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip().splitlines()[0]
    except Exception:
        pass
    return "no NVIDIA GPU found"


def _count(fn: Any) -> str:
    try:
        return str(len(fn()))
    except Exception as e:
        return f"? ({type(e).__name__})"


def recent_log_lines(limit: int = MAX_LOG_LINES) -> list[str]:
    path = os.path.join(config._get_user_data_dir(), "logs", "Bolo.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()[-4000:]
    except OSError:
        return []
    starts = [i for i, ln in enumerate(lines) if "Bolo starting..." in ln]
    if len(starts) >= 2:
        lines = lines[starts[-2]:]                     # this session and the one before
    keep = [ln.rstrip() for ln in lines
            if _USEFUL_LINE.search(ln) and not _PRIVATE_LINE.search(ln)]
    return [_redact(ln)[:300] for ln in keep[-limit:]]


def collect(app: Any = None) -> str:
    from . import hinglish_models, history, meeting_store, text_output
    eng = getattr(app, "audio_engine", None) if app is not None else None
    lines = [
        "Bolo diagnostics",
        f"Version: {config.VERSION} ({'installed/portable build' if getattr(sys, 'frozen', False) else 'source'})",
        f"Windows: {platform.platform()} · Python {platform.python_version()}",
        f"GPU: {_gpu()}",
    ]
    if eng is not None:
        lines.append(f"Speech device: {getattr(eng, '_device', '?')} / {getattr(eng, '_compute_type', '?')}"
                     f" · Hinglish model in use: {getattr(eng, '_hinglish_key', '') or 'not loaded'}"
                     f" · last engine: {getattr(eng, 'last_engine', '') or '-'}")
    try:
        have = [k for k in hinglish_models.MODELS if hinglish_models.is_downloaded(k)]
        lines.append(f"Hinglish models downloaded: {', '.join(have) or 'none'}")
    except Exception:
        pass
    try:
        from . import mic_info
        dev = mic_info.capture_device(config.INPUT_DEVICE or "")
        lines.append(f"Mic: {getattr(eng, 'current_mic', '') or dev.get('name', '?')} "
                     f"[bus {dev.get('bus', '?')}, {dev.get('rate', '?')} Hz"
                     f"{', call quality' if mic_info.call_quality(dev) else ''}]")
        lv = getattr(eng, "last_input_level", {}) or {}
        if lv.get("speech_db") is not None:
            lines.append(f"Last recording level: {lv['speech_db']:.0f} dB")
    except Exception:
        pass
    try:
        from .ai_server import SERVER
        lines.append(f"AI: {'on' if config.AI_ENABLED else 'off'} · model {config.AI_MODEL or '-'} · "
                     f"server {SERVER.describe()}")
    except Exception:
        pass
    lines.append(f"Counts: history {_count(history.load)}, meetings {_count(meeting_store.list_meetings)}, "
                 f"vocabulary {_count(text_output.load_vocabulary)}, "
                 f"replacements {_count(text_output.load_replacements)}")
    lines += ["", "Settings:"]
    for key in sorted(config._DEFAULTS):
        if _SECRET_KEY.search(key) or key == "WINDOW_GEOMETRY":
            continue
        val = getattr(config, key, None)
        mark = "" if val == config._DEFAULTS[key] else "   (changed)"
        lines.append(f"  {key} = {val!r}{mark}")
    log = recent_log_lines()
    lines += ["", f"Recent log (warnings, errors, setup; {len(log)} lines):"] + [f"  {ln}" for ln in log]
    lines += ["", "No dictation text, history, meeting content, vocabulary or replacements are included."]
    return _redact("\n".join(lines))
