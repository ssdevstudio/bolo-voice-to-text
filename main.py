import sys
import os
import threading
import time
import traceback
import atexit
import argparse
import logging
from typing import Any, Callable, Optional

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

from src import config
from src.audio_engine import AudioEngine
from src.injector import TextInjector
from src.hotkey_monitor import HotkeyMonitor
from src.tray_icon import TrayIcon
from src.gui import start_gui
from src.utils import setup_logging, purge_old_history
from src import hinglish_models, history, modes, text_output
from src.ai_rewrite import REWRITER
from src.meetings import MeetingRecorder
from src.i18n import tr
from src.overlay import RecordingOverlay
from src.onboarding import maybe_show as maybe_show_onboarding
from src.focus_guard import is_password_focused

# ─── Structured Logging Setup ───────────────────────────────────────────────
_logger: Optional[logging.Logger] = None  # Set in __main__ after config is loaded

# ─── Single Instance Lock ───────────────────────────────────────────────────
global_args: Optional[argparse.Namespace] = None  # CLI arguments, set in __main__
_LOCK_FILE = config._get_lock_path()  # APPDATA when frozen, project root in dev

def _cleanup_temp_files() -> None:
    """Clean up temporary files on exit."""
    if os.path.exists(_LOCK_FILE):
        try:
            os.remove(_LOCK_FILE)
            print(f"[Cleanup] Removed {_LOCK_FILE}")
        except Exception as e:
            print(f"[Cleanup] Could not remove {_LOCK_FILE}: {e}")

# Register cleanup handler
atexit.register(_cleanup_temp_files)

_SHOW_REQUEST = os.path.join(os.path.dirname(_LOCK_FILE), ".bolo-show")


def _running_bolo_pid() -> int | None:
    """PID of another live Bolo, from the lock file (None if none)."""
    try:
        import psutil
        with open(_LOCK_FILE, "r") as f:
            pid = int(f.read().strip())
        if pid == os.getpid():
            return None
        proc = psutil.Process(pid)
        return pid if "bolo" in " ".join(proc.cmdline()).lower() else None
    except Exception:
        return None


def _hand_over_to_running_instance(minimized: bool) -> bool:
    """Like other Windows apps: launching Bolo again brings the running window
    forward instead of starting a second copy. Returns True if this process
    should exit. A copy that doesn't answer within 3 s is treated as hung and
    replaced (the old behaviour)."""
    if _running_bolo_pid() is None:
        return False
    if minimized:                       # auto-start while already running: nothing to do
        print("[SingleInstance] Already running; startup launch exits")
        return True
    try:
        with open(_SHOW_REQUEST, "w") as f:
            f.write(str(os.getpid()))
    except Exception:
        return False
    for _ in range(30):
        time.sleep(0.1)
        if not os.path.exists(_SHOW_REQUEST):
            print("[SingleInstance] Running copy brought to front")
            return True
    try:
        os.remove(_SHOW_REQUEST)
    except Exception:
        pass
    print("[SingleInstance] Running copy didn't answer; replacing it")
    return False


def _set_app_identity() -> None:
    """Own taskbar identity (grouping, pinned icon, notification name) instead of
    the generic Python/PyInstaller host."""
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Bolo.VoiceTyping")
        except Exception:
            pass


def _kill_existing_instances() -> None:
    """Kill prior Bolo instance via lock-file PID.

    Lock file is created in user data dir and stores the PID of the running
    instance. We trust the PID — no process-name scanning, which can match
    unrelated programs and is racy.
    """
    import psutil
    current_pid = os.getpid()

    if not os.path.exists(_LOCK_FILE):
        return
    try:
        with open(_LOCK_FILE, "r") as f:
            old_pid = int(f.read().strip())
    except Exception as e:
        print(f"[SingleInstance] Lock file read error: {e}")
        try:
            os.remove(_LOCK_FILE)
        except Exception:
            pass
        return

    if old_pid == current_pid:
        return

    try:
        proc = psutil.Process(old_pid)
        # Verify it's actually a Bolo process before killing — prevents
        # accidentally terminating an unrelated PID we don't own.
        cmdline = " ".join(proc.cmdline())
        if "Bolo" not in cmdline and "bolo" not in cmdline.lower():
            print(f"[SingleInstance] Stale lock (PID {old_pid} is not Bolo). Removing.")
        else:
            print(f"[SingleInstance] Stopping prior instance PID {old_pid}...")
            proc.terminate()
            try:
                proc.wait(timeout=4)
            except psutil.TimeoutExpired:
                proc.kill()
            time.sleep(0.3)
    except psutil.NoSuchProcess:
        pass
    except psutil.AccessDenied:
        print(f"[SingleInstance] Cannot terminate PID {old_pid}: access denied.")
    finally:
        try:
            os.remove(_LOCK_FILE)
        except Exception:
            pass

def _write_lock() -> None:
    """Write current PID to lock file."""
    with open(_LOCK_FILE, "w") as f:
        f.write(str(os.getpid()))

def _remove_lock() -> None:
    """Remove lock file on exit."""
    try:
        if os.path.exists(_LOCK_FILE):
            os.remove(_LOCK_FILE)
    except Exception:
        pass
# ────────────────────────────────────────────────────────────────────────────


