# Bolo — Voice-to-Text for India

Bolo is a Windows desktop app that lets you dictate text directly into any
focused input field using your voice. It supports **12 Indian languages plus
Hinglish** (Hindi–English code-switching) and runs both **cloud STT** (Google
Speech) and **local STT** (Whisper / dedicated Hinglish models, GPU-accelerated).

Hold a key. Speak. Release. Your words land where the cursor is.

---

## For end users — just want to use it

👉 **[INSTALL.md](INSTALL.md)** — download `BoloSetup-<version>.exe` (or the
portable zip) from the
[Releases page](https://github.com/ssdevstudio/bolo-voice-to-text/releases/latest)
and follow the 5-minute quick-install guide. No admin rights, Python or
developer tools needed.

Publishing to winget and the Microsoft Store (both free) is described in
[packaging/README.md](packaging/README.md).

---

## For developers — run from source

### Prerequisites

- Python 3.10+ (3.13 tested)
- Windows 10/11 (Linux/macOS not yet supported)
- Optional: NVIDIA GPU with CUDA for faster local STT

### Install

```powershell
git clone https://github.com/ssdevstudio/bolo-voice-to-text.git
cd bolo-voice-to-text
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### Run

```powershell
python main.py
```

The system tray icon will appear; the dashboard window opens on first launch.

### Test

```powershell
python -X utf8 tests/test_hinglish_cleanup.py
```

52 regression tests covering the Hinglish cleanup pipeline.

### Build the `.exe`

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

Output (in `dist\`):

| File | What it is |
|---|---|
| `BoloSetup-<ver>.exe` | Windows installer (~140 MB). Per-user, no admin needed; Start Menu + optional desktop/startup shortcuts; clean uninstall (asks before deleting your settings) |
| `Bolo-<ver>-portable.zip` | Same app, unzip-and-run |
| `Bolo\Bolo.exe` | The app folder itself (one-folder build: starts much faster than a single packed exe) |
| `bolo-cli.exe` | Console companion (also copied into `Bolo\`) |

The installer step needs [Inno Setup 6](https://jrsoftware.org/isinfo.php)
(`winget install JRSoftware.InnoSetup`); without it the build skips the installer.
torch/transformers are not bundled; install `requirements-convert.txt` only if you
need to convert a new STT model.

---

## Features

| Area              | Details                                                          |
|-------------------|------------------------------------------------------------------|
| Hotkey            | Configurable (default Right Alt); 100–1000 ms long-press. **Hold** or **Toggle** mode (tap to start/stop, Esc cancels); Alt+Tab-style chords never trigger recording |
| Double-tap lock   | Hold mode: tap twice quickly → hands-free recording; tap again to finish, Esc cancels (Esc is swallowed) |
| Paste Last        | `Ctrl+Alt+V` pastes your last dictation again (survives restarts) |
| Output Modes      | Per-app / per-website steps (`modes.ini`): filler removal, de-dupe, your own script, local AI rewrite, and per-app `vocabulary =` terms (glossary, casing, AI) |
| Local AI rewrite  | LM Studio or Ollama on 127.0.0.1 — cloud models are never used; on timeout the raw text is pasted. Bolo starts the server in the background only when a rewrite is needed and stops it after 10 idle minutes (only one it started itself). **Get faster model** downloads `qwen3.5:4b` (3.3 GB), which fits in a 6 GB GPU next to the speech model |
| Live preview      | Words appear while you speak (Whisper engine, optional)          |
| Microphone picker | Choose which mic Bolo listens to                                  |
| Meetings          | Records your mic (You) + PC audio via WASAPI loopback (Them) → local You/Them transcript, AI title/summary/chapters; view in the app and export as Markdown, text, SRT subtitles or JSON |
| Annotate          | `Ctrl+Alt+A`: freeze the screen, draw while you talk → PNG + note, image copied |
| CLI / API / MCP   | `bolo-cli` (transcribe, dictation, history, meetings), token-protected local API, read-only MCP server for meetings |
| Updates           | Daily check of GitHub releases (optional); one click downloads the installer, checks its size and SHA-256 against GitHub's, installs silently and restarts Bolo |
| Vocabulary        | Names/terms list — fed to Whisper as a prompt, and their spelling/casing is fixed in every engine's output |
| Text replacements | `phrase => output` rules (case-insensitive, whole words, longest match wins; empty output deletes fillers like "um") |
| Learns your fixes | History → **Fix**: correct a dictation and Bolo remembers the misheard words ("list sirf" → "lip sync") as replacements and adds names/terms to the vocabulary |
| Password fields   | Bolo doesn't record or paste while a password box has focus (Win32 `ES_PASSWORD` + UI Automation `IsPassword`) |
| Languages         | Hinglish, English (India), Hindi, Bengali, Tamil, Telugu, Marathi, Gujarati, Kannada, Malayalam, Odia, Punjabi |
| Engines           | Google Speech (cloud) and Whisper / Hinglish models (local)       |
| Hinglish models   | Oriserve *Hindi2Hinglish* Whisper fine-tunes (Apache-2.0): **Prime** (default on 6 GB+ GPUs, max accuracy, 1.5 GB), **Apex** (smaller GPUs, 814 MB), **Swift** (CPU, 76 MB). Write Roman Hinglish directly; downloaded on first use, pinned to a commit and SHA-256 checked |
| Injection         | Clipboard paste (multi-line / unicode) or direct keystroke type  |
| Spoken punctuation | "comma", "full stop", "question mark", "exclamation mark", "new line" / "nayi line", "new paragraph" / "naya paragraph" (Hindi: पूर्ण विराम → ।) |
| Scratch that      | Say only "scratch that" or "ye hata do" to take back your last dictation (same window, within 10 minutes) |
| Long dictations   | Recordings over 20 s are decoded as one GPU batch: faster, and more accurate on long Hinglish dictation |
| Frees the GPU     | After 20 idle minutes the speech model leaves the graphics card (~2 GB) and loads again (~2 s) when you next speak |
| Bluetooth mic hint | A one-time hint when the mic is a Bluetooth headset in call quality (8–16 kHz) |
| Mouse button      | Optionally dictate with the Back or Forward mouse side button (hold / toggle / double-tap, like the key) |
| Copy diagnostics  | Settings → About: versions, hardware, setup and recent errors for a bug report — no dictation text |
| Meeting detection | When Zoom, Teams, Meet (browser), WhatsApp, Slack, Webex… holds the mic for a few seconds, a small corner card offers to record (Record / Not now / Never for this app) — or records automatically and stops when the call ends. Off / Ask me / Record automatically in Settings → Advanced |
| Back up & restore | Settings → Advanced: one `.bolo.json` file with your settings, vocabulary, text replacements and Output Modes (no history or meetings); restoring saves a copy of the current setup first and skips invalid values |
| Themes            | Dark, Light or follow Windows (System) — Settings → General → Appearance |
| Hindi interface   | Bolo's own windows, menus, tray and status pill in Hindi (हिन्दी) — Settings → General → Interface Language; independent of the dictation language |
| GUI               | customtkinter app: dashboard with usage stats (words today / this week, minutes saved, day streak) and recent dictations; tabbed Settings (General · Speech · Words & AI · Audio · Advanced · About) |
| Status pill       | Small always-on-top pill at the bottom of the screen: listening / hands-free / transcribing / AI rewriting / inserted, with live waveform and timer. Never steals focus (toggle in Settings → General) |
| Onboarding        | First-run 5-page wizard (welcome / mic test / language / on-device vs online engine / practice) |
| Installer         | Inno Setup per-user installer + portable zip; friendly crash dialog that points to the logs |
| History           | Searchable; kept 1 / 7 / 30 / 90 days (you choose); history and meeting transcripts are encrypted with your Windows account (DPAPI) |
| Persistence       | Atomic JSON IO with per-path locks; settings, history, `vocabulary.json`, `replacements.json` in `%APPDATA%\Bolo\` |
| Auto-startup      | Optional Windows Run-on-Startup registry entry (Store build: Windows' Startup apps setting) |
| Store / winget    | MSIX package for the Microsoft Store (updates and startup handled by Windows) and winget manifests — see [packaging/README.md](packaging/README.md) |

---

## Hinglish accuracy

Local benchmark on 16 Hindi/Hinglish clips (two Windows voices, RTX 4050), word
error rate after spelling normalisation:

| Model            | Clean | Light noise | Heavy noise | Time / clip |
|------------------|-------|-------------|-------------|-------------|
| Zero-STT (old)   | 15.5% | 33.3%       | 50.0%       | 1.3 s       |
| Swift            | 3.6%  | 17.3%       | 38.1%       | 0.2 s       |
| **Apex**         | 3.6%  | 11.3%       | 27.4%       | 0.45 s      |
| Prime            | 2.4%  | 8.3%        | 25.0%       | 1.05 s      |

**Quiet and whispered speech.** Bolo normalises the loudness of the *speech*
(not the pauses), limits peaks instead of saturating them, and uses a gentler
speech detector (Silero threshold 0.3) with a retry when a segment decodes badly.
Same 16 clips through the full pipeline:

| Model, pipeline | Normal | Quiet (−20 dB) | Whispered | Loud | Long, fading out |
|---|---|---|---|---|---|
| Apex, before   | 2.4% | 16.7% | 8.3% | 1.2% | 4.8% |
| Apex, now      | 0.6% | 13.7% | 6.5% | 1.2% | 4.8% |
| **Prime, now** | 0.0% | 10.7% | 3.6% | 0.0% | 6.5% |

No text was produced on any of 11 noise-only clips (hiss, fan hum, typing).
*Auto* therefore picks **Prime on GPUs with 6 GB or more** (~2 GB of VRAM, a 30 s
dictation takes ~3.7 s on an RTX 4050), Apex on smaller GPUs and Swift on CPU;
an already-downloaded model is used while the preferred one downloads. If the
mic is very quiet (speech under −45 dBFS) Bolo says so, since no software boost
recovers speech buried in mic hiss. Repeated words that are part of Hindi
("kya kya", "kabhi kabhi") are no longer removed by the de-duplicate step.

Pick the model in *Settings → Hinglish Model*. The dashboard shows which engine
and Output Mode handled the last dictation and whether the local AI ran.

## Command line, local API and MCP

`dist\bolo-cli.exe` is a small console companion to `Bolo.exe`:

```powershell
bolo-cli transcribe meeting.m4a --language en-IN   # WAV/MP3/M4A/MP4/OGG/WebM/FLAC
bolo-cli status
bolo-cli dictation toggle        # start | stop | toggle | cancel
bolo-cli paste-last
bolo-cli history invoice
bolo-cli meetings list | show <id> | search budget | start | stop
bolo-cli meetings export <id> notes.srt        # or .md / .txt / .json; no file = stdout
bolo-cli mcp                     # MCP server over stdio
```

Commands that need the app use its local API (`127.0.0.1:47821`, bearer token in
`%APPDATA%\Bolo\api.json`) and start Bolo minimised if needed. `mcp` and
`meetings list/show/search` read local files and work without the app.
MCP client config: `{"mcpServers": {"bolo": {"command": "bolo-cli", "args": ["mcp"]}}}`
— tools `list_meetings`, `search_transcripts`, `get_transcript`,
`get_meeting_notes`, `get_chapters`; resources `bolo-meeting://<id>`.

## Architecture

```
main.py              # single-instance lock, lifecycle, signal handling
src/
  config.py          # atomic JSON IO, settings, default values
  audio_engine.py    # PyAudio capture, STT pipeline, Hinglish polisher (60+ phonetic rules)
  hotkey_monitor.py  # keyboard hook, HWND capture for accurate injection
  injector.py        # focus restore + clipboard paste / direct keystroke fallback
  text_output.py     # vocabulary + text replacements (ported from Hex's design)
  hinglish_models.py # Apex / Swift / Prime Hinglish models: pinned download + casual spelling
  modes.py           # per-app Output Modes pipeline (fillers, dedupe, script, AI)
  ai_rewrite.py      # local LLM rewrite via LM Studio / Ollama (loopback only)
  ai_server.py       # starts Ollama / LM Studio on demand, stops it when idle
  focus_guard.py     # is the focused control a password box?
  mic_info.py        # mic bus + sample rate (Bluetooth / call-quality detection)
  mouse_hook.py      # mouse side button as a dictation key (WH_MOUSE_LL)
  diagnostics.py     # privacy-safe report for bug reports
  meeting_detect.py  # which call app holds the mic (Windows consent store) → offer to record
  meeting_prompt.py  # the no-focus "Meeting detected" corner card
  backup.py          # settings / vocabulary / replacements / Output Modes backup file
  i18n.py            # Hindi interface strings (i18n_hi.json) + customtkinter hooks
  history.py         # rich history entries (raw, final, app, engine, mode)
  meetings.py        # mic + WASAPI loopback recorder → You/Them transcript
  meeting_store.py   # meeting files + BM25 search (stdlib only, used by CLI/MCP)
  annotate.py        # Ctrl+Alt+A screen annotation overlay
  local_api.py       # token-protected 127.0.0.1 API
  mcp_server.py      # read-only MCP server (stdio)
  updates.py         # daily GitHub release check + verified one-click update
cli.py               # bolo-cli entry point
packaging/           # winget manifest generator, MSIX manifest + build script
  gui.py             # dashboard / history / settings (customtkinter)
  tray_icon.py       # pystray menu + waveform status overlay
  onboarding.py      # first-run wizard
  utils.py           # rotating log file + stdout/stderr capture
tests/
  test_hinglish_cleanup.py  # 52 regression cases (English-word safety, ITRANS quirks, etc.)
  test_text_output.py       # replacement/vocabulary cases mirrored from Hex's test-suite
  test_shortcut_modes.py    # hold/toggle/double-tap/Esc/chord-guard behaviour
  test_features.py          # modes, AI rewrite (fake server), history, meetings, MCP, API
```

## Project documents

- [Bild_PRD_v1.0.md](Bild_PRD_v1.0.md) — original product requirements
- [INSTALL.md](INSTALL.md) — end-user install guide
- [LICENSE](LICENSE) — MIT

## Credits

Shortcut modes, Paste Last, Vocabulary, Text Replacements and searchable
History were inspired by [Hex](https://github.com/anomalyco/hex) (MIT), a
local dictation app for Mac, Windows and Linux.
