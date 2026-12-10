"""Regression tests for HotkeyMonitor shortcut modes (no real keyboard hook).

Covers the Hex-inspired behaviour:
- hold mode: long-press starts, release ends
- hold mode chord guard: Alt+Tab / Ctrl+Alt+V never start a recording
- AltGr phantom left-ctrl does not count as a chord for Right Alt
- toggle mode: tap starts, tap ends, Esc cancels
- SHORTCUT_MODE validation in config

Run:  python -X utf8 tests/test_shortcut_modes.py
"""
import os
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import keyboard  # noqa: E402

from src import config  # noqa: E402
from src.hotkey_monitor import HotkeyMonitor  # noqa: E402


def ev(kind, name):
    return SimpleNamespace(event_type=keyboard.KEY_DOWN if kind == "down" else keyboard.KEY_UP, name=name)


def make(mode, key="left alt"):
    calls = []
    m = HotkeyMonitor(lambda h: calls.append("start"), lambda h: calls.append("end"),
                      on_cancel=lambda h: calls.append("cancel"))
    m._get_active_window = lambda: 42
    m.activation_key = key
    m.threshold = 0.05
    m.mode = mode
    m.swallow_escape = False  # don't install a real OS keyboard hook in tests
    m.double_tap_lock = True
    return m, calls


def test_hold_long_press():
    m, calls = make("hold")
    m._on_event(ev("down", "left alt"))
    time.sleep(0.12)
    m._on_event(ev("down", "left alt"))  # auto-repeat is ignored
    m._on_event(ev("up", "left alt"))
    assert calls == ["start", "end"], calls
    print("test_hold_long_press: PASS")


def test_hold_short_tap_passes_through():
    m, calls = make("hold")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    time.sleep(0.1)
    assert calls == [], calls
    print("test_hold_short_tap_passes_through: PASS")


def test_hold_chord_guard():
    m, calls = make("hold")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("down", "tab"))  # Alt+Tab
    time.sleep(0.12)
    m._on_event(ev("up", "tab"))
    m._on_event(ev("up", "left alt"))
    assert calls == [], calls
    # next clean hold still works
    m._on_event(ev("down", "left alt"))
    time.sleep(0.12)
    m._on_event(ev("up", "left alt"))
    assert calls == ["start", "end"], calls
    print("test_hold_chord_guard: PASS")


def test_altgr_phantom_ctrl_is_not_a_chord():
    m, calls = make("hold", key="right alt")
    m._on_event(ev("down", "alt gr"))
    m._on_event(ev("down", "left ctrl"))  # Windows' fake ctrl that rides with AltGr
    time.sleep(0.12)
    m._on_event(ev("up", "alt gr"))
    assert calls == ["start", "end"], calls
    print("test_altgr_phantom_ctrl_is_not_a_chord: PASS")


def test_toggle_start_stop():
    m, calls = make("toggle")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("down", "left alt"))  # auto-repeat
    m._on_event(ev("up", "left alt"))
    assert calls == ["start"], calls
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    assert calls == ["start", "end"], calls
    print("test_toggle_start_stop: PASS")


def test_toggle_escape_cancels():
    m, calls = make("toggle")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    m._on_event(ev("down", "esc"))
    assert calls == ["start", "cancel"], calls
    # Esc when idle does nothing; next tap starts fresh
    m._on_event(ev("down", "esc"))
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    assert calls == ["start", "cancel", "start"], calls
    print("test_toggle_escape_cancels: PASS")


def test_toggle_chord_ignored():
    m, calls = make("toggle")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("down", "f4"))  # Alt+F4
    m._on_event(ev("up", "f4"))
    m._on_event(ev("up", "left alt"))
    assert calls == [], calls
    print("test_toggle_chord_ignored: PASS")


def test_mode_switch_cancels_running_toggle():
    m, calls = make("toggle")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    m.set_mode("hold")
    assert calls == ["start", "cancel"] and m.mode == "hold", calls
    print("test_mode_switch_cancels_running_toggle: PASS")


def test_hold_double_tap_locks():
    m, calls = make("hold")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))      # tap 1 (short, passes through)
    m._on_event(ev("down", "left alt"))    # tap 2 within 300 ms → lock + start
    assert calls == ["start"], calls
    m._on_event(ev("up", "left alt"))      # release of locking tap is ignored
    time.sleep(0.1)
    assert calls == ["start"] and m.hands_free, calls
    m._on_event(ev("down", "left alt"))    # finishing tap
    m._on_event(ev("up", "left alt"))
    assert calls == ["start", "end"] and not m.hands_free, calls
    print("test_hold_double_tap_locks: PASS")


def test_hold_double_tap_too_slow():
    m, calls = make("hold")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    time.sleep(0.35)
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    time.sleep(0.1)
    assert calls == [], calls
    print("test_hold_double_tap_too_slow: PASS")


def test_locked_escape_cancels():
    m, calls = make("hold")
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    m._on_event(ev("down", "esc"))
    assert calls == ["start", "cancel"] and not m.hands_free, calls
    print("test_locked_escape_cancels: PASS")


def test_external_start_then_tap_finishes():
    m, calls = make("hold")
    m.notify_recording_started_externally()
    m._on_event(ev("down", "left alt"))
    m._on_event(ev("up", "left alt"))
    assert calls == ["end"], calls
    print("test_external_start_then_tap_finishes: PASS")


def test_config_shortcut_mode_validation():
    original = config.SHORTCUT_MODE
    try:
        assert config.save_setting("SHORTCUT_MODE", "sideways") is False
        assert config.save_setting("SHORTCUT_MODE", 1) is False
        assert config.save_setting("SHORTCUT_MODE", "toggle") is True
        assert config.save_setting("HISTORY_RETENTION_DAYS", 0) is False
        assert config.save_setting("HISTORY_RETENTION_DAYS", 30) is True
    finally:
        config.save_setting("SHORTCUT_MODE", original)
        config.save_setting("HISTORY_RETENTION_DAYS", 7)
    print("test_config_shortcut_mode_validation: PASS")


if __name__ == "__main__":
    test_hold_long_press()
    test_hold_short_tap_passes_through()
    test_hold_chord_guard()
    test_altgr_phantom_ctrl_is_not_a_chord()
    test_toggle_start_stop()
    test_toggle_escape_cancels()
    test_toggle_chord_ignored()
    test_mode_switch_cancels_running_toggle()
    test_hold_double_tap_locks()
    test_hold_double_tap_too_slow()
    test_locked_escape_cancels()
    test_external_start_then_tap_finishes()
    test_config_shortcut_mode_validation()
    print("All shortcut mode tests passed.")
