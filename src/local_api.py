"""Authenticated local API (Hex idea) — lets your own tools and ``bolo-cli``
use the running Bolo: transcribe files with the same model, control
dictation, read history and meetings.

* Listens on ``127.0.0.1:<API_PORT>`` only (never the network).
* Every request needs ``Authorization: Bearer <token>``. The token is created
  on first run in ``<user data>/api.json`` (readable only by your account's
  profile folder) together with the port.

Endpoints (JSON in/out):
  GET  /v1/status
  POST /v1/dictation/start | stop | toggle | cancel
  POST /v1/paste-last
  POST /v1/transcribe        {"path": "C:/x.m4a", "language": "en-IN"}  or raw audio bytes
  GET  /v1/history?q=word&limit=20
  GET  /v1/meetings          GET /v1/meetings/<id>    GET /v1/meetings/search?q=...
  POST /v1/meetings/start | stop
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import tempfile
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from . import config

API_FILE = "api.json"


def api_file() -> str:
    return os.path.join(config._get_user_data_dir(), API_FILE)


def load_or_create_token(port: int) -> str:
    data = config.atomic_json_read(api_file(), default={}) or {}
    token = data.get("token") if isinstance(data, dict) else None
    if not isinstance(token, str) or len(token) < 32:
        token = secrets.token_urlsafe(32)
    config.atomic_json_write(api_file(), {"port": port, "token": token})
    return token


class _Handler(BaseHTTPRequestHandler):
    server_version = "BoloAPI/1"
    app: Any = None
    token: str = ""

    def log_message(self, fmt: str, *args: Any) -> None:  # keep logs quiet
        pass

    def _send(self, code: int, body: Any) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _authorized(self) -> bool:
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost", "[::1]"):
            return False  # blocks DNS-rebinding from web pages
        got = (self.headers.get("Authorization") or "").removeprefix("Bearer ").strip()
        return hmac.compare_digest(got, self.token)

    def _body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > 500 * 1024 * 1024:
            raise ValueError("body too large")
        return self.rfile.read(n) if n else b""

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        if not self._authorized():
            self._send(401, {"error": "unauthorized"})
            return
        url = urllib.parse.urlparse(self.path)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(url.query).items()}
        parts = [p for p in url.path.split("/") if p]
        try:
            if parts[:1] != ["v1"]:
                raise KeyError
            code, body = self._route(method, parts[1:], q)
        except KeyError:
            code, body = 404, {"error": "not found"}
        except Exception as e:
            code, body = 500, {"error": str(e)}
        self._send(code, body)

    def _route(self, method: str, p: list[str], q: dict[str, str]) -> tuple[int, Any]:
        app = self.app
        from . import history, meeting_store
        if method == "GET" and p == ["status"]:
            return 200, app.api_status()
        if method == "POST" and len(p) == 2 and p[0] == "dictation":
            return 200, app.api_dictation(p[1])
        if method == "POST" and p == ["paste-last"]:
            threading.Thread(target=app.paste_last, daemon=True).start()
            return 200, {"ok": True}
        if method == "POST" and p == ["transcribe"]:
            ctype = self.headers.get("Content-Type", "")
            body = self._body()
            if "json" in ctype:
                req = json.loads(body or b"{}")
                path, lang = req.get("path"), req.get("language")
                if not path or not os.path.isfile(path):
                    return 400, {"error": "path not found"}
                return 200, app.api_transcribe(path, lang)
            suffix = "." + (q.get("ext") or "wav").strip(".")[:5]
            fd, tmp = tempfile.mkstemp(suffix=suffix)
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(body)
                return 200, app.api_transcribe(tmp, q.get("language"))
            finally:
                try:
                    os.remove(tmp)
                except OSError:
                    pass
        if method == "GET" and p == ["history"]:
            items = history.search(q.get("q", ""))
            return 200, list(reversed(items))[: int(q.get("limit", 50))]
        if p[:1] == ["meetings"]:
            if method == "GET" and len(p) == 1:
                return 200, [meeting_store.summary_row(m) for m in meeting_store.list_meetings()]
            if method == "GET" and p[1:] == ["search"]:
                return 200, meeting_store.search(q.get("q", ""), int(q.get("limit", 10)))
            if method == "POST" and p[1:] in (["start"], ["stop"]):
                return 200, app.api_meeting(p[1])
            if method == "GET" and len(p) == 2:
                m = meeting_store.load(p[1])
                return (200, m) if m else (404, {"error": "no such meeting"})
        raise KeyError


class LocalAPI:
    def __init__(self, app: Any, port: int) -> None:
        self.port = port
        self.token = load_or_create_token(port)
        handler = type("BoundHandler", (_Handler,), {"app": app, "token": self.token})
        self.httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()
        print(f"[API] Listening on http://127.0.0.1:{self.port}")

    def stop(self) -> None:
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