class BoloApp:
    def __init__(self) -> None:
        self.current_language = config.DEFAULT_LANGUAGE
        self.audio_engine = AudioEngine()
        self.injector = TextInjector()
        self.gui = start_gui(self.on_settings_change, self.quit_app)
        # Handle --minimized flag (set by Bolo.lnk for startup)
        args = global_args  # Set by argparse in __main__
        if args.minimized:
            self.gui.withdraw()
            print("[Main] Starting minimized to system tray")
        self.tray = TrayIcon(self.quit_app, self.set_language)
        self.tray.volume_provider = self.audio_engine
        self.audio_engine.on_mic_changed = lambda name: self._schedule_gui(
            lambda: self.overlay.show("info", tr("Now listening on: {name}").format(name=name), hold_ms=3000))
        self.overlay = RecordingOverlay(self.gui, lambda: self.audio_engine.current_volume,
                                        lambda: self.monitor.hands_free)
        self.overlay.on_state = self.tray.set_status          # tooltip follows the pill
        self.tray.on_show_gui = lambda: self._schedule_gui(self.gui.show_window)
        self.tray.on_show_settings = lambda: self._schedule_gui(self._open_settings)
        self.tray.on_reconnect = self.audio_engine.reconnect_mic
        self.gui.on_hidden = self._on_window_hidden
        # Pass target_hwnd to stop_recording
        self.monitor = HotkeyMonitor(self.start_recording, self.stop_recording,
                                     on_cancel=self.cancel_recording,
                                     on_paste_last=self.paste_last,
                                     on_annotate=self.annotate)
        # What Paste Last (Ctrl+Alt+V) re-inserts — survives restarts via History.
        self._last_dictation: str | None = history.last_text()
        self.meetings = MeetingRecorder(self.audio_engine.transcribe_file)
        self.meetings.on_change = lambda: self._schedule_gui(self.gui.refresh_meetings)
        # Call apps (Zoom, Teams, Meet…) taking the mic → offer to record the meeting.
        from src.meeting_detect import MeetingDetector
        self.detector = MeetingDetector(self._call_started, self._call_ended)
        self._auto_meeting: str | None = None      # call key whose meeting we started
        self.gui.app = self  # GUI calls back for meetings / AI tests
        self.tray.on_meeting = self.toggle_meeting
        self.tray.meeting_active = lambda: self.meetings.is_recording
        self.api = None
        self._annotating = False
        self._annotate_overlay = None
        self._quitting = False
        self._bt_warned: set[str] = set()
        self._last_injected: tuple | None = None
        self._pending_hwnd = None
        self._processing_thread: threading.Thread | None = None

    def on_settings_change(self, key: str, value: Any) -> None:
        if key == 'language':
            self.set_language(value)
            if value == 'xx-HI' and config.TRANSCRIPTION_ENGINE == 'whisper':
                self._ensure_hinglish_model()
        elif key == 'hotkey':
            self.monitor.update_key(value)
            self.tray.refresh_tooltip()
        elif key == 'mouse_button':
            self.monitor.set_mouse_button(value)
            self._schedule_gui(self.gui.refresh_hotkey_hint)
        elif key == 'shortcut_mode':
            self.monitor.set_mode(value)
            self._schedule_gui(self.gui.refresh_hotkey_hint)
            self.tray.refresh_tooltip()
        elif key == 'paste_last':
            self.monitor.set_paste_last_enabled(bool(value))
        elif key == 'annotate':
            self.monitor.set_annotate_enabled(bool(value))
        elif key == 'double_tap':
            self.monitor.double_tap_lock = bool(value)
        elif key == 'mic':
            print(f"Microphone: {value or 'Windows default'}")
            threading.Thread(target=self.audio_engine.reconnect_mic, daemon=True).start()
        elif key == 'ai':
            REWRITER.reset()
            if value:
                threading.Thread(target=REWRITER.warm, daemon=True).start()
        elif key == 'api':
            self._set_api(bool(value))
        elif key == 'longpress':
            self.monitor.threshold = float(value)
            print(f"Long-press threshold: {int(value * 1000)}ms")
        elif key == 'engine':
            print(f"Engine changed to: {value}")
            # Invalidate cached models so they reload fresh on next transcription
            # with the new engine. Zero-STT is only relevant for Whisper engine,
            # so invalidate it unconditionally (it's lazy-loaded and cheap to skip).
            self.audio_engine.reload_whisper_model()
            self.audio_engine.reload_zero_stt_model()
            if value == 'whisper' and self.current_language == 'xx-HI':
                self._ensure_hinglish_model()
        elif key == 'model':
            print(f"Model changed to: {value}")
            self.audio_engine.reload_whisper_model()
        elif key == 'download_model':
            def _do_download():
                result = self.audio_engine.download_model_now(progress_cb=self.gui.on_download_progress)
                self._schedule_gui(lambda r=result: self._on_download_complete(r))
            threading.Thread(target=_do_download, daemon=True).start()
        elif key == 'hinglish_model':
            self.audio_engine.reload_hinglish_model()
            self._ensure_hinglish_model()
        elif key == 'download_hinglish':
            self._ensure_hinglish_model(force_ui=True)
        elif key == 'download_zero_stt':
            def _do_zero():
                result = self.audio_engine.download_zero_stt_now(progress_cb=self.gui.on_zero_stt_progress)
                self._schedule_gui(lambda r=result: self.gui.on_zero_stt_complete(r))
            threading.Thread(target=_do_zero, daemon=True).start()
        elif key == 'auto_energy':
            self.audio_engine.recognizer.dynamic_energy_threshold = value
        elif key == 'pre_roll':
            import collections
            self.audio_engine.pre_roll_buffer = collections.deque(
                maxlen=int(self.audio_engine.rate / self.audio_engine.chunk_size * value)
            )

    def _on_download_complete(self, success: bool) -> None:
        """Called from GUI thread when download completes."""
        if hasattr(self.gui, '_is_downloading'):
            self.gui._is_downloading = False
        self.gui.refresh_download_button()
        if success:
            self.gui.status_lbl.configure(text="Model downloaded successfully!", text_color=config.SUCCESS_COLOR)
            self.gui.after(3000, lambda: self.gui.status_lbl.configure(text="Ready to transcribe", text_color=config.TEXT_PRIMARY))
        else:
            self.gui.status_lbl.configure(text="Model download failed", text_color=config.ERROR_COLOR)
            self.gui.after(3000, lambda: self.gui.status_lbl.configure(text="Ready to transcribe", text_color=config.TEXT_PRIMARY))

    def set_language(self, lang_code: str) -> None:
        print(f"Language changed to: {lang_code}")
        self.current_language = lang_code
        self.gui.update_ui_language(lang_code)
        self.tray.update_language_state(lang_code)

    def start_recording(self, target_hwnd: Optional[int] = None) -> None:
        if self.audio_engine.is_recording:
            return
        # Capture target HWND once at KEY_DOWN (most accurate moment)
        hwnd = target_hwnd
        if not hwnd:
            try:
                import ctypes
                hwnd = ctypes.windll.user32.GetForegroundWindow()
            except Exception:
                pass
        if self._annotating:
            return
        if config.BLOCK_PASSWORD_FIELDS and is_password_focused():
            print("[Guard] Password field has focus — not recording")
            self.monitor.notify_recording_stopped()
            self._schedule_gui(lambda: self.overlay.show(
                "info", "Password field — Bolo doesn't listen here", hold_ms=2200))
            return
        print(f"Target window: {hwnd}")
        text_output.set_app_vocabulary(modes.vocabulary_for_window(hwnd))
        print("Recording started...")
        self.audio_engine._preview_lang = self.current_language
        self.audio_engine.start_recording()
        if not self.audio_engine.is_recording:
            # Mic failed to open — keep a toggled shortcut from thinking it's on.
            self.monitor.notify_recording_stopped()
            self._schedule_gui(lambda: self.overlay.show(
                "error", "Microphone not available — check Settings → Audio", hold_ms=3500))
            return
        self._prewarm_ai_for(hwnd)
        if config.BEEP_ON_START:
            threading.Thread(target=self.injector.play_beep, args=(1000, 100), daemon=True).start()
        self._schedule_gui(lambda: self.gui.set_listening_state("listening"))
        self._schedule_gui(lambda: self.overlay.show("locked" if self.monitor.hands_free else "listening"))
        self._schedule_gui(lambda: self.tray.set_icon_state(recording=True))
        # Store hwnd for _process_and_inject thread (captured once, no race)
        self._pending_hwnd = hwnd
        if config.LIVE_PREVIEW and config.TRANSCRIPTION_ENGINE == 'whisper':
            threading.Thread(target=self._live_preview_loop, daemon=True).start()

    # Speech below this reaches the model mostly as mic hiss even after boosting.
    QUIET_MIC_DB = -45.0

    def _mic_note(self) -> str:
        lv = getattr(self.audio_engine, "last_input_level", {}) or {}
        db = lv.get("speech_db")
        if db is None:
            return ""
        word = "quiet" if db < self.QUIET_MIC_DB else ("good" if db < -6 else "too loud")
        if getattr(self.audio_engine, "mic_call_quality", False):
            word = "call quality (Bluetooth)"
        name = (getattr(self.audio_engine, "current_mic", "") or "").strip()
        return f" · mic {word} ({db:.0f} dB{', ' + name if name else ''})"

    def _bluetooth_hint_due(self) -> bool:
        """Once per mic per session: a Bluetooth headset mic is in call quality."""
        mic = getattr(self.audio_engine, "current_mic", "")
        if not getattr(self.audio_engine, "mic_call_quality", False) or mic in self._bt_warned:
            return False
        self._bt_warned.add(mic)
        return True

    def _mic_too_quiet(self, force: bool = False) -> bool:
        """True (at most every 10 min, unless force) when the last recording was very quiet."""
        lv = getattr(self.audio_engine, "last_input_level", {}) or {}
        if lv.get("speech_db", 0.0) >= self.QUIET_MIC_DB:
            return False
        now = time.time()
        if not force and now - getattr(self, "_quiet_warned_at", 0.0) < 600:
            return False
        self._quiet_warned_at = now
        return True

    def _prewarm_ai_for(self, hwnd: Optional[int]) -> None:
        """Start loading the local LLM while the user is still talking, if this
        app's Output Mode will use it (the model unloads after ~10 idle minutes)."""
        if not config.AI_ENABLED:
            return
        now = time.time()
        if now - getattr(self, "_ai_warmed_at", 0.0) < 300:
            return

        def run():
            try:
                exe, title = modes.app_for_window(hwnd)
                if modes.mode_for(exe, title).ai:
                    self._ai_warmed_at = now
                    REWRITER.warm()
            except Exception as e:
                print(f"[AI] prewarm skipped: {e}")
        threading.Thread(target=run, daemon=True).start()

    def _live_preview_loop(self) -> None:
        """Show the words so far while you speak (Hex writes while you talk)."""
        time.sleep(1.0)
        while self.audio_engine.is_recording and not self._quitting:
            t0 = time.time()
            text = self.audio_engine.preview_snapshot()
            if text and self.audio_engine.is_recording:
                self._schedule_gui(lambda t=text: self.overlay.set_text(t))
                self._schedule_gui(lambda t=text: self.gui.set_live_text(t))
            time.sleep(max(0.4, 1.2 - (time.time() - t0)))

    def stop_recording(self, target_hwnd: Optional[int] = None) -> None:
        if not self.audio_engine.is_recording:
            return
        hwnd = self._pending_hwnd
        self._pending_hwnd = None
        print(f"Recording stopped. Processing for window {hwnd}...")
        self._schedule_gui(lambda: self.gui.set_listening_state("processing"))
        self._schedule_gui(lambda: self.overlay.show("processing"))
        self._schedule_gui(lambda: self.tray.set_icon_state(recording=False))
        t = threading.Thread(target=self._process_and_inject, args=(hwnd,))
        t.daemon = True
        self._processing_thread = t
        t.start()

    def _process_and_inject(self, hwnd: Optional[int]) -> None:
        try:
            self.monitor.notify_recording_stopped()
            text_output.set_app_vocabulary(modes.vocabulary_for_window(hwnd))
            try:
                raw = self.audio_engine.stop_recording(language=self.current_language)
            finally:
                text_output.set_app_vocabulary(None)   # files/meetings use only the global list
            if raw and config.VOICE_UNDO and text_output.is_undo_command(raw):
                self._undo_last_dictation(hwnd)
                return
            if raw:
                exe, _title = modes.app_for_window(hwnd)
                mode = modes.mode_for(exe, _title)
                if config.AI_ENABLED and mode.ai:
                    self._schedule_gui(lambda: self.overlay.show("rewriting"))
                out = modes.process(raw, hwnd)
                text = out.text
            else:
                text = ""
            self._schedule_gui(lambda: self.gui.set_listening_state("idle"))
            if text:
                print(f"Transcription: {text}  [mode={out.mode} app={out.app} steps={out.steps} ai={out.ai}]")
                if config.BLOCK_PASSWORD_FIELDS and is_password_focused():
                    # Focus moved into a password box while we were transcribing.
                    print("[Guard] Password field has focus — not pasting")
                    self._last_dictation = text
                    self._schedule_gui(lambda: self.overlay.show(
                        "info", "Not pasted into a password field — Ctrl+Alt+V pastes it", hold_ms=3000))
                    history.add_entry(text, self.audio_engine.last_raw_text or raw, self.current_language,
                                      app=out.app, mode=out.mode, steps=out.steps)
                    return
                self.injector.inject(text, target_hwnd=hwnd)
                self._last_dictation = text
                self._last_injected = (text, hwnd, time.time())
                engine = self.audio_engine.last_engine or config.TRANSCRIPTION_ENGINE
                info = f"{out.mode} mode · {engine} · AI: {out.ai}{self._mic_note()}"
                self._schedule_gui(lambda i=info: self.gui.set_last_info(i))
                n = len(text.split())
                if self._bluetooth_hint_due():
                    self._schedule_gui(lambda: self.overlay.show(
                        "info", "Bluetooth mic = call quality. Wired earphones or the laptop mic "
                                "are more accurate", hold_ms=5000))
                elif self._mic_too_quiet():
                    self._schedule_gui(lambda: self.overlay.show(
                        "info", "Mic is very quiet — raise its volume in Windows Sound settings",
                        hold_ms=4000))
                else:
                    self._schedule_gui(lambda n=n: self.overlay.show(
                        "done", tr("1 word") if n == 1 else tr("{n} words").format(n=n), hold_ms=1200))
                history.add_entry(text, self.audio_engine.last_raw_text or raw, self.current_language,
                                  app=out.app, engine=engine, mode=out.mode, steps=out.steps,
                                  seconds=self.audio_engine.last_audio_seconds)
                self._schedule_gui(self.gui.refresh_history_if_visible)
                if config.BEEP_ON_END:
                    self.injector.play_beep(1200, 100)
            else:
                self._schedule_gui(lambda: self.tray.set_icon_state(recording=False))
                msg = ("Mic is very quiet — raise its volume in Windows Sound settings"
                       if self._mic_too_quiet(force=True) else "No speech heard")
                self._schedule_gui(lambda m=msg: self.overlay.show("info", m, hold_ms=2500))
        except Exception as e:
            # CRITICAL: Log full traceback for debugging
            print(f"[ERROR] Processing error: {e}")
            traceback.print_exc()
            self._schedule_gui(lambda: self.gui.set_listening_state("idle"))
            self._schedule_gui(lambda: self.tray.set_icon_state(recording=False))
            self._schedule_gui(lambda: self.overlay.show("error", "Couldn't transcribe — see logs",
                                                         hold_ms=3000))

    UNDO_WINDOW_S = 600
    def _undo_last_dictation(self, hwnd: Optional[int]) -> None:
        """'Scratch that' / 'ye hata do': take back the last dictation, if it went
        into this same window in the last 10 minutes."""
        self._schedule_gui(lambda: self.gui.set_listening_state("idle"))
        self._schedule_gui(lambda: self.tray.set_icon_state(recording=False))
        last = getattr(self, "_last_injected", None)
        if not last or last[1] != hwnd or time.time() - last[2] > self.UNDO_WINDOW_S:
            print("[Undo] Nothing to remove in this window")
            self._schedule_gui(lambda: self.overlay.show("info", "Nothing to remove here", hold_ms=1800))
            return
        text = last[0]
        print(f"[Undo] Removing last dictation ({len(text)} chars)")
        self.injector.remove(text, target_hwnd=hwnd)
        self._last_injected = None
        history.remove_last(text)
        self._schedule_gui(self.gui.refresh_history_if_visible)
        self._schedule_gui(lambda: self.overlay.show("done", "Removed last dictation", hold_ms=1500))

    def cancel_recording(self, target_hwnd: Optional[int] = None) -> None:
        """Toggle-mode Esc: stop recording and discard the audio."""
        self.monitor.notify_recording_stopped()
        if not self.audio_engine.is_recording:
            return
        print("Recording cancelled.")
        self._pending_hwnd = None
        self.audio_engine.cancel_recording()
        self._schedule_gui(lambda: self.gui.set_listening_state("idle"))
        self._schedule_gui(lambda: self.overlay.show("info", "Cancelled", hold_ms=900))
        self._schedule_gui(lambda: self.tray.set_icon_state(recording=False))
        if config.BEEP_ON_END:
            self.injector.play_beep(600, 120)

    def paste_last(self) -> None:
        """Ctrl+Alt+V: paste the last dictation again at the cursor (Hex idea)."""
        text = self._last_dictation or history.last_text()
        if not text:
            print("[PasteLast] Nothing dictated yet.")
            return
        # Wait for the user to let go of Ctrl/Alt, otherwise our Ctrl+V
        # arrives as Ctrl+Alt+V and the target app ignores it.
        try:
            import keyboard
            deadline = time.time() + 1.5
            while time.time() < deadline and any(
                    keyboard.is_pressed(k) for k in ("ctrl", "alt", "shift")):
                time.sleep(0.02)
        except Exception:
            pass
        print("[PasteLast] Re-inserting last dictation")
        self.injector.inject(text, target_hwnd=None)

    # ── Annotate (Ctrl+Alt+A) ──────────────────────────────────────────────
    def annotate(self) -> None:
        if self._annotate_overlay is not None:
            self._schedule_gui(self._annotate_overlay.finish)  # second press = save
            return
        if self.audio_engine.is_recording or self._annotating:
            return
        self._annotating = True
        self._schedule_gui(self._open_annotate)

    def _open_annotate(self) -> None:
        from src.annotate import AnnotateOverlay
        try:
            self._annotate_overlay = AnnotateOverlay(self.gui, self._annotate_done)
        except Exception as e:
            print(f"[Annotate] Could not open: {e}")
            self._annotating = False
            return
        self.audio_engine._preview_lang = self.current_language
        self.audio_engine.start_recording()
        if config.BEEP_ON_START:
            threading.Thread(target=self.injector.play_beep, args=(1000, 100), daemon=True).start()

    def _annotate_done(self, img: Any) -> None:
        self._annotate_overlay = None
        if img is None:
            self.audio_engine.cancel_recording()
            self._annotating = False
            print("[Annotate] Cancelled")
            return

        def finish() -> None:
            from src.annotate import copy_image_to_clipboard, save_annotation
            try:
                raw = self.audio_engine.stop_recording(language=self.current_language) \
                    if self.audio_engine.is_recording else ""
                note = modes.process(raw, None).text if raw else ""
                path = save_annotation(img, note)
                copied = copy_image_to_clipboard(img)
                history.add_entry(note or "(annotation without speech)", raw, self.current_language,
                                  app="annotate", mode="Annotate", engine=config.TRANSCRIPTION_ENGINE)
                msg = "Annotation saved" + (" · image copied" if copied else "")
                print(f"[Annotate] {msg}: {path}")
                self._schedule_gui(lambda: self.overlay.show("info", msg, hold_ms=2500))
                self._schedule_gui(self.gui.refresh_history_if_visible)
                if config.BEEP_ON_END:
                    self.injector.play_beep(1200, 100)
            except Exception as e:
                print(f"[Annotate] Failed: {e}")
                traceback.print_exc()
            finally:
                self._annotating = False
        threading.Thread(target=finish, daemon=True).start()

    # ── Meetings ───────────────────────────────────────────────────────────
    def toggle_meeting(self) -> dict:
        return self.api_meeting("stop" if self.meetings.is_recording else "start")

    def api_meeting(self, action: str) -> dict:
        if action == "start":
            try:
                mid = self.meetings.start(language=self.current_language)
            except Exception as e:
                return {"ok": False, "error": f"Meeting recording unavailable: {e}"}
            self._schedule_gui(lambda: self.tray.set_icon_state(recording=True))
            return {"ok": True, "meeting_id": mid}
        self._auto_meeting = None
        mid = self.meetings.stop()
        self._schedule_gui(lambda: self.tray.set_icon_state(recording=False))
        return {"ok": mid is not None, "meeting_id": mid}

    # ── Meeting detection ─────────────────────────────────────────────────
    def _call_started(self, key: str, name: str) -> None:
        """A call app has been using the mic for a few seconds (detector thread)."""
        if self.meetings.is_recording or self._quitting:
            return
        if config.MEETING_DETECT == "auto":
            self._record_detected(key, name)
            return

        def ask() -> None:
            from src.meeting_prompt import MeetingPrompt
            if getattr(self, "_meeting_prompt", None) is None:
                self._meeting_prompt = MeetingPrompt(self.gui)
            self._meeting_prompt.show(name, lambda: threading.Thread(
                target=self._record_detected, args=(key, name), daemon=True).start(),
                lambda: self._never_detect(key, name))
        self._schedule_gui(ask)

    def _record_detected(self, key: str, name: str) -> None:
        if self.meetings.is_recording:
            return
        res = self.api_meeting("start")
        if res.get("ok"):
            self._auto_meeting = key
            self._schedule_gui(lambda: self.overlay.show(
                "info", tr("Recording the meeting in {name} — it stops when the call ends").format(name=name),
                hold_ms=4000))
        else:
            self._schedule_gui(lambda: self.overlay.show("error", res.get("error", "Couldn't record"), hold_ms=4000))

    def _never_detect(self, key: str, name: str) -> None:
        apps = list(config.MEETING_IGNORED_APPS)
        if key not in apps:
            config.save_setting("MEETING_IGNORED_APPS", apps + [key])
        print(f"[MeetingDetect] Won't ask again for {name}")

    def _call_ended(self, key: str) -> None:
        prompt = getattr(self, "_meeting_prompt", None)
        if prompt is not None:
            self._schedule_gui(prompt.hide)
        if self._auto_meeting == key and self.meetings.is_recording:
            self._auto_meeting = None
            self.api_meeting("stop")
            self._schedule_gui(lambda: self.overlay.show("info", "Call ended — transcribing the meeting",
                                                         hold_ms=3000))

    # ── Local API callbacks ────────────────────────────────────────────────
    def api_status(self) -> dict:
        return {"app": config.APP_NAME, "version": config.VERSION,
                "recording": self.audio_engine.is_recording,
                "meeting_recording": self.meetings.is_recording,
                "language": self.current_language, "engine": config.TRANSCRIPTION_ENGINE,
                "whisper_model": config.WHISPER_MODEL, "shortcut": config.ACTIVATION_KEY,
                "shortcut_mode": config.SHORTCUT_MODE, "ai_rewrite": config.AI_ENABLED,
                "ai_status": REWRITER.last_status}

    def api_dictation(self, action: str) -> dict:
        if action == "start" or (action == "toggle" and not self.audio_engine.is_recording):
            self.start_recording(None)
            if self.audio_engine.is_recording:
                self.monitor.notify_recording_started_externally()
            return {"ok": self.audio_engine.is_recording, "recording": self.audio_engine.is_recording}
        if action in ("stop", "toggle"):
            was = self.audio_engine.is_recording
            self.stop_recording(None)
            return {"ok": was, "recording": False}
        if action == "cancel":
            self.cancel_recording(None)
            return {"ok": True, "recording": False}
        return {"ok": False, "error": f"unknown action {action}"}

    def api_transcribe(self, path: str, language: Optional[str]) -> dict:
        t0 = time.time()
        text, segments = self.audio_engine.transcribe_file(
            path, language or self.current_language, with_segments=True)
        return {"text": text, "segments": segments, "seconds": round(time.time() - t0, 2),
                "model": config.WHISPER_MODEL}

    def _set_api(self, on: bool) -> None:
        if on and self.api is None:
            try:
                from src.local_api import LocalAPI
                self.api = LocalAPI(self, config.API_PORT)
                self.api.start()
            except OSError as e:
                print(f"[API] Could not start on port {config.API_PORT}: {e}")
                self.api = None
        elif not on and self.api is not None:
            self.api.stop()
            self.api = None
            print("[API] Stopped")

    def _check_updates(self) -> None:
        def run() -> None:
            from src.updates import check
            res = check()
            if res:
                self._schedule_gui(lambda: self.gui.show_update_banner(*res))
                self.tray.notify(f"{config.APP_NAME} {res[0]} is available",
                                 "Open Bolo and click the banner to install it.")
        threading.Thread(target=run, daemon=True).start()

    def _schedule_gui(self, callback: Callable[[], None]) -> None:
        """Thread-safe GUI callback scheduler with error handling."""
        try:
            # Only schedule the callback if GUI is still active
            if self.gui and hasattr(self.gui, 'winfo_exists') and self.gui.winfo_exists():
                # Wrap callback to catch exceptions in the callback itself
                def safe_callback():
                    try:
                        callback()
                    except Exception as e:
                        print(f"[GUI] Callback error: {e}")
                        traceback.print_exc()
                self.gui.after(0, safe_callback)
            else:
                print("[GUI] Warning: GUI not available for callback")
        except Exception as e:
            print(f"[GUI] Error scheduling callback: {e}")

    def run(self) -> None:
        print(f"{config.APP_NAME} starting...")
        self.monitor.start()
        if config.API_ENABLED:
            self._set_api(True)
        if config.AI_ENABLED and modes.modes_using_ai():
            # Only if a server is already up — otherwise it starts on the first rewrite.
            threading.Thread(target=REWRITER.warm, kwargs={"start": False}, daemon=True).start()
        if config.CHECK_UPDATES and not config.IS_PACKAGED:   # the Store updates packaged installs
            self.gui.after(5000, self._check_updates)
        self.gui.after(8000, lambda: threading.Thread(target=self.meetings.resume_pending, daemon=True).start())
        self.detector.start()
        tray_t = threading.Thread(target=self.tray.run, daemon=True)
        tray_t.start()
        self.gui.after(700, self._poll_show_request)
        # First-launch onboarding wizard (skipped on subsequent runs)
        try:
            self.gui.after(300, lambda: maybe_show_onboarding(self.gui, self.audio_engine))
        except Exception as e:
            print(f"[Main] Onboarding launch failed: {e}")
        # Background prewarm: silently load local model so first transcription is instant
        try:
            self.gui.after(1000, self._prewarm_model)
        except Exception as e:
            print(f"[Main] Prewarm schedule failed: {e}")
        # Periodic audio-engine health check — restarts the bg listener if it
        # died silently (e.g. device unplugged). check_health() was defined
        # but never wired in; without this, a dead listener leaves recordings
        # silent with no auto-recovery.
        try:
            self.gui.after(10000, self._health_tick)
        except Exception as e:
            print(f"[Main] Health tick schedule failed: {e}")
        try:
            self.gui.mainloop()
        except KeyboardInterrupt:
            print("Interrupted by user.")
        finally:
            if not self._quitting:
                self.quit_app()

    # ── Window / single instance ──────────────────────────────────────────
    def _open_settings(self) -> None:
        self.gui.show_window()
        self.gui.show_settings()

    def _on_window_hidden(self) -> None:
        """Closing the window keeps Bolo in the tray — say so the first time."""
        if not config.TRAY_HINT_SHOWN:
            config.save_setting("TRAY_HINT_SHOWN", True)
            self.tray.notify(f"{config.APP_NAME} is still running",
                             f"It keeps listening for {config.ACTIVATION_KEY.upper()} from the tray. "
                             "Right-click the tray icon to quit.")

    def _poll_show_request(self) -> None:
        """Another launch (Start menu, desktop icon) asked this instance to come forward."""
        try:
            if os.path.exists(_SHOW_REQUEST):
                os.remove(_SHOW_REQUEST)
                print("[SingleInstance] Show request from a second launch")
                self.gui.show_window()
        except Exception as e:
            print(f"[SingleInstance] show request failed: {e}")
        if not self._quitting:
            self.gui.after(700, self._poll_show_request)

    def quit_app(self) -> None:
        if self._quitting:
            return
        self._quitting = True
        try:
            self.detector.stop()
        except Exception:
            pass
        try:
            from src.ai_server import SERVER
            SERVER.stop()                       # only a server Bolo itself started
        except Exception:
            pass
        try:
            self.gui.save_geometry()
        except Exception:
            pass
        print(f"{config.APP_NAME} shutting down...")
        try:
            if self.meetings.is_recording:
                self.meetings.stop()  # keep the audio; transcribe on next look
        except Exception as e:
            print(f"Meeting shutdown error: {e}")
        try:
            self._set_api(False)
        except Exception:
            pass
        try:
            self.monitor.stop()
        except Exception as e:
            print(f"Monitor shutdown error: {e}")
        try:
            # Signal audio engine to stop background listener and kill stream
            self.audio_engine._stop_engine_event.set()  # Signal bg listener to stop

            # Wait for background listener thread to finish (with timeout)
            if self.audio_engine._bg_listener_thread and self.audio_engine._bg_listener_thread.is_alive():
                self.audio_engine._bg_listener_thread.join(timeout=2.0)
                if self.audio_engine._bg_listener_thread.is_alive():
                    print("[Audio] Background listener thread did not stop gracefully")

            # Now kill the stream
            self.audio_engine.kill_stream()
        except Exception as e:
            print(f"Audio shutdown error: {e}")
        try:
            if self.tray.icon:
                self.tray.icon.stop()
        except Exception as e:
            print(f"Tray shutdown error: {e}")
        try:
            self.gui.after(0, self.gui.quit)
        except Exception as e:
            print(f"GUI shutdown error: {e}")
        # Wait for any in-flight transcription/injection thread to finish
        # so it doesn't access freed resources during shutdown.
        if self._processing_thread and self._processing_thread.is_alive():
            self._processing_thread.join(timeout=5.0)
            if self._processing_thread.is_alive():
                print("[Main] Transcription thread still alive after 5s shutdown timeout")
        if getattr(self, "_restart", False):
            self._spawn_new_instance()
        sys.exit(0)

    def restart_app(self) -> None:
        """Quit and start again (theme / language / restored settings)."""
        self._restart = True
        threading.Thread(target=self.quit_app, daemon=True).start()

    @staticmethod
    def _spawn_new_instance() -> None:
        import subprocess
        if getattr(sys, "frozen", False):
            cmd = [sys.executable]
        else:
            cmd = [sys.executable, os.path.abspath(sys.argv[0])]
        try:
            _remove_lock()
            subprocess.Popen(cmd, cwd=os.path.dirname(cmd[-1]), close_fds=True,
                             creationflags=getattr(subprocess, "DETACHED_PROCESS", 0)
                             | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0))
            print("[Main] Restarting Bolo")
        except Exception as e:
            print(f"[Main] Restart failed: {e}")

    def show_window(self) -> None:
        self.gui.show_window()

    def _ensure_hinglish_model(self, force_ui: bool = False) -> None:
        """Download (if needed) and load the selected Hinglish model in the background."""
        key = self.audio_engine.preferred_hinglish_key()
        if key not in hinglish_models.MODELS:
            return
        if hinglish_models.is_downloaded(key):
            threading.Thread(target=self.audio_engine._get_hinglish_model, daemon=True).start()
            self._schedule_gui(lambda: self.gui.on_hinglish_complete(True))
            return

        def progress(mb, status):
            self._schedule_gui(lambda: self.gui.on_hinglish_progress(mb, status))

        def done(ok):
            if ok:
                m = hinglish_models.MODELS.get(key)
                self.tray.notify("Hinglish model ready",
                                 f"{m.label.split(' —')[0] if m else key} is installed. "
                                 "Dictation now uses it.")
                try:
                    self.audio_engine._get_hinglish_model()   # swaps to the new model
                except Exception as e:
                    print(f"[Hinglish] load failed: {e}")
                    ok = False
            self._schedule_gui(lambda: self.gui.on_hinglish_complete(ok))

        print(f"[Hinglish] Downloading {key} model in the background...")
        hinglish_models.download_in_background(key, progress, done)

    def _prewarm_model(self) -> None:
        """Prewarm local model in background (downloaded models only)."""
        import threading
        def _warm():
            if self._quitting:
                return
            engine = config.TRANSCRIPTION_ENGINE
            is_hinglish = self.current_language == 'xx-HI'

            if engine != 'whisper' and engine != 'google':
                return

            # For Hinglish: prewarm the dedicated Hinglish model (downloading it
            # first if needed); Zero-STT / Whisper are the fallbacks meanwhile.
            if is_hinglish:
                if engine == 'whisper':
                    from src.audio_engine import is_zero_stt_downloaded, is_whisper_model_downloaded
                    key = self.audio_engine.hinglish_key()
                    if key in hinglish_models.MODELS and hinglish_models.is_downloaded(key):
                        print(f"[Prewarm] Background: load Hinglish {key}...")
                        self.audio_engine._get_hinglish_model()
                        if self.audio_engine.preferred_hinglish_key() != key:
                            self._ensure_hinglish_model()   # fetch the better model
                    elif key in hinglish_models.MODELS:
                        self._ensure_hinglish_model()
                        if is_zero_stt_downloaded():
                            self.audio_engine._get_zero_stt_model()
                    elif is_zero_stt_downloaded():
                        print("[Prewarm] Background: load zero-stt...")
                        self.audio_engine._get_zero_stt_model()
                    elif is_whisper_model_downloaded(config.WHISPER_MODEL):
                        print("[Prewarm] Background: load Whisper...")
                        self.audio_engine._get_whisper_model()
                    else:
                        print("[Prewarm] No local model found, skipping.")
                        return
                    print("[Prewarm] Model ready.")
            elif engine == 'whisper':
                from src.audio_engine import is_whisper_model_downloaded
                if is_whisper_model_downloaded(config.WHISPER_MODEL):
                    print("[Prewarm] Background: load Whisper...")
                    self.audio_engine._get_whisper_model()
                else:
                    print("[Prewarm] No local Whisper model, skipping.")

        threading.Thread(target=_warm, daemon=True).start()

    def _health_tick(self) -> None:
        """Periodic audio-engine liveness check, self-rescheduling every 10s.

        Restarts the background listener if it died silently. Stops rescheduling
        once the app is quitting.
        """
        if self._quitting:
            return
        try:
            self.audio_engine.check_health()
        except Exception as e:
            print(f"[Main] Health tick error: {e}")
        # Reschedule only while still running (self.gui.after would otherwise
        # keep a dangling timer after the window is destroyed).
        if not self._quitting:
            try:
                self.gui.after(10000, self._health_tick)
            except Exception:
                pass


