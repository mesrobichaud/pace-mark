"""Timestamp helpers. All stored timestamps are ISO 8601 with local UTC offset."""
from __future__ import annotations

import time
from datetime import datetime


def now_ms() -> int:
    return int(time.time() * 1000)


def ms_to_iso(ms: float) -> str:
    """Format epoch milliseconds as ISO 8601 with the local offset, to the millisecond."""
    return datetime.fromtimestamp(ms / 1000.0).astimezone().isoformat(timespec="milliseconds")


def s_to_iso(s: float | None) -> str:
    return "" if s is None else ms_to_iso(s * 1000.0)


def iso_to_s(iso: str) -> float:
    """Parse ISO 8601 with an offset into epoch seconds, as a float."""
    iso = iso.strip()
    if iso.endswith(("Z", "z")):  # fromisoformat only accepts "Z" from Python 3.11
        iso = iso[:-1] + "+00:00"
    dt = datetime.fromisoformat(iso)
    if dt.tzinfo is None:
        dt = dt.astimezone()  # treat naive timestamps as local time
    return dt.timestamp()


def local_date(s: float) -> str:
    return datetime.fromtimestamp(s).strftime("%Y-%m-%d")


def fmt_hms(seconds: float | None, signed: bool = False) -> str:
    """Format seconds as h:mm:ss, or mm:ss when under an hour, with an optional sign."""
    if seconds is None:
        return "—"
    neg = seconds < 0
    s = int(round(abs(seconds)))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    body = f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
    if signed:
        return ("−" if neg else "+") + body
    return ("−" if neg else "") + body
