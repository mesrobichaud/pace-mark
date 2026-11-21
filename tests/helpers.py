"""Helpers for building event logs in tests."""
from __future__ import annotations

from typing import Any, Dict, List

from pacetracker.engine import ASSIGNMENT_CREATED, Assignment
from pacetracker.timeutil import ms_to_iso

T0 = 1_800_000_000.0  # fixed epoch seconds (2027-01-15) so tests are deterministic


class Log:
    """Builds an event log on a virtual clock measured in seconds from T0."""

    def __init__(self, aid: str = "test", name: str = "Lab 3", n_total: int = 10, target_s: int = 900,
                 course: str = "BME 550"):
        self.aid = aid
        self.t = 0.0
        self.events: List[Dict[str, Any]] = []
        self.add(ASSIGNMENT_CREATED, name=name, course=course, n_total=n_total, target_s=target_s)

    def at(self, t: float) -> "Log":
        self.t = float(t)
        return self

    def wait(self, dt: float) -> "Log":
        self.t += dt
        return self

    def add(self, event_type: str, **payload: Any) -> "Log":
        self.events.append({
            "event_id": len(self.events) + 1, "assignment_id": self.aid, "session_id": 0,
            "timestamp": ms_to_iso((T0 + self.t) * 1000), "event_type": event_type, "payload": payload,
        })
        return self

    def iso(self, t: float) -> str:
        return ms_to_iso((T0 + t) * 1000)

    @property
    def now(self) -> float:
        return T0 + self.t

    def replay(self) -> Assignment:
        return Assignment.replay(self.events)
