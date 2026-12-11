"""Start the local AI server only when Bolo needs it, and stop it when idle.

Users shouldn't have to keep Ollama or LM Studio running all day for the odd
AI rewrite. When a rewrite (or its warm-up at recording start) finds no server,
Bolo starts one in the background — ``ollama serve`` or ``lms server start`` —
with no window. After ``AI_IDLE_STOP_MIN`` minutes without a rewrite it stops
the server again, freeing the RAM / GPU memory.

Bolo only ever stops a server it started itself; one the user opened (the
Ollama tray app, the LM Studio window) is left alone. Ollama is bound to
127.0.0.1 so the server Bolo starts is never reachable from the network.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

from . import config

OLLAMA_URL = "http://127.0.0.1:11434"
LMSTUDIO_URL = "http://127.0.0.1:1234"

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0          # CREATE_NO_WINDOW
_NEW_GROUP = 0x00000200 if sys.platform == "win32" else 0          # CREATE_NEW_PROCESS_GROUP


def _first_existing(*paths: str | None) -> str | None:
    for p in paths:
        if p and os.path.isfile(p):
            return p
    return None


def ollama_exe() -> str | None:
    return _first_existing(
        shutil.which("ollama"),
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe"),
        os.path.expandvars(r"%ProgramFiles%\Ollama\ollama.exe"),
    )


def lms_exe() -> str | None:
    return _first_existing(
        shutil.which("lms"),
        os.path.expanduser(r"~\.lmstudio\bin\lms.exe"),
    )


def ollama_models_dir() -> str:
    """Where Ollama keeps models: the Ollama app's own setting wins over the
    OLLAMA_MODELS variable (that's what the app passes to its server), so the
    server Bolo starts sees the same models as the Ollama app."""
    try:
        import sqlite3
        db = os.path.expandvars(r"%LOCALAPPDATA%\Ollama\db.sqlite")
        if os.path.isfile(db):
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=1)
            try:
                row = con.execute("SELECT models FROM settings LIMIT 1").fetchone()
            finally:
                con.close()
            if row and row[0] and os.path.isdir(row[0]):
                return row[0]
    except Exception:
        pass
    return os.environ.get("OLLAMA_MODELS") or os.path.expanduser(r"~\.ollama\models")


def ollama_models_offline() -> list[str]:
    """Models Ollama has on disk, read from its manifests — no server needed.
    Cloud models (``*:cloud``) are left out."""
    lib = os.path.join(ollama_models_dir(), "manifests", "registry.ollama.ai", "library")
    out: list[str] = []
    try:
        for name in sorted(os.listdir(lib)):
            for tag in sorted(os.listdir(os.path.join(lib, name))):
                full = f"{name}:{tag}"
                if "cloud" not in tag.lower() and "embed" not in name.lower():
                    out.append(full)
    except OSError:
        pass
    return out


def _up(url: str, timeout: float = 1.0) -> bool:
    path = "/api/tags" if url.endswith(":11434") else "/v1/models"
    try:
        with urllib.request.urlopen(url + path, timeout=timeout):  # noqa: S310 (loopback only)
            return True
    except Exception:
        return False


def _kill_tree(pid: int) -> None:
    try:
        import psutil
        p = psutil.Process(pid)
        procs = p.children(recursive=True) + [p]
        for q in procs:
            try:
                q.terminate()
            except psutil.Error:
                pass
        _, alive = psutil.wait_procs(procs, timeout=3)
        for q in alive:
            try:
                q.kill()
            except psutil.Error:
                pass
    except Exception:
        pass


class ServerManager:
    """Thread-safe: one start at a time; later callers wait for it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.owned: str | None = None          # "ollama" | "lmstudio" when Bolo started it
        self._proc: subprocess.Popen | None = None
        self._lms_app_pids: list[int] = []
        self._lms_started_at = 0.0           # >0: LM Studio wasn't open before Bolo started it
        self.last_used = 0.0
        self.status = ""
        self.on_stopped = None                 # callback: cached endpoint is gone
        self._watcher: threading.Thread | None = None

    # ── which server ─────────────────────────────────────────────────────
    def backend(self) -> str | None:
        """The server to start: the one the configured endpoint/model belongs to,
        else Ollama (light, headless), else LM Studio."""
        url = (config.AI_ENDPOINT or "").strip()
        if url:
            import urllib.parse
            u = urllib.parse.urlparse(url)
            if (u.hostname or "").lower() not in ("127.0.0.1", "localhost", "::1"):
                return None                     # another machine: never start anything here
            if u.port == 11434:
                return "ollama" if ollama_exe() else None
            if u.port == 1234:
                return "lmstudio" if lms_exe() else None
            return None                         # some other local server: not ours to start
        model = config.AI_MODEL
        if ollama_exe() and (not model or model in ollama_models_offline()):
            if not model and not ollama_models_offline() and lms_exe():
                return "lmstudio"
            return "ollama"
        if lms_exe():
            return "lmstudio"
        return "ollama" if ollama_exe() else None

    def describe(self) -> str:
        """One line for Settings: what will happen when a rewrite is needed."""
        if self.owned:
            return (f"{self.label(self.owned)} is running (started by Bolo; it stops after "
                    f"{int(config.AI_IDLE_STOP_MIN)} idle minutes)")
        b = self.backend()
        if not b:
            return "No local AI found. Install Ollama (ollama.com) or LM Studio."
        if not config.AI_AUTO_START:
            return f"{self.label(b)} is installed — start it yourself (auto-start is off)"
        return f"{self.label(b)} is installed — Bolo starts it in the background when needed"

    @staticmethod
    def label(backend: str) -> str:
        return "Ollama" if backend == "ollama" else "LM Studio"

    # ── start ────────────────────────────────────────────────────────────
    def ensure(self, timeout: float = 25.0) -> bool:
        """Make sure a local server answers; start one if allowed. True if one is up."""
        if _up(OLLAMA_URL) or _up(LMSTUDIO_URL):
            return True
        if not config.AI_AUTO_START:
            return False
        with self._lock:
            if _up(OLLAMA_URL) or _up(LMSTUDIO_URL):        # another thread won the race
                return True
            b = self.backend()
            if not b:
                self.status = "No local AI found. Install Ollama (ollama.com) or LM Studio."
                return False
            t0 = time.time()
            ok = self._start_ollama(timeout) if b == "ollama" else self._start_lmstudio(timeout)
            if ok:
                self.owned = b
                self.touch()
                self._start_watcher()
                self.status = f"Started {self.label(b)} in {time.time() - t0:.1f}s"
            print(f"[AI-Server] {self.status}")
            return ok

    def _start_ollama(self, timeout: float) -> bool:
        exe = ollama_exe()
        env = dict(os.environ, OLLAMA_HOST="127.0.0.1:11434", OLLAMA_MODELS=ollama_models_dir())
        log_dir = os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"), "Bolo", "logs")
        os.makedirs(log_dir, exist_ok=True)
        log = open(os.path.join(log_dir, "ai-server.log"), "w", encoding="utf-8", errors="replace")
        try:
            self._proc = subprocess.Popen([exe, "serve"], env=env, stdin=subprocess.DEVNULL,
                                          stdout=log, stderr=subprocess.STDOUT,
                                          creationflags=_NO_WINDOW | _NEW_GROUP)
        except OSError as e:
            self.status = f"Couldn't start Ollama: {e}"
            return False
        finally:
            log.close()
        self._write_pid(self._proc.pid)
        deadline = time.time() + timeout
        while time.time() < deadline:
            if _up(OLLAMA_URL, 0.5):
                return True
            if self._proc.poll() is not None:
                self.status = "Ollama exited right after starting (see logs\\ai-server.log)"
                return False
            time.sleep(0.25)
        self.status = "Ollama didn't answer in time"
        _kill_tree(self._proc.pid)
        return False

    def _lms(self, *args: str, timeout: float = 60) -> str:
        r = subprocess.run([lms_exe(), *args], capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", creationflags=_NO_WINDOW)
        return (r.stdout or "") + (r.stderr or "")

    def _start_lmstudio(self, timeout: float) -> bool:
        before = set(self._lmstudio_pids())
        started_at = time.time()
        try:
            self._lms("server", "start", timeout=max(timeout, 60))
        except (OSError, subprocess.SubprocessError) as e:
            self.status = f"Couldn't start LM Studio: {e}"
            return False
        # `lms` launches LM Studio headless if it wasn't open; remember those so we close only them.
        self._lms_started_at = 0.0 if before else started_at
        self._lms_app_pids = [p for p in self._lmstudio_pids() if p not in before] if not before else []
        if self._lms_app_pids:
            self._write_pid(self._lms_app_pids[0])
        # The server answers before it has indexed the models (embedding models come
        # first); wait until a chat model is listed.
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(LMSTUDIO_URL + "/v1/models", timeout=1) as r:  # noqa: S310
                    import json
                    ids = [m.get("id", "") for m in json.loads(r.read().decode("utf-8")).get("data", [])]
                    if any("embed" not in i.lower() for i in ids):
                        return True
            except Exception:
                pass
            time.sleep(0.5)
        self.status = "LM Studio's server didn't answer in time"
        return False

    @staticmethod
    def _lmstudio_pids(since: float = 0.0) -> list[int]:
        try:
            import psutil
            return [p.pid for p in psutil.process_iter(["name", "create_time"])
                    if (p.info["name"] or "") == "LM Studio.exe" and (p.info["create_time"] or 0) >= since]
        except Exception:
            return []

    # ── idle stop ────────────────────────────────────────────────────────
    def touch(self) -> None:
        self.last_used = time.time()

    def _start_watcher(self) -> None:
        if self._watcher and self._watcher.is_alive():
            return
        self._watcher = threading.Thread(target=self._watch, daemon=True, name="ai-server-idle")
        self._watcher.start()

    def _watch(self) -> None:
        while self.owned:
            time.sleep(15)
            idle = time.time() - self.last_used
            if self.owned and idle > float(config.AI_IDLE_STOP_MIN) * 60:
                print(f"[AI-Server] Idle {idle / 60:.0f} min — stopping {self.label(self.owned)}")
                self.stop()

    def stop(self) -> None:
        """Stop the server Bolo started (no-op for one the user started)."""
        with self._lock:
            owned, self.owned = self.owned, None
            if owned == "ollama" and self._proc:
                _kill_tree(self._proc.pid)
                self._proc = None
            elif owned == "lmstudio":
                try:
                    self._lms("server", "stop", timeout=20)
                except Exception:
                    pass
                if self._lms_started_at:                 # LM Studio that `lms` opened for us
                    for _ in range(2):                   # second sweep: helpers it respawns
                        for pid in self._lmstudio_pids(since=self._lms_started_at - 1):
                            _kill_tree(pid)
                        time.sleep(2)
                self._lms_app_pids, self._lms_started_at = [], 0.0
            if owned:
                self._clear_pid()
                self.status = f"Stopped {self.label(owned)} (idle)"
        if owned and self.on_stopped:
            try:
                self.on_stopped()
            except Exception:
                pass

    # ── leftovers from a crash ───────────────────────────────────────────
    @staticmethod
    def _pid_file() -> str:
        return os.path.join(config._get_user_data_dir(), ".ai-server.pid")

    def _write_pid(self, pid: int) -> None:
        try:
            with open(self._pid_file(), "w") as f:
                f.write(str(pid))
        except OSError:
            pass

    def _clear_pid(self) -> None:
        try:
            os.remove(self._pid_file())
        except OSError:
            pass

    def cleanup_orphan(self) -> None:
        """If Bolo was killed while a server it started was running, stop that server now."""
        try:
            with open(self._pid_file()) as f:
                pid = int(f.read().strip())
        except (OSError, ValueError):
            return
        try:
            import psutil
            name = psutil.Process(pid).name().lower()
            if "ollama" in name or name == "lm studio.exe":
                print(f"[AI-Server] Stopping leftover {name} (pid {pid}) from the last session")
                _kill_tree(pid)
        except Exception:
            pass
        self._clear_pid()


# Fits in a 6 GB GPU next to the Hinglish speech model and keeps Hinglish as Hinglish.
RECOMMENDED_OLLAMA_MODEL = "qwen3.5:4b"
RECOMMENDED_OLLAMA_SIZE_GB = 3.3


def pull_ollama_model(name: str, progress=None, cancel=None) -> bool:
    """Download a model through the local Ollama server (starting it if needed).
    ``progress(fraction, text)`` is called as layers arrive. Ollama fetches from
    its own registry and verifies every layer's digest."""
    import json
    if "cloud" in name.lower():
        return False
    if not (_up(OLLAMA_URL) or (ollama_exe() and SERVER.ensure())):
        if progress:
            progress(0.0, "Ollama isn't installed or didn't start")
        return False
    req = urllib.request.Request(OLLAMA_URL + "/api/pull", data=json.dumps({"model": name, "stream": True}).encode(),
                                 headers={"Content-Type": "application/json"})
    ok = False
    try:
        with urllib.request.urlopen(req, timeout=60) as r:  # noqa: S310 (loopback only)
            for line in r:
                SERVER.touch()                     # don't idle-stop mid-download
                if cancel and cancel():
                    return False
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                if ev.get("error"):
                    if progress:
                        progress(0.0, f"Download failed: {ev['error']}")
                    return False
                status = ev.get("status", "")
                total, done = ev.get("total") or 0, ev.get("completed") or 0
                if progress:
                    progress(done / total if total else 0.0,
                             f"{status} {done / 1e9:.2f} / {total / 1e9:.2f} GB" if total else status)
                ok = status == "success"
    except Exception as e:
        if progress:
            progress(0.0, f"Download failed: {e}")
        return False
    return ok


SERVER = ServerManager()
