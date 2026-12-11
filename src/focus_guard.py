"""Is the keyboard focus in a password box? Then Bolo neither records nor pastes.

Two checks, fastest first:

1. Classic Win32 edit controls: the focused window has the ``ES_PASSWORD`` style.
2. Everything else (browsers, WinUI, UWP sign-in boxes): UI Automation's
   ``IsPassword`` property of the focused element, called through plain ctypes
   COM vtables so nothing has to be generated or bundled.

Each check is bounded by a short timeout; if Windows can't answer in time
Bolo assumes it is not a password box (dictation keeps working).
"""
from __future__ import annotations

import ctypes
import sys
import threading
from ctypes import wintypes

ES_PASSWORD = 0x0020
GWL_STYLE = -16
UIA_IsPasswordPropertyId = 30019
VT_BOOL = 11

_CLSID_CUIAutomation = "{ff48dba4-60ef-4201-aa87-54103eef594e}"
_IID_IUIAutomation = "{30cbe57d-d9d0-452a-ab13-7ac5ac4825ee}"

# vtable slots (UIAutomationClient.h)
_SLOT_RELEASE = 2
_SLOT_ELEMENT_FROM_HANDLE = 6            # IUIAutomation::ElementFromHandle
_SLOT_GET_FOCUSED = 8                    # IUIAutomation::GetFocusedElement
_SLOT_GET_PROPERTY = 10                  # IUIAutomationElement::GetCurrentPropertyValue


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class VARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("val", ctypes.c_longlong), ("pad", ctypes.c_longlong)]


class GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


def _guid(s: str) -> GUID:
    g = GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return g


def _vcall(ptr: ctypes.c_void_p, slot: int, restype, *args_types):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *args_types)(vtbl[slot])


def _release(ptr: ctypes.c_void_p) -> None:
    if ptr:
        _vcall(ptr, _SLOT_RELEASE, ctypes.c_ulong)(ptr)


def _win32_password(hwnd: int | None = None) -> bool:
    """ES_PASSWORD on the focused (or given) classic edit control."""
    u = ctypes.windll.user32
    if hwnd is None:
        info = GUITHREADINFO(cbSize=ctypes.sizeof(GUITHREADINFO))
        if not u.GetGUIThreadInfo(0, ctypes.byref(info)) or not info.hwndFocus:
            return False
        hwnd = info.hwndFocus
    get_style = getattr(u, "GetWindowLongPtrW", u.GetWindowLongW)
    get_style.restype = ctypes.c_ssize_t
    return bool(get_style(wintypes.HWND(hwnd), GWL_STYLE) & ES_PASSWORD)


def _uia_password(hwnd: int | None = None) -> bool:
    """UI Automation IsPassword of the focused element (or of ``hwnd``)."""
    ole32 = ctypes.windll.ole32
    hr_init = ole32.CoInitializeEx(None, 0x0)       # MTA; fine if already initialised
    uia = ctypes.c_void_p()
    elem = ctypes.c_void_p()
    try:
        clsid, iid = _guid(_CLSID_CUIAutomation), _guid(_IID_IUIAutomation)
        if ole32.CoCreateInstance(ctypes.byref(clsid), None, 1, ctypes.byref(iid), ctypes.byref(uia)) or not uia:
            return False
        if hwnd is None:
            hr = _vcall(uia, _SLOT_GET_FOCUSED, ctypes.c_long, ctypes.POINTER(ctypes.c_void_p))(
                uia, ctypes.byref(elem))
        else:
            hr = _vcall(uia, _SLOT_ELEMENT_FROM_HANDLE, ctypes.c_long, wintypes.HWND,
                        ctypes.POINTER(ctypes.c_void_p))(uia, wintypes.HWND(hwnd), ctypes.byref(elem))
        if hr or not elem:
            return False
        var = VARIANT()
        if _vcall(elem, _SLOT_GET_PROPERTY, ctypes.c_long, ctypes.c_int, ctypes.POINTER(VARIANT))(
                elem, UIA_IsPasswordPropertyId, ctypes.byref(var)):
            return False
        return var.vt == VT_BOOL and (var.val & 0xFFFF) != 0
    finally:
        _release(elem)
        _release(uia)
        if hr_init in (0, 1):                        # S_OK / S_FALSE: we own this init
            ole32.CoUninitialize()


def is_password_focused(timeout: float = 0.35) -> bool:
    """True when the focused control is a password box. Never raises."""
    if sys.platform != "win32":
        return False
    try:
        if _win32_password():
            return True
    except Exception:
        pass
    result = [False]

    def run() -> None:
        try:
            result[0] = _uia_password()
        except Exception:
            pass

    t = threading.Thread(target=run, daemon=True, name="focus-guard")
    t.start()
    t.join(timeout)
    return result[0]
