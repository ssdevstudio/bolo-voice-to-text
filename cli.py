"""bolo-cli — command line for Bolo (Hex's ``hex`` CLI, Windows edition).

  bolo-cli status
  bolo-cli dictation start|stop|toggle|cancel
  bolo-cli paste-last
  bolo-cli transcribe FILE [--language hi-IN]   (WAV/MP3/M4A/MP4/OGG/WebM/FLAC…)
  bolo-cli history [WORDS…] [--limit 20]
  bolo-cli meetings list | show ID | search WORDS… | start | stop
  bolo-cli meetings export ID [FILE] [--format md|txt|srt|json]
  bolo-cli mcp                                  (MCP server over stdio)

Commands that need Bolo talk to the running app through its local API and
start it (minimised) if it isn't running. ``mcp`` and ``meetings list/show/
search`` read the local files directly and work without the app.

Standard library only — this builds into a small console exe.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from typing import Any

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src import config, meeting_store  # noqa: E402


class AppNotRunningError(Exception):
    pass


def _api() -> tuple[int, str]:
    data = config.atomic_json_read(os.path.join(config._get_user_data_dir(), "api.json"), default={}) or {}
    if not data.get("token"):
        raise AppNotRunningError("Bolo has not created its API token yet")
    return int(data.get("port", config.API_PORT)), data["token"]


def call(method: str, path: str, body: Any = None, raw: bytes | None = None,
         timeout: float = 600) -> Any:
    port, token = _api()
    headers = {"Authorization": f"Bearer {token}"}
    data = None
    if raw is not None:
        data, headers["Content-Type"] = raw, "application/octet-stream"
    elif body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode()).get("error", e.reason)
        except Exception:
            msg = e.reason
        raise SystemExit(f"bolo: {msg}") from None
    except (urllib.error.URLError, ConnectionError) as e:
        raise AppNotRunningError(str(e)) from None


def _launch_app() -> None:
    here = os.path.dirname(os.path.abspath(sys.executable if getattr(sys, "frozen", False) else __file__))
    exe = os.path.join(here, "Bolo.exe")
    if getattr(sys, "frozen", False) and os.path.exists(exe):
        cmd = [exe, "--minimized"]
    else:
        cmd = [sys.executable, os.path.join(here, "main.py"), "--minimized"]
    print("bolo: starting Bolo…", file=sys.stderr)
    subprocess.Popen(cmd, creationflags=getattr(subprocess, "DETACHED_PROCESS", 0) |
                     getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0), close_fds=True)


def app_call(method: str, path: str, **kw: Any) -> Any:
    try:
        return call(method, path, **kw)
    except AppNotRunningError:
        _launch_app()
    deadline = time.time() + 90
    while time.time() < deadline:
        time.sleep(1.5)
        try:
            return call(method, path, **kw)
        except AppNotRunningError:
            continue
    raise SystemExit("bolo: Bolo didn't start (is the local API enabled in Settings?)")


def _out(obj: Any, as_json: bool) -> None:
    if as_json or not isinstance(obj, str):
        print(json.dumps(obj, ensure_ascii=False, indent=2))
    else:
        print(obj)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(prog="bolo-cli", description="Control Bolo and read its local data.")
    ap.add_argument("--json", action="store_true", help="print raw JSON")
    ap.add_argument("--version", action="version", version=f"bolo-cli {config.VERSION}")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    d = sub.add_parser("dictation")
    d.add_argument("action", choices=["start", "stop", "toggle", "cancel"])
    sub.add_parser("paste-last")
    t = sub.add_parser("transcribe")
    t.add_argument("file")
    t.add_argument("--language", "-l", default=None, help="e.g. en-IN, hi-IN, xx-HI (Hinglish)")
    h = sub.add_parser("history")
    h.add_argument("words", nargs="*")
    h.add_argument("--limit", type=int, default=20)
    m = sub.add_parser("meetings")
    m.add_argument("action", choices=["list", "show", "search", "export", "start", "stop"])
    m.add_argument("rest", nargs="*")
    m.add_argument("--format", "-f", choices=list(meeting_store.EXPORT_FORMATS), default=None,
                   help="export format (default: from FILE's extension, else md)")
    sub.add_parser("mcp")
    a = ap.parse_args(argv)

    if a.cmd == "mcp":
        from src.mcp_server import serve
        serve()
        return 0
    if a.cmd == "status":
        _out(app_call("GET", "/v1/status"), True)
    elif a.cmd == "dictation":
        _out(app_call("POST", f"/v1/dictation/{a.action}"), a.json)
    elif a.cmd == "paste-last":
        _out(app_call("POST", "/v1/paste-last"), a.json)
    elif a.cmd == "transcribe":
        path = os.path.abspath(a.file)
        if not os.path.isfile(path):
            raise SystemExit(f"bolo: no such file: {a.file}")
        res = app_call("POST", "/v1/transcribe", body={"path": path, "language": a.language})
        _out(res if a.json else res.get("text", ""), a.json)
    elif a.cmd == "history":
        from src import history
        items = list(reversed(history.search(" ".join(a.words))))[: a.limit]
        if a.json:
            _out(items, True)
            return 0
        for e in items:
            print(f"{e.get('time', '')}  [{e.get('app', '') or '-'}]  {e.get('text', '')}")
    elif a.cmd == "meetings":
        if a.action == "list":
            rows = [meeting_store.summary_row(x) for x in meeting_store.list_meetings()]
            if a.json:
                _out(rows, True)
            if not rows and not a.json:
                print("No meetings yet. Record one in Bolo → Meetings, or: bolo-cli meetings start")
            for r in rows:
                print(f"{r['meeting_id']}  {r['status']:<12} {int(r['duration_seconds'] or 0):>5}s  {r['title']}")
        elif a.action == "show":
            if not a.rest:
                raise SystemExit("bolo: meetings show ID")
            mt = meeting_store.load(a.rest[0])
            if not mt:
                raise SystemExit(f"bolo: no meeting {a.rest[0]}")
            _out(mt if a.json else meeting_store.to_markdown(mt), a.json)
        elif a.action == "export":
            if not a.rest:
                raise SystemExit("bolo: meetings export ID [FILE] [--format md|txt|srt|json]")
            mt = meeting_store.load(a.rest[0])
            if not mt:
                raise SystemExit(f"bolo: no meeting {a.rest[0]}")
            if len(a.rest) < 2:                      # no file: print to stdout
                sys.stdout.write(meeting_store.export_text(mt, a.format or "md"))
            else:
                path = meeting_store.export(a.rest[0], os.path.abspath(a.rest[1]), a.format)
                print(f"Saved {path}")
        elif a.action == "search":
            for r in meeting_store.search(" ".join(a.rest)):
                print(f"{r['meeting_id']}  {r['speaker']:<5} {r['score']:>6}  {r['snippet'][:120]}")
        else:
            _out(app_call("POST", f"/v1/meetings/{a.action}"), a.json)
    return 0


if __name__ == "__main__":
    sys.exit(main())