def _show_crash_dialog(err: Exception) -> None:
    """Plain-language error instead of a raw traceback window."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        logs = os.path.join(config._get_user_data_dir(), "logs")
        msg = (f"Bolo ran into a problem and has to close.\n\n{type(err).__name__}: {err}\n\n"
               f"The details are in the log file. Open the logs folder now?")
        MB_YESNO, MB_ICONERROR, IDYES = 0x4, 0x10, 6
        if ctypes.windll.user32.MessageBoxW(None, msg, "Bolo", MB_YESNO | MB_ICONERROR) == IDYES:
            os.startfile(logs)
    except Exception:
        pass


if __name__ == "__main__":
    # ─── CLI Argument Parsing ──────────────────────────────────────────────
    parser = argparse.ArgumentParser(
        prog="Bolo",
        description="Voice-to-text desktop application with hotkey activation",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python main.py                Start Bolo normally
  python main.py --minimized    Start minimized to system tray
  python main.py --help         Show this help message
        """
    )
    parser.add_argument(
        "--minimized", "-m",
        action="store_true",
        help="Start minimized to system tray (useful for auto-startup)"
    )
    parser.add_argument(
        "--version", "-v",
        action="version",
        version=f"%(prog)s {config.VERSION}"
    )
    global_args = parser.parse_args()

    # ─── Initialize Structured Logging ─────────────────────────────────────
    _set_app_identity()
    _logger = setup_logging(config.APP_NAME)
    _logger.info(f"{config.APP_NAME} v{config.VERSION} starting...")

    if _hand_over_to_running_instance(minimized=global_args.minimized):
        sys.exit(0)
    _kill_existing_instances()  # Purana (hung) band karo
    _write_lock()               # Apna PID likho
    try:
        from src.ai_server import SERVER
        SERVER.cleanup_orphan()             # AI server left running by a crashed session
    except Exception:
        pass
    # Trim history entries older than 7 days (function existed but was never
    # wired in at startup — history.json grew unbounded despite MAX_HISTORY
    # only capping per-session appends).
    try:
        purge_old_history(config.HISTORY_RETENTION_DAYS)
    except Exception as e:
        _logger.warning(f"History purge skipped: {e}")

    def _reencrypt() -> None:
        # History/meetings saved before encryption existed (or with it switched
        # off) are rewritten in the current format.
        try:
            from src import history as _h
            n = _h.reencrypt()
            if n:
                print(f"[Privacy] {'Encrypted' if config.ENCRYPT_HISTORY else 'Decrypted'} {n} file(s)")
        except Exception as e:
            print(f"[Privacy] re-encrypt skipped: {e}")
    threading.Thread(target=_reencrypt, daemon=True, name="reencrypt").start()
    # Keep "Run on Startup" pointing at this copy (it may have moved, e.g. from
    # a portable folder into the installed location).
    if getattr(sys, "frozen", False) and config.RUN_ON_STARTUP:
        try:
            from src.utils import set_run_on_startup
            set_run_on_startup(config.APP_NAME, True)
        except Exception as e:
            _logger.warning(f"Startup entry refresh skipped: {e}")
    try:
        app = BoloApp()
        app.run()
    except Exception as e:
        _logger.critical(f"Unexpected crash: {e}", exc_info=True)
        _show_crash_dialog(e)
    finally:
        _remove_lock()          # Exit pe lock hataao
        _logger.info(f"{config.APP_NAME} shutdown complete")
