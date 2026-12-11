"""What kind of microphone is Bolo listening to?

Bluetooth headsets switch to their "hands-free" (call) profile as soon as
their mic is used: audio drops to 8 or 16 kHz with heavy compression, and
speech recognition gets noticeably worse. PortAudio can't tell, so this asks
Windows' MMDevice API (through plain ctypes COM vtables) for the capture
endpoint's bus (``BTHENUM`` / ``BTHHFENUM`` / ``BTHLEDEVICE``) and its real
sample rate.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_CLSID_MMDeviceEnumerator = "{bcde0395-e52f-467c-8e3d-c4579291692e}"
_IID_IMMDeviceEnumerator = "{a95664d2-9614-4f35-a746-de8db63617e6}"
_FMTID_DEVICE = "{a45c254e-df1c-4efd-8020-67d146a850e0}"     # PKEY_Device_*
_FMTID_ENGINE = "{f19f064d-082c-4e27-bc73-6882a1bb8e4c}"     # PKEY_AudioEngine_DeviceFormat
_PID_FRIENDLY_NAME, _PID_ENUMERATOR = 14, 24
E_CAPTURE, E_CONSOLE, DEVICE_STATE_ACTIVE = 1, 0, 1
VT_LPWSTR, VT_BLOB = 31, 65

# vtable slots
_RELEASE = 2
_ENUM_ENDPOINTS, _GET_DEFAULT = 3, 4                 # IMMDeviceEnumerator
_COLL_COUNT, _COLL_ITEM = 3, 4                       # IMMDeviceCollection
_OPEN_PROPS = 4                                      # IMMDevice::OpenPropertyStore
_PROPS_GETVALUE = 5                                  # IPropertyStore::GetValue

_BT_BUSES = ("BTHENUM", "BTHHFENUM", "BTHLEDEVICE", "BTHLE")
_BT_WORDS = ("hands-free", "hands free", "bluetooth", "airpods", " buds", "headset (bt")


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]


class PROPERTYKEY(ctypes.Structure):
    _fields_ = [("fmtid", GUID), ("pid", wintypes.DWORD)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort), ("r2", ctypes.c_ushort),
                ("r3", ctypes.c_ushort), ("p1", ctypes.c_void_p), ("p2", ctypes.c_void_p)]


def _guid(s: str) -> GUID:
    g = GUID()
    ctypes.oledll.ole32.CLSIDFromString(ctypes.c_wchar_p(s), ctypes.byref(g))
    return g


def _fn(ptr, slot, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[slot])


def _release(ptr) -> None:
    if ptr:
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl[_RELEASE])(ptr)


def _prop(store, fmtid: str, pid: int):
    key = PROPERTYKEY(_guid(fmtid), pid)
    pv = PROPVARIANT()
    if _fn(store, _PROPS_GETVALUE, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(
            store, ctypes.byref(key), ctypes.byref(pv)):
        return None
    try:
        if pv.vt == VT_LPWSTR and pv.p1:
            return ctypes.wstring_at(pv.p1)
        if pv.vt == VT_BLOB and pv.p2:                # BLOB {cbSize, pBlobData}: WAVEFORMATEX
            size = ctypes.c_ulong.from_address(ctypes.addressof(pv) + 8).value
            if size >= 8:
                return ctypes.c_uint32.from_address(pv.p2 + 4).value      # nSamplesPerSec
        return None
    finally:
        ctypes.windll.ole32.PropVariantClear(ctypes.byref(pv))


def _describe(dev) -> dict:
    store = ctypes.c_void_p()
    if _fn(dev, _OPEN_PROPS, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(dev, 0, ctypes.byref(store)):
        return {}
    try:
        return {"name": _prop(store, _FMTID_DEVICE, _PID_FRIENDLY_NAME) or "",
                "bus": (_prop(store, _FMTID_DEVICE, _PID_ENUMERATOR) or "").upper(),
                "rate": _prop(store, _FMTID_ENGINE, 0) or 0}
    finally:
        _release(store)


def capture_device(name_hint: str = "") -> dict:
    """{"name", "bus", "rate"} of the Windows default mic, or of the active mic
    whose name starts with ``name_hint`` (MME names are cut at 31 characters)."""
    if sys.platform != "win32":
        return {}
    ole32 = ctypes.windll.ole32
    hr_init = ole32.CoInitializeEx(None, 0x0)
    enum = ctypes.c_void_p()
    try:
        if ole32.CoCreateInstance(ctypes.byref(_guid(_CLSID_MMDeviceEnumerator)), None, 1,
                                  ctypes.byref(_guid(_IID_IMMDeviceEnumerator)), ctypes.byref(enum)) or not enum:
            return {}
        if not name_hint:
            dev = ctypes.c_void_p()
            if _fn(enum, _GET_DEFAULT, ctypes.c_int, ctypes.c_int, ctypes.POINTER(ctypes.c_void_p))(
                    enum, E_CAPTURE, E_CONSOLE, ctypes.byref(dev)) or not dev:
                return {}
            try:
                return _describe(dev)
            finally:
                _release(dev)
        coll = ctypes.c_void_p()
        if _fn(enum, _ENUM_ENDPOINTS, ctypes.c_int, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p))(
                enum, E_CAPTURE, DEVICE_STATE_ACTIVE, ctypes.byref(coll)) or not coll:
            return {}
        try:
            n = wintypes.UINT()
            _fn(coll, _COLL_COUNT, ctypes.POINTER(wintypes.UINT))(coll, ctypes.byref(n))
            hint = name_hint.strip().lower()
            for i in range(n.value):
                dev = ctypes.c_void_p()
                if _fn(coll, _COLL_ITEM, wintypes.UINT, ctypes.POINTER(ctypes.c_void_p))(coll, i, ctypes.byref(dev)):
                    continue
                try:
                    d = _describe(dev)
                    if d.get("name", "").lower().startswith(hint):
                        return d
                finally:
                    _release(dev)
            return {}
        finally:
            _release(coll)
    except Exception:
        return {}
    finally:
        _release(enum)
        if hr_init in (0, 1):
            ole32.CoUninitialize()


def is_bluetooth(info: dict) -> bool:
    if not info:
        return False
    if any(info.get("bus", "").startswith(b) for b in _BT_BUSES):
        return True
    name = " " + info.get("name", "").lower()
    return any(w in name for w in _BT_WORDS)


def call_quality(info: dict) -> bool:
    """Bluetooth mic, or any mic Windows runs at 16 kHz or less."""
    return is_bluetooth(info) or 0 < int(info.get("rate") or 0) <= 16000
