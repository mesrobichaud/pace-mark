"""Seconds since the last keyboard or mouse input anywhere on the computer (issue #6).

Only a number of seconds is read: no keystrokes, window titles or other content.

- macOS: ``HIDIdleTime`` from ``ioreg -c IOHIDSystem``, in nanoseconds.
- Windows: ``GetLastInputInfo`` and ``GetTickCount64`` through ``ctypes``.
- Other systems are not supported.

:func:`idle_seconds` returns None when the system is not supported or the reading fails, and the
app then behaves as if the feature did not exist.
"""
from __future__ import annotations

import platform
import re
import subprocess
from typing import Callable, Dict, Optional

IOREG_CMD = ["ioreg", "-c", "IOHIDSystem", "-r", "-d", "1", "-k", "HIDIdleTime"]
_HID_IDLE = re.compile(r'"HIDIdleTime"\s*=\s*(\d+)')


def parse_ioreg(text: str) -> Optional[float]:
    """Idle seconds from ``ioreg -c IOHIDSystem`` output, or None if it has no HIDIdleTime number."""
    m = _HID_IDLE.search(text or "")
    return int(m.group(1)) / 1e9 if m else None


def tick_diff_s(now_ms: int, last_input_ms: int) -> float:
    """Seconds between two Windows tick counts. GetLastInputInfo gives a 32-bit tick count that
    wraps about every 49.7 days, so the difference is taken modulo 2**32."""
    return ((int(now_ms) - int(last_input_ms)) & 0xFFFFFFFF) / 1000.0


def _macos() -> Optional[float]:
    out = subprocess.run(IOREG_CMD, capture_output=True, text=True, timeout=3, check=True).stdout
    return parse_ioreg(out)


def _windows() -> Optional[float]:
    import ctypes
    from ctypes import wintypes

    class LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

    info = LASTINPUTINFO()
    info.cbSize = ctypes.sizeof(LASTINPUTINFO)
    if not ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
        return None
    kernel32 = ctypes.windll.kernel32
    kernel32.GetTickCount64.restype = ctypes.c_ulonglong
    return tick_diff_s(kernel32.GetTickCount64(), info.dwTime)


READERS: Dict[str, Callable[[], Optional[float]]] = {"Darwin": _macos, "Windows": _windows}


def idle_seconds(system: Optional[str] = None) -> Optional[float]:
    """Seconds since the last input, or None when `system` (default: this one) is not supported
    or the reading fails for any reason."""
    reader = READERS.get(system or platform.system())
    if reader is None:
        return None
    try:
        value = reader()
    except Exception:  # noqa: BLE001, any failure means "not available"
        return None
    return float(value) if value is not None and value >= 0 else None
