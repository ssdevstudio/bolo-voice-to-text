"""Output Modes: the steps every dictation runs, chosen per app (Hex "Output").

A mode is a section in ``modes.ini`` (user data dir)::

    [Email]
    apps = outlook.exe, olk.exe, title:Gmail
    fillers = yes
    dedupe = yes
    ai = yes
    ai_prompt = Make this a short, polite email. Keep my language.
    vocabulary = Priya Raghavan, Q3 roadmap
    script =

``[Default]`` runs when no other mode matches the app in front. ``apps``
matches the foreground program's exe name (``chrome.exe``) or, with the
``title:`` prefix, text in its window title (useful for websites:
``title:Gmail``, ``title:WhatsApp``). ``vocabulary`` lists names and terms
used only in that mode's apps (on top of the global vocabulary): they go to
the speech model's glossary, fix casing, and are given to the AI rewrite.

Steps run in Hex's order:
  1. text replacements + vocabulary casing (always, see text_output)
  2. built-in cleanups  — ``fillers`` (um/uh/hmm…) and ``dedupe`` ("the the")
  3. your own script     — any command; dictation on stdin, result on stdout
  4. AI rewrite          — local LLM (ai_rewrite), only if AI is enabled
"""
from __future__ import annotations

import configparser
import ctypes
import os
import re
import subprocess
from dataclasses import dataclass, field

from . import config, text_output

MODES_FILE = "modes.ini"

DEFAULT_MODES_TEXT = """\
# Bolo Output Modes — one [section] per mode.
# apps   = exe names and/or title:<text in window title>, comma separated
# fillers/dedupe/ai = yes or no
# ai_prompt = what the local AI should do (needs Settings > AI rewrite ON)
# vocabulary = names/terms for these apps only, comma separated (e.g. useEffect, kubectl)
# script = optional command: gets the text on stdin, prints the new text

[Default]
fillers = no
dedupe = yes
ai = no

[Email]
apps = outlook.exe, olk.exe, thunderbird.exe, title:Gmail, title:Outlook
fillers = yes
dedupe = yes
ai = yes
ai_prompt = Clean this up as part of a polite, professional email. Keep my language.

[Chat]
apps = whatsapp.exe, telegram.exe, slack.exe, discord.exe, title:WhatsApp
fillers = yes
dedupe = yes
ai = no

[Code]
apps = code.exe, cursor.exe, windowsterminal.exe, devenv.exe, idea64.exe
fillers = yes
dedupe = yes
ai = no
"""

_FILLERS = ["um", "umm", "uh", "uhh", "uh huh", "hmm", "hmmm", "erm", "er", "ah"]
_DUP_RE = re.compile(r"\b(\w+)(\s+\1\b)+", re.IGNORECASE)
# Indian languages repeat words on purpose ("kya kya", "kabhi kabhi", "dheere dheere",
# "nahi nahi nahi"), so there only a run of 4+ — a speech-model loop — is collapsed.
_LOOP_RE = re.compile(r"\b(\w+)(\s+\1\b){3,}", re.IGNORECASE)


@dataclass
class Mode:
    name: str
    apps: list[str] = field(default_factory=list)
    fillers: bool = False
    dedupe: bool = True
    ai: bool = False
    ai_prompt: str = ""
    script: str = ""
    vocabulary: list[str] = field(default_factory=list)

    def matches(self, exe: str, title: str) -> bool:
        exe, title = exe.lower(), title.lower()
        for a in self.apps:
            a = a.strip().lower()
            if not a:
                continue
            if a.startswith("title:"):
                if a[6:].strip() and a[6:].strip() in title:
                    return True
            elif a == exe or (not a.endswith(".exe") and a + ".exe" == exe):
                return True
        return False


def _path() -> str:
    return os.path.join(config._get_user_data_dir(), MODES_FILE)


def load_modes_text() -> str:
    try:
        with open(_path(), encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return DEFAULT_MODES_TEXT
    except Exception as e:
        print(f"[Modes] read failed: {e}")
        return DEFAULT_MODES_TEXT


def parse_modes(text: str) -> list[Mode]:
    cp = configparser.ConfigParser(interpolation=None, comment_prefixes=("#", ";"))
    cp.optionxform = str.lower
    cp.read_string(text)
    modes = []
    for sec in cp.sections():
        s = cp[sec]
        modes.append(Mode(
            name=sec,
            apps=[a.strip() for a in s.get("apps", "").split(",") if a.strip()],
            fillers=s.getboolean("fillers", False),
            dedupe=s.getboolean("dedupe", True),
            ai=s.getboolean("ai", False),
            ai_prompt=s.get("ai_prompt", "").strip(),
            script=s.get("script", "").strip(),
            vocabulary=[t.strip() for t in s.get("vocabulary", "").split(",") if t.strip()],
        ))
    if not any(m.name.lower() == "default" for m in modes):
        modes.insert(0, Mode("Default"))
    return modes


def save_modes_text(text: str) -> str | None:
    """Validate and save. Returns an error message, or None on success."""
    try:
        parse_modes(text)
    except configparser.Error as e:
        return f"Can't read modes: {e}"
    try:
        os.makedirs(os.path.dirname(_path()), exist_ok=True)
        tmp = _path() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, _path())
    except OSError as e:
        return f"Can't save: {e}"
    return None


