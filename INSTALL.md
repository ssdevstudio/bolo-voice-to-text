# Installing Bolo

Bolo is a Windows voice-to-text app for Indian languages and Hinglish. This
guide is for **end users** who just want to install and use Bolo — no Python
or developer tools required.

## System requirements

| Item       | Minimum                              |
|------------|--------------------------------------|
| OS         | Windows 10 21H2+ or Windows 11       |
| RAM        | 4 GB (8 GB recommended)              |
| Disk       | ~400 MB for the app, plus 0.1–1.5 GB for the Hinglish speech model |
| GPU        | Optional — NVIDIA CUDA for faster, more accurate local STT (6 GB+ uses the best Hinglish model) |
| Microphone | Required                             |
| Internet   | Needed only for Google Speech engine and first-run Hinglish model download |

## Quick install (5 minutes)

1. **Download `BoloSetup-<version>.exe`** (~110 MB) from:
   👉 https://github.com/ssdevstudio/bolo-voice-to-text/releases/latest

2. **Run it.** No admin rights needed — Bolo installs for your user only
   (`%LOCALAPPDATA%\Programs\Bolo`). Pick whether you want a desktop icon and
   whether Bolo should start with Windows.

3. **First launch**:
   - Allow microphone access if Windows prompts
   - The onboarding wizard asks for your language and whether speech should be
     recognised on your PC (private, recommended) or by Google (online)
   - With Hinglish on your PC, the Hinglish speech model downloads in the
     background on first start; until then a smaller model is used

4. **Start dictating**:
   - Click into any text field (browser, email, Notepad, anything)
   - Hold **Right Alt** and speak — a small pill near the bottom of the screen
     shows Bolo is listening
   - Release — your words appear at the cursor

Bolo lives in the system tray (hover the icon to see its status). Closing the
window keeps it running; right-click the tray icon → **Quit Bolo** to exit.

### Portable version (no installer)

Download `Bolo-<version>-portable.zip`, unzip it anywhere, and run
`Bolo\Bolo.exe`. Settings and models are stored in `%APPDATA%\Bolo` either way.

### Upgrading from 1.2.x (single `Bolo.exe`)

Run the installer, start the new Bolo once (it closes the old one), then
delete the old `Bolo.exe`. Your settings and history are kept. If "Run on
Startup" was on, it now points at the installed copy automatically.

## Troubleshooting

### "Windows protected your PC" / SmartScreen warning

Bolo isn't code-signed yet (signing costs ~$200/yr for a code-signing cert).
SmartScreen flags unknown publishers by default.

1. Click **More info**
2. Click **Run anyway**

This is a one-time prompt per machine.

### Hotkey doesn't trigger recording

- Some apps grab the Right Alt key — try Left Alt or F12 from Settings
- On EU keyboard layouts, Right Alt = AltGr → use a different hotkey
- Run Bolo as Administrator if your target app runs elevated (e.g., Task Manager)

### "Could not understand audio" repeatedly

- Check your default microphone in Windows Sound settings
- In Bolo's dashboard, the volume bar should react when you speak
- If silent, click the tray icon → "Reconnect microphone"
- Plugged in earphones or a headset? Bolo switches to the new Windows default
  mic within ~2 seconds and shows "Now listening on: …"
- The dashboard shows the last recording's mic level; if it says "quiet",
  raise the mic volume in Windows Sound settings → Input

### Hinglish gives weird output

- Settings → Speech → Hinglish Model: **Prime** is the most accurate (needs a
  6 GB+ NVIDIA GPU for speed), **Apex** is faster, **Swift** is for CPU-only PCs
- Add names and terms you use to Settings → Words → Vocabulary
- For pure Hindi, pick "Hindi (Devanagari)" instead

### App doesn't appear after launch

- Check the system tray (bottom-right, maybe under the ^ arrow) for the Bolo icon
- Start Bolo again from the Start menu — it brings the running window forward
- Or click the tray icon → Open Bolo

### Logs and settings location

| Item     | Path                                       |
|----------|--------------------------------------------|
| Logs     | `%APPDATA%\Bolo\logs\Bolo.log`             |
| Settings | `%APPDATA%\Bolo\settings.json`             |
| History  | `%APPDATA%\Bolo\history.json`              |
| Models   | `%APPDATA%\Bolo\models\`                   |

Open a folder by pressing `Win+R`, typing the path, and pressing Enter.

## Uninstall

Windows Settings → Apps → Installed apps → **Bolo** → Uninstall. The
uninstaller closes Bolo, removes the app and its startup entry, and asks
whether to also delete your settings, history and downloaded models
(`%APPDATA%\Bolo`).

Portable version: quit Bolo from the tray, delete the folder, and optionally
`%APPDATA%\Bolo`.

## Privacy

- **Google Speech engine**: Audio is sent to Google's servers for transcription.
- **Whisper / Zero-STT engine**: Everything runs on your machine. No audio leaves your device.
- **History**: Stored locally in `%APPDATA%\Bolo\history.json`. Never uploaded.
- **Microphone**: Bolo keeps a short rolling buffer (half a second) so your first word isn't cut off, but only transcribes while you hold the activation key.
- **AI rewrite** (optional, per app): only talks to LM Studio / Ollama on your own PC; cloud models are refused.

## Need help?

- Report bugs / request features: https://github.com/ssdevstudio/bolo-voice-to-text/issues
