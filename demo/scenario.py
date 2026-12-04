"""Made-up marking histories for the browser demo.

``build(store, seed, scenario, now_s)`` fills an empty Store with a believable history. It adds a
few completed assignments so that pace and history have data, and sometimes another unfinished
assignment. Last comes the active assignment, in the requested situation. Every event goes through
``Store.append_event``, so the engine validates the whole history the same way it does for real
marking.

None of this is real data. The courses, assignment names and group labels are invented.
"""
from __future__ import annotations

import random
from typing import Any, Dict, List, Optional, Tuple

from pacemark import engine
from pacemark.store import Store

SCENARIOS: Dict[str, str] = {
    "marking": "Marking a report",
    "fresh": "New assignment",
    "warning": "Close to the target",
    "over": "Over the target",
    "break": "On a break",
    "overhead": "In overhead",
    "idle": "Between sessions",
    "completed": "Assignment completed",
    "away": "Back after time away",
}
WEIGHTS = {"marking": 3, "warning": 2, "over": 2, "break": 2, "overhead": 2,
           "idle": 1.5, "fresh": 1, "completed": 1, "away": 0.5}

COURSES = ["ENG 123", "ECE 150", "MTE 100", "SYDE 101", "CIVE 104", "ME 219", "CHE 100",
           "BME 121", "GENE 121", "MSE 211", "NE 111", "ENVE 153"]
KINDS = ["Lab", "Assignment", "Problem set", "Design report", "Project milestone", "Tutorial quiz"]
TARGETS = [300, 420, 600, 600, 900, 900, 900, 1200, 1500]
BREAK_REASONS = ["personal", "interruption", "meal", "other", ""]
OVERHEAD_REASONS = ["calibration", "cross-check", "rubric", "feedback", ""]

MIN, HOUR, DAY = 60, 3600, 86400


class Timeline:
    """Events for one assignment on a virtual clock in seconds. They go to the store at the end."""

    def __init__(self, rng: random.Random, target_s: int, pace: float):
        self.rng, self.target, self.pace = rng, target_s, pace
        self.t = 0.0
        self.events: List[Tuple[float, str, Dict[str, Any]]] = []
        self.finished = 0

    def add(self, etype: str, **payload: Any) -> None:
        self.events.append((self.t, etype, payload))

    def wait(self, dt: float) -> None:
        self.t += dt

    def report_time(self) -> float:
        x = self.target * self.pace * min(1.9, max(0.45, self.rng.gauss(1.0, 0.18)))
        return round(x)

    def run(self, active: float, interrupt: bool = True) -> None:
        """Mark for `active` seconds, sometimes with one break or overhead part-way through."""
        r = self.rng.random() if interrupt else 1.0
        if r < 0.18:
            first = active * self.rng.uniform(0.2, 0.8)
            self.wait(first)
            if r < 0.11:
                self.add(engine.BREAK_START)
                self.wait(self.rng.uniform(3, 20) * MIN)
                self.add(engine.BREAK_END, reason=self.rng.choice(BREAK_REASONS))
            else:
                self.add(engine.OVERHEAD_START)
                self.wait(self.rng.uniform(3, 12) * MIN)
                self.add(engine.OVERHEAD_END, reason=self.rng.choice(OVERHEAD_REASONS))
            self.wait(active - first)
        else:
            self.wait(active)

    def finish(self) -> None:
        payload: Dict[str, Any] = {}
        if self.rng.random() < 0.25:
            payload["label"] = f"Group {self.rng.randint(1, 60):02d}"
        long_one = self.rng.random() < 0.03
        self.wait(self.rng.uniform(5, 40))  # opening the next file counts toward the report
        self.run(self.report_time() * (2.3 if long_one else 1.0))
        self.add(engine.REPORT_FINISHED, **payload)
        self.finished += 1
        if long_one:
            self.wait(4)
            self.add(engine.REPORT_EXCLUDED, report_index=self.finished, excluded=True)

    def session(self, n: int) -> None:
        self.add(engine.SESSION_START)
        for _ in range(n):
            self.finish()
        self.add(engine.SESSION_END)

    def sessions(self, total: int) -> None:
        """Mark `total` reports over several sessions, each on a later day."""
        left = total
        while left > 0:
            n = min(left, self.rng.randint(4, 11))
            self.session(n)
            left -= n
            if left:
                self.wait(self.rng.uniform(14, 30) * HOUR)


def _write(store: Store, aid: str, tl: Timeline, shift: float) -> None:
    for t, etype, payload in tl.events:
        store.append_event(aid, etype, payload, ts_ms=(t + shift) * 1000)


def _pick(rng: random.Random, scenario: Optional[str]) -> str:
    if scenario in SCENARIOS:
        return scenario
    names = list(WEIGHTS)
    return rng.choices(names, weights=[WEIGHTS[n] for n in names])[0]