def load_modes() -> list[Mode]:
    try:
        return parse_modes(load_modes_text())
    except configparser.Error as e:
        print(f"[Modes] modes.ini invalid ({e}); using built-in defaults")
        return parse_modes(DEFAULT_MODES_TEXT)


def mode_for(exe: str, title: str, modes: list[Mode] | None = None) -> Mode:
    modes = load_modes() if modes is None else modes
    for m in modes:
        if m.name.lower() != "default" and m.matches(exe, title):
            return m
    return next((m for m in modes if m.name.lower() == "default"), Mode("Default"))


# ── Foreground app ────────────────────────────────────────────────────────
def app_for_window(hwnd: int | None) -> tuple[str, str]:
    """(exe name, window title) for a window handle; ('', '') if unknown."""
    if not hwnd:
        return "", ""
    try:
        user32 = ctypes.windll.user32
        n = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(n + 1)
        user32.GetWindowTextW(hwnd, buf, n + 1)
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        exe = ""
        try:
            import psutil
            exe = psutil.Process(pid.value).name()
        except Exception:
            pass
        return exe.lower(), buf.value
    except Exception:
        return "", ""


# ── Steps ─────────────────────────────────────────────────────────────────
_FILLER_RULES = text_output.build_rules([(f, "") for f in _FILLERS])


def remove_fillers(text: str) -> str:
    return text_output.apply_rules(text, _FILLER_RULES)


def dedupe_words(text: str, language: str | None = None) -> str:
    lang = (language or config.DEFAULT_LANGUAGE or "").lower()
    if lang.startswith("en"):
        return _DUP_RE.sub(r"\1", text)
    return _LOOP_RE.sub(r"\1", text)


def run_script(cmd: str, text: str, timeout: float = 5.0) -> str:
    try:
        r = subprocess.run(cmd, input=text, capture_output=True, text=True, encoding="utf-8",
                           timeout=timeout, shell=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.rstrip("\r\n")
        print(f"[Modes] script exit {r.returncode}: {r.stderr.strip()[:200]}")
    except Exception as e:
        print(f"[Modes] script failed: {e}")
    return text


@dataclass
class OutputResult:
    text: str
    mode: str
    steps: list[str]
    app: str
    ai: str = ""   # what happened with AI rewrite, in words (shown on the dashboard)


def process(text: str, hwnd: int | None = None, ai_enabled: bool | None = None) -> OutputResult:
    """Run the whole Output pipeline for the app that owns ``hwnd``."""
    exe, title = app_for_window(hwnd)
    mode = mode_for(exe, title)
    steps: list[str] = []
    out = text
    if not out:
        return OutputResult(out, mode.name, steps, exe)

    if config.SPOKEN_COMMANDS:                 # engines that skip post-processing (Google Hinglish)
        new = text_output.apply_spoken_punctuation(
            out, hindi=(config.DEFAULT_LANGUAGE or "").lower().startswith("hi"))
        if new != out:
            steps.append("punctuation")
        out = new
    new = text_output.apply_user_output(out, extra_vocabulary=mode.vocabulary)
    if new != out:
        steps.append("replacements")
    out = new
    if mode.fillers:
        new = remove_fillers(out)
        if new != out:
            steps.append("fillers")
        out = new
    if mode.dedupe:
        new = dedupe_words(out)
        if new != out:
            steps.append("dedupe")
        out = new
    if mode.script:
        new = run_script(mode.script, out)
        if new != out:
            steps.append("script")
        out = new
    use_ai = config.AI_ENABLED if ai_enabled is None else ai_enabled
    if not mode.ai:
        ai = f"off in {mode.name} mode"
    elif not use_ai:
        ai = "off (AI Rewrite switch)"
    else:
        from .ai_rewrite import REWRITER
        new = REWRITER.rewrite(out, mode.ai_prompt,
                               text_output._clean_terms(mode.vocabulary + text_output.load_vocabulary()))
        ai = REWRITER.last_outcome or "used"
        if new != out:
            steps.append("ai")
        out = new
    return OutputResult(out, mode.name, steps, exe, ai)


def vocabulary_for_window(hwnd: int | None) -> list[str]:
    """The per-app vocabulary of the mode that owns ``hwnd`` ([] if none)."""
    try:
        exe, title = app_for_window(hwnd)
        return list(mode_for(exe, title).vocabulary)
    except Exception:
        return []


def modes_using_ai() -> list[str]:
    return [m.name for m in load_modes() if m.ai]
