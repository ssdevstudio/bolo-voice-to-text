"""Dictate with a mouse side button (Back = X1, Forward = X2).

A Windows low-level mouse hook (WH_MOUSE_LL) on its own thread watches the
chosen side button. Its presses are swallowed (the browser doesn't go back)
and handed to the HotkeyMonitor, so hold / toggle / double-tap lock behave
exactly like the keyboard activation key. Every other mouse event passes
straight through. The hook only exists while a button is chosen.
"""
from __future__ import annotations

import ctypes
import queue
import sys
import threading
from collections.abc import Callable
from ctypes import wintypes

WH_MOUSE_LL = 14
WM_XBUTTONDOWN, WM_XBUTTONUP, WM_QUIT = 0x020B, 0x020C, 0x0012
XBUTTON1, XBUTTON2 = 1, 2
BUTTONS = {"x1": XBUTTON1, "x2": XBUTTON2}
CHOICES = {"off": "Off", "x1": "Back side button", "x2": "Forward side button"}

LRESULT = ctypes.c_ssize_t
HOOKPROC = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)(   # CFUNCTYPE: importable off Windows
    LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [("pt", wintypes.POINT), ("mouseData", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MouseButtonHook:
    def __init__(self, on_button: Callable[[bool], None]) -> None:
        """``on_button(pressed)`` runs on a worker thread for each press/release."""
        self.on_button = on_button
        self.button = "off"
        self._thread: threading.Thread | None = None
        self._tid = 0
        self._proc = None
        self._events: queue.Queue[bool | None] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._down = False

    def set_button(self, button: str) -> None:
        button = button if button in BUTTONS else "off"
        if button == self.button and (button == "off" or self._thread):
            return
        self.stop()
        self.button = button
        if button != "off" and sys.platform == "win32":
            self._start()

    # ── internals ────────────────────────────────────────────────────────
    def _start(self) -> None:
        self._events = queue.Queue()
        self._worker = threading.Thread(target=self._dispatch, daemon=True, name="mouse-button")
        self._worker.start()
        ready = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(ready,), daemon=True, name="mouse-hook")
        self._thread.start()
        ready.wait(2)

    def _dispatch(self) -> None:
        while True:
            ev = self._events.get()
            if ev is None:
                return
            try:
                self.on_button(ev)
            except Exception as e:
                print(f"[Mouse] handler error: {e}")

    def _run(self, ready: threading.Event) -> None:
        user32, kernel32 = ctypes.windll.user32, ctypes.windll.kernel32
        user32.SetWindowsHookExW.argtypes = [ctypes.c_int, HOOKPROC, wintypes.HINSTANCE, wintypes.DWORD]
        user32.SetWindowsHookExW.restype = wintypes.HHOOK
        user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
        user32.CallNextHookEx.restype = LRESULT
        user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE
        want = BUTTONS[self.button]

        def proc(code: int, wparam: int, lparam: int) -> int:
            if code == 0 and wparam in (WM_XBUTTONDOWN, WM_XBUTTONUP):
                info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                # Injected presses count too: mouse software (Logitech, AutoHotkey) sends those.
                if (info.mouseData >> 16) & 0xFFFF == want:
                    down = wparam == WM_XBUTTONDOWN
                    if down != self._down:
                        self._down = down
                        self._events.put(down)       # handled off the hook thread
                    return 1                         # swallow: no browser "Back"
            return user32.CallNextHookEx(None, code, wparam, lparam)

        self._proc = HOOKPROC(proc)                  # keep a reference for the hook's lifetime
        self._tid = kernel32.GetCurrentThreadId()
        hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self._proc, kernel32.GetModuleHandleW(None), 0)
        ready.set()
        if not hook:
            print(f"[Mouse] Could not watch the mouse (error {ctypes.GetLastError()})")
            return
        print(f"[Mouse] Dictation on the {CHOICES[self.button].lower()}")
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))
        user32.UnhookWindowsHookEx(hook)

    def stop(self) -> None:
        t, self._thread = self._thread, None
        if t and self._tid:
            ctypes.windll.user32.PostThreadMessageW(self._tid, WM_QUIT, 0, 0)
            t.join(2)
        self._tid = 0
        if self._worker:
            self._events.put(None)
            self._worker = None
        if self._down:                               # released by the stop itself
            self._down = False
            try:
                self.on_button(False)
            except Exception:
                pass
        self.button = "off"
