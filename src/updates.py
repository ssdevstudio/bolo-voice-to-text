"""Once-a-day check for a newer Bolo release on GitHub, and one-click update.
The check sends one anonymous GET to api.github.com — no dictation data.

Updating downloads the release's ``BoloSetup-<version>.exe``, refuses it
unless its size and SHA-256 match what GitHub reports for that asset, then
runs it silently; the installer closes Bolo, replaces the files (settings,
history and models are untouched) and starts the new version."""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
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
        installer = _installer_asset(data, latest)
    except Exception as e:
        print(f"[Update] check failed: {e}")
        if raise_errors:
            raise
        return None
    config.atomic_json_write(state_path, {"checked": time.time(), "latest": latest, "url": url,
                                          "installer": installer})
    return (latest, url) if latest and is_newer(latest) else None


# ── One-click update ──────────────────────────────────────────────────────
_ALLOWED_HOSTS = ("github.com", "objects.githubusercontent.com", "release-assets.githubusercontent.com")


def _installer_asset(release: dict, version: str) -> dict | None:
    """The release's installer with the SHA-256 GitHub computed on upload."""
    for a in release.get("assets") or []:
        name = str(a.get("name", ""))
        digest = str(a.get("digest") or "")
        if re.fullmatch(r"BoloSetup-[\d.]+\.exe", name) and digest.startswith("sha256:"):
            return {"version": version, "name": name, "url": a.get("browser_download_url", ""),
                    "size": int(a.get("size") or 0), "sha256": digest.split(":", 1)[1].lower()}
    return None


def installer_info() -> dict | None:
    """Installer details for the newer release found by the last check (None if
    there's no update or the release has no verifiable installer)."""
    state = config.atomic_json_read(os.path.join(config._get_user_data_dir(), _STATE), default={}) or {}
    inst = state.get("installer")
    if isinstance(inst, dict) and is_newer(str(inst.get("version", ""))) and inst.get("sha256") and inst.get("url"):
        return inst
    return None


def download_installer(info: dict, progress=None, cancel=None, timeout: float = 30.0) -> str:
    """Download and verify the installer; returns its path. Raises on any mismatch."""
    import urllib.parse
    host = (urllib.parse.urlparse(info["url"]).hostname or "").lower()
    if urllib.parse.urlparse(info["url"]).scheme != "https" or host not in _ALLOWED_HOSTS:
        raise ValueError(f"refusing installer URL on {host}")
    folder = os.path.join(tempfile.gettempdir(), "Bolo-update")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, os.path.basename(info["name"]))
    part = path + ".part"
    h = hashlib.sha256()
    req = urllib.request.Request(info["url"], headers={"User-Agent": f"Bolo/{config.VERSION}"})
    done = 0
    with urllib.request.urlopen(req, timeout=timeout) as r, open(part, "wb") as f:  # noqa: S310 (https, GitHub only)
        final_host = (urllib.parse.urlparse(r.geturl()).hostname or "").lower()
        if final_host not in _ALLOWED_HOSTS:
            raise ValueError(f"installer redirected to {final_host}")
        total = int(info.get("size") or r.headers.get("Content-Length") or 0)
        while True:
            if cancel and cancel():
                raise InterruptedError("cancelled")
            chunk = r.read(1 << 16)
            if not chunk:
                break
            f.write(chunk)
            h.update(chunk)
            done += len(chunk)
            if progress and total:
                progress(done / total)
    if info.get("size") and done != int(info["size"]):
        os.remove(part)
        raise ValueError(f"size mismatch ({done} != {info['size']} bytes)")
    if h.hexdigest() != info["sha256"]:
        os.remove(part)
        raise ValueError("SHA-256 mismatch — download discarded")
    os.replace(part, path)
    return path


def run_installer(path: str) -> None:
    """Start the installer silently and detached; it closes Bolo, updates it in
    place and starts the new version (/RELAUNCH=1, see installer/Bolo.iss)."""
    flags = 0x00000008 | 0x00000200 if os.name == "nt" else 0   # DETACHED_PROCESS | NEW_PROCESS_GROUP
    subprocess.Popen([path, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH=1"],
                     close_fds=True, creationflags=flags)