def build(store: Store, seed: int, scenario: Optional[str] = None, now_s: float = 0.0) -> Dict[str, Any]:
    """Fill `store`, which must be empty, and return what the page needs to know."""
    # Every event is still validated and appended as usual. Only the derived CSV files, for
    # reports, breaks and the assignment index, are written once at the end instead of after
    # every event.
    store._write_derived = lambda a: None  # type: ignore[method-assign]
    try:
        return _build(store, seed, scenario, now_s)
    finally:
        del store._write_derived
        for a in store.assignments.values():
            store._write_derived(a)


def _build(store: Store, seed: int, scenario: Optional[str], now_s: float) -> Dict[str, Any]:
    rng = random.Random(seed)
    scenario = _pick(rng, scenario)
    course = rng.choice(COURSES)
    kind = rng.choice(KINDS)
    n_past = rng.choice([0, 1, 1, 2, 2, 3])
    first_no = rng.randint(1, 3)

    # Build the active assignment's timeline first. Its length decides where the past assignments go.
    target = rng.choice(TARGETS)
    n_total = rng.randint(16, 64)
    tl = Timeline(rng, target, rng.uniform(0.85, 1.15))
    created_ago = 0.0  # set below to how long before the first event the assignment was created

    if scenario == "fresh":
        created_ago = rng.uniform(1, 20) * MIN
    elif scenario == "completed":
        n_total = rng.randint(12, 36)
        created_ago = rng.uniform(1, 30) * MIN
        tl.sessions(n_total)
        tl.wait(rng.uniform(20, 120))
        tl.add(engine.ASSIGNMENT_COMPLETED)
        tl.wait(rng.uniform(2, 40) * MIN)
    else:
        graded = rng.randint(3, max(4, n_total - 6))
        today = min(graded, rng.randint(1, 6))
        if graded > today:
            created_ago = rng.uniform(1, 30) * MIN
            tl.sessions(graded - today)
            tl.wait(rng.uniform(14, 30) * HOUR)
        else:
            created_ago = rng.uniform(2, 15) * MIN
        if scenario == "idle":
            tl.session(today)  # ends with SESSION_END
            tl.wait(rng.uniform(1.5, 20) * HOUR)
        else:
            tl.add(engine.SESSION_START)
            for _ in range(today):
                tl.finish()
            tail = {
                "marking": (0.10, 0.70), "warning": (0.83, 0.97), "over": (1.06, 1.6),
                "break": (0.10, 0.60), "overhead": (0.10, 0.60), "away": (0.15, 0.50),
            }[scenario]
            if scenario == "away":
                # The page was closed after the last event; the gap prompt asks how to count it.
                tl.wait(rng.uniform(20, 75) * MIN)
            else:
                tl.run(target * rng.uniform(*tail), interrupt=False)
                if scenario == "break":
                    tl.add(engine.BREAK_START)
                    tl.wait(rng.uniform(2, 25) * MIN)
                elif scenario == "overhead":
                    tl.add(engine.OVERHEAD_START)
                    tl.wait(rng.uniform(1, 10) * MIN)

    # Place the timeline so that its end is now.
    shift = now_s - tl.t
    created_s = shift + (tl.events[0][0] if tl.events else tl.t) - created_ago

    # Past assignments, newest first. Each one ended a few days before the next one was created.
    end = created_s
    past: List[Tuple[str, int, int, Timeline, float]] = []
    for i in range(n_past):
        p_total, p_target = rng.randint(16, 60), rng.choice(TARGETS)
        p = Timeline(rng, p_target, rng.uniform(0.85, 1.2))
        p.sessions(p_total)
        p.wait(rng.uniform(30, 300))
        p.add(engine.ASSIGNMENT_COMPLETED)
        p_shift = end - rng.uniform(2, 6) * DAY - p.t
        past.append((f"{kind} {first_no + n_past - 1 - i}", p_total, p_target, p, p_shift))
        end = p_shift
    for name, p_total, p_target, p, p_shift in reversed(past):  # write oldest first
        a = store.create_assignment(name, course, p_total, p_target, ts_ms=int((p_shift - 600) * 1000))
        _write(store, a.id, p, p_shift)

    # Sometimes an unfinished assignment from another course, left between sessions.
    if rng.random() < 0.35:
        o_course = rng.choice([c for c in COURSES if c != course])
        o_total, o_target = rng.randint(20, 50), rng.choice(TARGETS)
        o = Timeline(rng, o_target, rng.uniform(0.9, 1.1))
        o.sessions(rng.randint(3, o_total - 5))
        o_shift = created_s - rng.uniform(1, 3) * DAY - o.t
        a = store.create_assignment(rng.choice(KINDS) + f" {rng.randint(1, 4)}", o_course, o_total, o_target,
                                    ts_ms=int((o_shift - 600) * 1000))
        _write(store, a.id, o, o_shift)

    name = f"{kind} {first_no + n_past}"
    a = store.create_assignment(name, course, n_total, target, ts_ms=int(created_s * 1000))
    _write(store, a.id, tl, shift)
    return {"assignment_id": a.id, "scenario": scenario, "label": SCENARIOS[scenario], "seed": seed,
            "heartbeat": scenario != "away"}
