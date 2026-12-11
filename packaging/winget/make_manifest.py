"""Write the winget manifests for a published Bolo release.

    python packaging/winget/make_manifest.py 1.3.0

Reads the release from GitHub (installer URL + the SHA-256 digest GitHub
computed for the uploaded file), so the manifest always matches what users
download — never a local build. Output:
packaging/winget/manifests/s/SSDevStudio/Bolo/<version>/

Check it with ``winget validate --manifest <that folder>``, try it with
``winget install --manifest <that folder>``, then submit it to
https://github.com/microsoft/winget-pkgs (a pull request, or
``wingetcreate submit <folder>``).
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request

REPO = "ssdevstudio/bolo-voice-to-text"
PACKAGE_ID = "SSDevStudio.Bolo"
MANIFEST_VERSION = "1.10.0"
INNO_APP_ID = "{6C1F3B2E-8E1A-4F7B-9B44-2D9A5B0C7E31}"   # installer/Bolo.iss AppId
HERE = os.path.dirname(os.path.abspath(__file__))


def release(version: str) -> dict:
    url = f"https://api.github.com/repos/{REPO}/releases/tags/v{version}"
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json",
                                               "User-Agent": "bolo-winget-manifest"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main(version: str) -> str:
    rel = release(version)
    asset = next((a for a in rel.get("assets", []) if a.get("name") == f"BoloSetup-{version}.exe"), None)
    if not asset or not str(asset.get("digest", "")).startswith("sha256:"):
        raise SystemExit(f"Release v{version} has no BoloSetup-{version}.exe with a sha256 digest")
    sha = asset["digest"].split(":", 1)[1].upper()
    date = (rel.get("published_at") or "")[:10]
    out = os.path.join(HERE, "manifests", "s", "SSDevStudio", "Bolo", version)
    os.makedirs(out, exist_ok=True)
    head = f"# yaml-language-server: $schema=https://aka.ms/winget-manifest.{{kind}}.{MANIFEST_VERSION}.schema.json\n\n"
    files = {
        f"{PACKAGE_ID}.yaml": ("version", f"""PackageIdentifier: {PACKAGE_ID}
PackageVersion: {version}
DefaultLocale: en-US
ManifestType: version
ManifestVersion: {MANIFEST_VERSION}
"""),
        f"{PACKAGE_ID}.installer.yaml": ("installer", f"""PackageIdentifier: {PACKAGE_ID}
PackageVersion: {version}
InstallerLocale: en-US
MinimumOSVersion: 10.0.17763.0
InstallerType: inno
Scope: user
InstallModes:
- interactive
- silent
- silentWithProgress
UpgradeBehavior: install
ReleaseDate: {date}
AppsAndFeaturesEntries:
- DisplayName: Bolo
  Publisher: Bolo Contributors
  ProductCode: '{INNO_APP_ID}_is1'
Installers:
- Architecture: x64
  InstallerUrl: {asset['browser_download_url']}
  InstallerSha256: {sha}
  ProductCode: '{INNO_APP_ID}_is1'
ManifestType: installer
ManifestVersion: {MANIFEST_VERSION}
"""),
        f"{PACKAGE_ID}.locale.en-US.yaml": ("defaultLocale", f"""PackageIdentifier: {PACKAGE_ID}
PackageVersion: {version}
PackageLocale: en-US
Publisher: Bolo Contributors
PublisherUrl: https://github.com/ssdevstudio
PublisherSupportUrl: https://github.com/{REPO}/issues
PackageName: Bolo
PackageUrl: https://github.com/{REPO}
License: MIT
LicenseUrl: https://github.com/{REPO}/blob/main/LICENSE
Copyright: Copyright (c) 2025 Bolo Contributors
ShortDescription: Offline voice typing for Windows — Hinglish, English and 10 Indian languages.
Description: |-
  Hold a key, speak, and Bolo types into any app. Speech recognition runs on your PC
  (Whisper and Hinglish-tuned models), with optional local AI cleanup through Ollama or
  LM Studio, meeting transcripts, per-app output modes and a command-line tool.
Moniker: bolo
Tags:
- dictation
- hindi
- hinglish
- speech-to-text
- voice-typing
- whisper
ReleaseNotesUrl: {rel.get('html_url', f'https://github.com/{REPO}/releases/tag/v{version}')}
ManifestType: defaultLocale
ManifestVersion: {MANIFEST_VERSION}
"""),
    }
    for name, (kind, body) in files.items():
        with open(os.path.join(out, name), "w", encoding="utf-8", newline="\n") as f:
            f.write(head.replace("{kind}", kind) + body)
    print(f"Wrote {out}  (installer SHA-256 {sha})")
    return out


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: make_manifest.py VERSION   (e.g. 1.3.0)")
    main(sys.argv[1])
