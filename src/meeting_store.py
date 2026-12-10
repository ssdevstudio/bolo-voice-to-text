"""Read/search recorded meetings. Standard library only, so the small
``bolo-cli`` (and its MCP server) can use it without Whisper or audio libs.

Layout: ``<user data>/meetings/<id>/meeting.json`` (+ you.wav, them.wav,
transcript.md). ``meeting.json``::

    {"id": "...", "started": "YYYY-MM-DD HH:MM:SS", "duration": 123.4,
     "status": "recording|transcribing|done|failed",
     "segments": [{"speaker": "You"|"Them", "start": 1.2, "end": 3.4, "text": "..."}],
     "notes": {"title": "...", "summary": "...", "chapters": [{"start": 0, "title": "..."}]}}
"""
from __future__ import annotations

import json
import math
import os
import re
from collections import Counter
from typing import Any

from . import config


def meetings_dir() -> str:
    d = os.path.join(config._get_user_data_dir(), "meetings")
    os.makedirs(d, exist_ok=True)
    return d


def meeting_path(mid: str) -> str:
    if not re.fullmatch(r"[0-9A-Za-z_-]+", mid or ""):
        raise ValueError(f"bad meeting id {mid!r}")
    return os.path.join(meetings_dir(), mid)


def load(mid: str) -> dict[str, Any] | None:
    try:
        with open(os.path.join(meeting_path(mid), "meeting.json"), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def save(meeting: dict[str, Any]) -> None:
    d = meeting_path(meeting["id"])
    os.makedirs(d, exist_ok=True)
    config.atomic_json_write(os.path.join(d, "meeting.json"), meeting)
    try:
        with open(os.path.join(d, "transcript.md"), "w", encoding="utf-8") as f:
            f.write(to_markdown(meeting))
    except OSError:
        pass


def list_meetings() -> list[dict[str, Any]]:
    out = []
    try:
        names = os.listdir(meetings_dir())
    except OSError:
        return out
    for n in names:
        m = load(n) if re.fullmatch(r"[0-9A-Za-z_-]+", n) else None
        if m:
            out.append(m)
    out.sort(key=lambda m: m.get("started", ""), reverse=True)
    return out


def title_of(m: dict[str, Any]) -> str:
    return (m.get("notes") or {}).get("title") or f"Meeting {m.get('started', m.get('id', ''))}"


def summary_row(m: dict[str, Any]) -> dict[str, Any]:
    return {"meeting_id": m.get("id"), "title": title_of(m), "started": m.get("started"),
            "duration_seconds": m.get("duration"), "status": m.get("status"),
            "has_notes": bool((m.get("notes") or {}).get("summary"))}


def _ts(sec: float) -> str:
    sec = int(sec or 0)
    return f"{sec // 3600:02d}:{sec % 3600 // 60:02d}:{sec % 60:02d}" if sec >= 3600 else f"{sec // 60:02d}:{sec % 60:02d}"


def turns(m: dict[str, Any], start: float | None = None, end: float | None = None,
          speaker: str | None = None) -> list[dict[str, Any]]:
    """Consecutive segments of one speaker merged into turns."""
    out: list[dict[str, Any]] = []
    for s in m.get("segments", []):
        if start is not None and s.get("end", 0) < start:
            continue
        if end is not None and s.get("start", 0) > end:
            continue
        if speaker and s.get("speaker", "").lower() != speaker.lower():
            continue
        if out and out[-1]["speaker"] == s.get("speaker"):
            out[-1]["text"] += " " + s.get("text", "")
            out[-1]["end"] = s.get("end", out[-1]["end"])
        else:
            out.append({"speaker": s.get("speaker", "?"), "start": s.get("start", 0),
                        "end": s.get("end", 0), "text": s.get("text", "")})
    return out


def transcript_text(m: dict[str, Any], **kw: Any) -> str:
    return "\n".join(f"[{_ts(t['start'])}] {t['speaker']}: {t['text']}" for t in turns(m, **kw))


def to_markdown(m: dict[str, Any]) -> str:
    notes = m.get("notes") or {}
    lines = [f"# {title_of(m)}", "", f"- Started: {m.get('started', '')}",
             f"- Duration: {_ts(m.get('duration', 0))}", ""]
    if notes.get("summary"):
        lines += ["## Summary", "", notes["summary"], ""]
    if notes.get("chapters"):
        lines += ["## Chapters", ""] + [f"- {_ts(c.get('start', 0))} {c.get('title', '')}" for c in notes["chapters"]] + [""]
    lines += ["## Transcript", ""]
    lines += [f"**{t['speaker']}** [{_ts(t['start'])}]: {t['text']}  " for t in turns(m)]
    return "\n".join(lines) + "\n"


# ── Search: stemmed, typo-tolerant BM25 over transcripts + notes ──────────
_WORD = re.compile(r"[\w']+", re.UNICODE)


def _stem(w: str) -> str:
    w = w.lower().strip("'")
    for suf in ("ingly", "edly", "ments", "ment", "ing", "ed", "es", "s", "ly"):
        if len(w) > len(suf) + 2 and w.endswith(suf):
            return w[: -len(suf)]
    return w


def _tokens(text: str) -> list[str]:
    return [_stem(w) for w in _WORD.findall(text or "")]


def _close(a: str, b: str) -> bool:
    """Same, prefix (≥ 4 chars) or one edit apart (≥ 5 chars) — cheap fuzzy match."""
    if a == b or (len(a) >= 4 and b.startswith(a)):
        return True
    if min(len(a), len(b)) < 5 or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def search(query: str, limit: int = 10) -> list[dict[str, Any]]:
    q = _tokens(query)
    if not q:
        return []
    docs = []  # (meeting, turn-or-None, tokens)
    for m in list_meetings():
        notes = m.get("notes") or {}
        docs.append((m, None, _tokens(" ".join([notes.get("title", ""), notes.get("summary", "")]))))
        for t in turns(m):
            docs.append((m, t, _tokens(t["text"])))
    if not docs:
        return []
    n = len(docs)
    avg = sum(len(d[2]) for d in docs) / n or 1.0
    vocab_df: Counter[str] = Counter()
    for d in docs:
        vocab_df.update(set(d[2]))
    results = []
    for m, t, toks in docs:
        tf = Counter(toks)
        score = 0.0
        for term in q:
            matches = [w for w in tf if _close(term, w)]
            for w in matches:
                df = vocab_df[w]
                idf = math.log(1 + (n - df + 0.5) / (df + 0.5))
                f = tf[w] * (1.0 if w == term else 0.6)
                score += idf * f * 2.2 / (f + 1.2 * (0.25 + 0.75 * len(toks) / avg))
        if score > 0:
            results.append({"meeting_id": m["id"], "title": title_of(m), "score": round(score, 3),
                            "speaker": t["speaker"] if t else "notes",
                            "start": t["start"] if t else None,
                            "snippet": (t["text"] if t else (m.get("notes") or {}).get("summary", ""))[:300]})
    results.sort(key=lambda r: -r["score"])
    return results[:limit]
