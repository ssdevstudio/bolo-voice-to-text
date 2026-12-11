"""Back up and restore Bolo's setup in one file (``*.bolo.json``): settings,
vocabulary, text replacements and Output Modes. History and meetings are
not included (they are personal and stay encrypted on this PC).

A restore validates every value the same way Settings does (unknown keys and
bad values are skipped and reported) and first saves the current setup next
to the other data as ``settings-before-restore-<time>.bolo.json``.
"""
from __future__ import annotations

import json
import os
import time
from typing import Any

from . import config, modes, text_output

FORMAT = "bolo-settings-1"
EXTENSION = ".bolo.json"
# Per-PC state that shouldn't travel to another machine.
_SKIP = {"WINDOW_GEOMETRY", "ONBOARDING_COMPLETED", "TRAY_HINT_SHOWN", "RUN_ON_STARTUP", "INPUT_DEVICE"}


def export_data() -> dict[str, Any]:
    settings = {k: getattr(config, k, v) for k, v in config._DEFAULTS.items() if k not in _SKIP}
    has_modes = os.path.exists(modes._path())
    return {
        "format": FORMAT,
        "bolo_version": config.VERSION,
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "settings": settings,
        "vocabulary": text_output.load_vocabulary(),
        "replacements": [{"phrase": p, "output": o} for p, o in text_output.load_replacements()],
        "modes_ini": modes.load_modes_text() if has_modes else None,
    }


def export_file(path: str) -> str:
    data = export_data()
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    return path


def default_filename() -> str:
    return f"Bolo settings {time.strftime('%Y-%m-%d')}{EXTENSION}"


def import_file(path: str) -> dict[str, Any]:
    """Restore a backup. Returns {"settings": n, "skipped": [(key, why)], "vocabulary": n,
    "replacements": n, "modes": bool, "safety_copy": path}. Raises ValueError for a
    file that isn't a Bolo backup."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise ValueError(f"Can't read {os.path.basename(path)}: {e}") from e
    if not isinstance(data, dict) or data.get("format") != FORMAT:
        raise ValueError("This isn't a Bolo settings backup.")

    safety = os.path.join(config._get_user_data_dir(),
                          f"settings-before-restore-{time.strftime('%Y%m%d-%H%M%S')}{EXTENSION}")
    export_file(safety)

    report: dict[str, Any] = {"settings": 0, "skipped": [], "vocabulary": 0, "replacements": 0,
                              "modes": False, "safety_copy": safety}
    settings = data.get("settings") if isinstance(data.get("settings"), dict) else {}
    for key, value in settings.items():
        if key in _SKIP:
            continue
        if key not in config._DEFAULTS:
            report["skipped"].append((key, "unknown setting"))
            continue
        if getattr(config, key, None) == value:
            continue
        if config.save_setting(key, value):
            report["settings"] += 1
        else:
            report["skipped"].append((key, f"invalid value {value!r}"))

    vocab = data.get("vocabulary")
    if isinstance(vocab, list):
        terms = [t for t in vocab if isinstance(t, str)]
        text_output.save_vocabulary(terms)
        report["vocabulary"] = len(text_output.load_vocabulary())
    reps = data.get("replacements")
    if isinstance(reps, list):
        rules = [(r.get("phrase", ""), r.get("output", "")) for r in reps
                 if isinstance(r, dict) and isinstance(r.get("phrase"), str) and isinstance(r.get("output", ""), str)]
        text_output.save_replacements(rules)
        report["replacements"] = len(text_output.load_replacements())
    ini = data.get("modes_ini")
    if isinstance(ini, str) and ini.strip():
        err = modes.save_modes_text(ini)
        if err:
            report["skipped"].append(("Output Modes", err))
        else:
            report["modes"] = True
    return report
