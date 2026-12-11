from __future__ import annotations

import threading
import time
from collections.abc import Callable

import keyboard

from . import config

type HotkeyCallback = Callable[[int | None], None]


class HotkeyMonitor:
    """
    Hotkey monitor for Bolo voice-to-text activation (behaviour modelled on Hex).

    Shortcut modes (config.SHORTCUT_MODE):
        - ``hold``:   hold the activation key LONG_PRESS_THRESHOLD seconds to
                      start, release to transcribe and paste. With
                      DOUBLE_TAP_LOCK, two quick taps lock recording hands-free;
                      the next tap finishes.
        - ``toggle``: tap the key to start, tap again to finish.

    While a toggled/locked recording runs, Esc cancels it — and Bolo swallows
    that Esc so the app in front never sees it.

    Chord guard: if another key joins the activation key before recording
    starts (Alt+Tab, Ctrl+C, Ctrl+Alt+V…), the press belongs to that shortcut
    and recording never starts. AltGr's phantom left-ctrl is ignored.

    Extra global shortcuts: Ctrl+Alt+V (Paste Last), Ctrl+Alt+A (Annotate).

    Thread Safety:
        - Uses threading.Lock for state protection
        - Callbacks run outside the lock; slow ones on their own threads, so
          the keyboard hook never stalls.

    Race Condition Fix (Phase 1):
        - HWND captured immediately on KEY_DOWN (not on timer callback)
        - HWND passed to callbacks for accurate text injection
    """
    def __init__(self, on_hold_start: HotkeyCallback, on_hold_end: HotkeyCallback,
                 on_cancel: HotkeyCallback | None = None,
                 on_paste_last: Callable[[], None] | None = None,
                 on_annotate: Callable[[], None] | None = None):
        self.on_hold_start = on_hold_start
        self.on_hold_end = on_hold_end
        self.on_cancel = on_cancel
        self.on_paste_last = on_paste_last
        self.on_annotate = on_annotate
        self.is_held: bool = False
        self.press_time: float = 0
        self.activation_key: str = config.ACTIVATION_KEY
        self.threshold: float = config.LONG_PRESS_THRESHOLD
        self.mode: str = config.SHORTCUT_MODE
        self.double_tap_lock: bool = config.DOUBLE_TAP_LOCK
        self.swallow_escape: bool = True
        self._lock = threading.Lock()
        self._already_triggered: bool = False
        self._chorded: bool = False
        self._toggled_on: bool = False   # toggle mode recording, or hold-mode lock
        self._locked_press: bool = False  # KEY_UP of the press that locked is ignored
        self._last_tap_up: float = 0.0
        self._timer: threading.Timer | None = None
        self._hook_id: int | None = None
        self._esc_hook: Callable[..., bool] | None = None
        self._hotkeys: dict[str, Callable[[], None]] = {}
        self._target_hwnd: int | None = None

    def start(self) -> None:
        self._hook_id = keyboard.hook(self._on_event)
        self.set_mouse_button(config.MOUSE_BUTTON)
        self.set_paste_last_enabled(config.PASTE_LAST_ENABLED)
        self.set_annotate_enabled(config.ANNOTATE_ENABLED)

    # ── Mouse side button (same behaviour as the activation key) ─────────
    def set_mouse_button(self, button: str) -> None:
        if getattr(self, "_mouse", None) is None:
            from .mouse_hook import MouseButtonHook
            self._mouse = MouseButtonHook(self.mouse_button)
        self._mouse.set_button(button)

    def mouse_button(self, pressed: bool) -> None:
        """Press/release of the chosen mouse side button."""
        from types import SimpleNamespace
        ev = SimpleNamespace(event_type=keyboard.KEY_DOWN if pressed else keyboard.KEY_UP,
                             name=self.activation_key)
        with self._lock:
            fire = self._on_toggle_event(ev) if self.mode == "toggle" else self._on_hold_event(ev)
        if fire and fire[0]:
            fire[0](fire[1])

    # ── Configuration ────────────────────────────────────────────────────
    def update_key(self, new_key: str) -> bool:
        # CRITICAL: Validate hotkey before accepting it
        if not new_key or new_key.lower() not in config.VALID_HOTKEYS:
            print(f"[Hotkey] Error: Invalid hotkey '{new_key}'")
            return False

        with self._lock:
            print(f"[Hotkey] Updating hotkey from '{self.activation_key}' to: {new_key}")
            self.activation_key = new_key
            self._reset_locked()
        return True

    def set_mode(self, mode: str) -> None:
        if mode not in ("hold", "toggle"):
            return
        with self._lock:
            was_on = self._toggled_on or self._already_triggered
            self.mode = mode
            hwnd = self._target_hwnd
            self._reset_locked()
        print(f"[Hotkey] Shortcut mode: {mode}")
        if was_on and self.on_cancel:
            self.on_cancel(hwnd)

    def _set_global(self, name: str, combo: str, cb: Callable[[], None] | None, enabled: bool) -> None:
        old = self._hotkeys.pop(name, None)
        if old is not None:
            try:
                keyboard.remove_hotkey(old)
            except Exception:
                pass
        if enabled and cb:
            def fire() -> None:
                threading.Thread(target=cb, daemon=True).start()
            try:
                self._hotkeys[name] = keyboard.add_hotkey(combo, fire, suppress=False)
                print(f"[Hotkey] {name} on {combo}")
            except Exception as e:
                print(f"[Hotkey] Could not register {name}: {e}")

    def set_paste_last_enabled(self, enabled: bool) -> None:
        self._set_global("Paste Last", config.PASTE_LAST_HOTKEY, self.on_paste_last, enabled)

    def set_annotate_enabled(self, enabled: bool) -> None:
        self._set_global("Annotate", config.ANNOTATE_HOTKEY, self.on_annotate, enabled)

    def _reset_locked(self) -> None:
        self.is_held = False
        self._already_triggered = False
        self._chorded = False
        self._toggled_on = False
        self._locked_press = False
        self._set_escape_block(False)
        if self._timer:
            try:
                self._timer.cancel()
            except Exception:
                pass
            self._timer = None

    # ── Esc swallow (only while a toggled/locked recording runs) ─────────
    def _set_escape_block(self, on: bool) -> None:
        if on and self._esc_hook is None and self.swallow_escape:
            def esc_handler(e: keyboard.KeyboardEvent) -> bool:
                if e.event_type == keyboard.KEY_DOWN:
                    threading.Thread(target=self._escape_pressed, daemon=True).start()
                return False  # swallow: the app in front never sees this Esc
            try:
                self._esc_hook = keyboard.hook_key("esc", esc_handler, suppress=True)
            except Exception as e:
                print(f"[Hotkey] Esc capture unavailable: {e}")
                self._esc_hook = None
        elif not on and self._esc_hook is not None:
            hook, self._esc_hook = self._esc_hook, None
            try:
                keyboard.unhook_key(hook)
            except Exception:
                pass

    def _escape_pressed(self) -> None:
        with self._lock:
            if not self._toggled_on:
                return
            hwnd = self._target_hwnd
            self._reset_locked()
        if self.on_cancel:
            self.on_cancel(hwnd)

    # ── Matching ─────────────────────────────────────────────────────────
    def _is_match(self, key_name: str | None) -> bool:
        """Match a key event against the configured activation key.

        Windows quirk: on many keyboard layouts (Indian InScript, EU layouts
        with AltGr), pressing the physical Right Alt key emits an 'alt gr'
        event, not 'right alt'. So 'right alt' must accept both. Users who
        rely on AltGr to type @/€ etc. should pick a different hotkey
        (Left Alt, F1-F12, etc.) instead.
        """
        if not key_name:
            return False
        target = self.activation_key.lower()
        key = key_name.lower()
        if target == "right alt":
            return key in ("right alt", "alt gr")
        if target == "alt gr":
            return key == "alt gr"
        return key == target

    def _is_altgr_phantom(self, key_name: str) -> bool:
        return (self.activation_key.lower() in ("right alt", "alt gr")
                and key_name in ("ctrl", "left ctrl"))

    def _get_active_window(self) -> int | None:
        """Native Win32 call to get current focus."""
        import ctypes
        try:
            return ctypes.windll.user32.GetForegroundWindow()
        except Exception:
            return None

    # ── Event handling ───────────────────────────────────────────────────
    def _on_event(self, event: keyboard.KeyboardEvent) -> None:
        fire = None
        with self._lock:
            key_name = (event.name or "").lower()

            if not self._is_match(key_name):
                if event.event_type != keyboard.KEY_DOWN:
                    return
                # Esc fallback (if the swallowing hook couldn't be installed).
                if self._toggled_on and key_name in ("esc", "escape") and self._esc_hook is None:
                    hwnd = self._target_hwnd
                    self._reset_locked()
                    fire = (self.on_cancel, hwnd) if self.on_cancel else None
                # Chord guard: another key joined before recording started.
                elif (self.is_held and not self._already_triggered and not self._toggled_on
                      and not self._is_altgr_phantom(key_name)):
                    self._chorded = True
                    if self._timer:
                        self._timer.cancel()
                        self._timer = None
                if fire is None:
                    return
            elif self.mode == "toggle":
                fire = self._on_toggle_event(event)
            else:
                fire = self._on_hold_event(event)
        if fire and fire[0]:
            fire[0](fire[1])

    def _on_hold_event(self, event: keyboard.KeyboardEvent):
        now = time.time()
        if event.event_type == keyboard.KEY_DOWN:
            if self.is_held:
                return None  # auto-repeat
            self.is_held = True
            self._chorded = False
            self.press_time = now
            if self._toggled_on:
                # Locked recording: this press will finish it on release.
                return None
            self._target_hwnd = self._get_active_window()  # Capture focus immediately
            self._already_triggered = False
            if self.double_tap_lock and now - self._last_tap_up <= config.DOUBLE_TAP_WINDOW:
                # Second quick tap → lock recording hands-free.
                self._last_tap_up = 0.0
                self._toggled_on = True
                self._locked_press = True
                self._set_escape_block(True)
                print("[Hotkey] Double-tap: recording locked")
                return (self.on_hold_start, self._target_hwnd)
            if self._timer:
                self._timer.cancel()
            self._timer = threading.Timer(self.threshold, self._on_long_press)
            self._timer.daemon = True
            self._timer.start()
            return None

        if event.event_type == keyboard.KEY_UP:
            was_held, chorded = self.is_held, self._chorded
            self.is_held = False
            self._chorded = False
            if self._timer:
                self._timer.cancel()
                self._timer = None
            if self._toggled_on:
                if self._locked_press:
                    self._locked_press = False  # release of the locking tap
                    return None
                if was_held and not chorded:
                    hwnd = self._target_hwnd
                    self._toggled_on = False
                    self._set_escape_block(False)
                    return (self.on_hold_end, hwnd)
                return None
            if self._already_triggered:
                self._already_triggered = False
                return (self.on_hold_end, self._target_hwnd)
            if was_held and not chorded:
                self._last_tap_up = time.time()  # short clean tap
        return None

    def _on_toggle_event(self, event: keyboard.KeyboardEvent):
        """Toggle on KEY_UP of a clean tap (auto-repeat KEY_DOWNs are ignored)."""
        if event.event_type == keyboard.KEY_DOWN:
            if not self.is_held:
                self.is_held = True
                self._chorded = False
                if not self._toggled_on:
                    self._target_hwnd = self._get_active_window()
            return None
        # KEY_UP
        was_held, chorded = self.is_held, self._chorded
        self.is_held = False
        self._chorded = False
        if not was_held or chorded:
            return None
        if not self._toggled_on:
            self._toggled_on = True
            self._set_escape_block(True)
            return (self.on_hold_start, self._target_hwnd)
        self._toggled_on = False
        self._set_escape_block(False)
        return (self.on_hold_end, self._target_hwnd)

    def _on_long_press(self) -> None:
        with self._lock:
            if not (self.is_held and not self._already_triggered and not self._chorded):
                return
            self._already_triggered = True
            hwnd = self._target_hwnd
        self.on_hold_start(hwnd)  # Pass HWND captured at KEY_DOWN

    @property
    def hands_free(self) -> bool:
        return self._toggled_on

    def notify_recording_stopped(self) -> None:
        """Main app tells us a recording ended elsewhere (tray, error, API)."""
        with self._lock:
            self._toggled_on = False
            self._locked_press = False
            self._set_escape_block(False)

    def notify_recording_started_externally(self) -> None:
        """A recording started from the tray/API runs hands-free: Esc cancels,
        a tap of the activation key finishes it."""
        with self._lock:
            self._toggled_on = True
            self._target_hwnd = self._get_active_window()
            self._set_escape_block(True)

    def stop(self) -> None:
        try:
            if self._hook_id is not None:
                keyboard.unhook(self._hook_id)
                self._hook_id = None
        except Exception:
            pass
        with self._lock:
            self._set_escape_block(False)
        if getattr(self, "_mouse", None) is not None:
            self._mouse.stop()
        self.set_paste_last_enabled(False)
        self.set_annotate_enabled(False)
