"""Event-sourced engine (design doc §5, §7).

The append-only event log is the only stored truth. ``Assignment.replay(events)``
rebuilds everything else from it: reports, breaks, sessions, balances and statistics.
So undo, crash recovery and target changes always give the same result.

An event is a dict with the ``events.csv`` columns:
    event_id (int), assignment_id (str), session_id (int), timestamp (ISO str),
    event_type (str), payload (dict)
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

from .timeutil import iso_to_s, local_date, s_to_iso

ASSIGNMENT_CREATED = "ASSIGNMENT_CREATED"
PARAM_CHANGED = "PARAM_CHANGED"
SESSION_START = "SESSION_START"
SESSION_END = "SESSION_END"
REPORT_FINISHED = "REPORT_FINISHED"
REPORT_UNDONE = "REPORT_UNDONE"
REPORT_EXCLUDED = "REPORT_EXCLUDED"
REPORT_LABELED = "REPORT_LABELED"
REPORT_SET_ASIDE = "REPORT_SET_ASIDE"
REPORT_PICKED_UP = "REPORT_PICKED_UP"
BREAK_START = "BREAK_START"
BREAK_END = "BREAK_END"
GAP_CLASSIFIED = "GAP_CLASSIFIED"
OVERHEAD_START = "OVERHEAD_START"
OVERHEAD_END = "OVERHEAD_END"
ASSIGNMENT_COMPLETED = "ASSIGNMENT_COMPLETED"
REPORT_TIME_ADJUSTED = "REPORT_TIME_ADJUSTED"
BREAK_REMOVED = "BREAK_REMOVED"
CHECKPOINT_REACHED = "CHECKPOINT_REACHED"
CHECKPOINT_UNDONE = "CHECKPOINT_UNDONE"

EVENT_TYPES = (
    ASSIGNMENT_CREATED, PARAM_CHANGED, SESSION_START, SESSION_END, REPORT_FINISHED,
    REPORT_UNDONE, REPORT_EXCLUDED, REPORT_LABELED, BREAK_START, BREAK_END,
    GAP_CLASSIFIED, OVERHEAD_START, OVERHEAD_END, ASSIGNMENT_COMPLETED, REPORT_SET_ASIDE, REPORT_PICKED_UP,
    REPORT_TIME_ADJUSTED, BREAK_REMOVED, CHECKPOINT_REACHED, CHECKPOINT_UNDONE,
)

BREAK_REASONS = ("personal", "interruption", "meal", "other")
OVERHEAD_REASONS = ("calibration", "cross-check", "rubric", "feedback", "other")
GAP_CLASSES = ("active", "break", "overhead", "session_end")
# How a removed break's time counts: "none" takes it out of the session's wall time,
# "report" counts it as active time on the report the break interrupted.
REMOVE_MODES = ("none", "report")

IDLE, RUNNING, ON_BREAK, ON_OVERHEAD, COMPLETED = "idle", "running", "break", "overhead", "completed"
BREAK, OVERHEAD = "break", "overhead"  # Segment kinds

# Tolerance for timestamp ordering. ISO strings carry millisecond precision.
_EPS = 0.0015

# A new report with less active time than this, no label and no breaks is dropped, not set aside,
# when another report is picked up; its few seconds go to the picked-up report.
UNTOUCHED_S = 10.0

# A finished report labelled this (any case) is removed: it is not graded and its active time counts as a break.
# For a report timed by mistake, for example while the grader was away from the computer.
ERROR_LABEL = "error"


def is_error_label(label: str) -> bool:
    return str(label or "").strip().lower() == ERROR_LABEL


# An assignment can split each report into checkpoints (parts), such as "Q1", "Q2", "Rubric + comments".
MAX_CHECKPOINTS = 20
CHECKPOINT_NAME_MAX = 60


class EventError(ValueError):
    """An event that is invalid in the current state. The engine rejects it and never stores it."""


def iround(x: float) -> int:
    """Round half away from zero to an integer number of seconds."""
    return int(math.floor(x + 0.5)) if x >= 0 else -int(math.floor(-x + 0.5))


def parse_checkpoints(value: Any) -> List[Dict[str, Any]]:
    """Validate a list of checkpoints: none, or at least two {"name", "target_s"} entries.

    ``target_s`` is the checkpoint's own time in seconds, or None for an even share of the target.
    """
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        raise EventError("checkpoints must be a list")
    out: List[Dict[str, Any]] = []
    for i, cp in enumerate(value, 1):
        if isinstance(cp, str):
            cp = {"name": cp}
        if not isinstance(cp, dict):
            raise EventError(f"Checkpoint {i} must have a name")
        name = str(cp.get("name", "") or "").strip()[:CHECKPOINT_NAME_MAX].strip()
        if not name:
            raise EventError(f"Checkpoint {i} needs a name")
        t = cp.get("target_s")
        if t in (None, ""):
            t = None
        else:
            try:
                t = int(t)
            except (TypeError, ValueError):
                raise EventError(f"Checkpoint {i}: target_s must be a whole number of seconds")
            if t < 0:
                raise EventError(f"Checkpoint {i}: target_s must be ≥ 0")
        out.append({"name": name, "target_s": t})
    if len(out) == 1:
        raise EventError("Give at least two checkpoints, or none")
    if len(out) > MAX_CHECKPOINTS:
        raise EventError(f"At most {MAX_CHECKPOINTS} checkpoints")
    return out


def checkpoint_times(plan: List[Dict[str, Any]], target_s: float) -> List[float]:
    """Expected seconds for each checkpoint: its own time, or an even share of what the given times
    leave of the target."""
    if not plan:
        return []
    given = sum(cp["target_s"] for cp in plan if cp["target_s"] is not None)
    blank = sum(1 for cp in plan if cp["target_s"] is None)
    share = max(0.0, target_s - given) / blank if blank else 0.0
    return [float(cp["target_s"]) if cp["target_s"] is not None else share for cp in plan]


def _copy_plan(plan: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return [dict(cp) for cp in plan]


# --------------------------------------------------------------------------- records

@dataclass
class Report:
    index: int
    label: str
    session_id: int
    start_ts: float
    finish_ts: float
    active_exact: float
    break_s_within: float
    target_s: int
    assignment_id: str = ""
    # Checkpoints the report was timed with, and the active time at each one reached with the
    # checkpoint key (cumulative seconds) and when. Finish ends the part it was in; any later part is not reached.
    plan: List[Dict[str, Any]] = field(default_factory=list)
    splits: List[float] = field(default_factory=list)
    split_ts: List[float] = field(default_factory=list)

    @property
    def active_s(self) -> int:
        return iround(self.active_exact)

    @property
    def deviation_s(self) -> int:
        return self.active_s - self.target_s

    @property
    def deviation_pct(self) -> float:
        return 100.0 * self.deviation_s / self.target_s

    @property
    def display_label(self) -> str:
        return self.label or str(self.index)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "assignment_id": self.assignment_id,
            "session_id": self.session_id,
            "report_index": self.index,
            "label": self.display_label,
            "start_ts": s_to_iso(self.start_ts),
            "finish_ts": s_to_iso(self.finish_ts),
            "active_s": self.active_s,
            "break_s_within": iround(self.break_s_within),
            "target_s": self.target_s,
            "deviation_s": self.deviation_s,
            "deviation_pct": round(self.deviation_pct, 2),
        }

    def cp_fields(self) -> Dict[str, Any]:
        return _cp_fields(self)

    def checkpoint_rows(self) -> List[Dict[str, Any]]:
        """One row per checkpoint: time spent in it against its expected share, and when it was reached.

        Times are differences of rounded cumulative times, so they add up to ``active_s`` exactly.
        """
        n = len(self.plan)
        if not n:
            return []
        reached = list(self.splits[:n - 1])
        cum = reached + [self.active_exact] * (n - len(reached))
        exp = checkpoint_times(self.plan, self.target_s)
        rows: List[Dict[str, Any]] = []
        prev, exp_at = 0, 0.0
        for k, cp in enumerate(self.plan):
            at = iround(cum[k])
            exp_at += exp[k]
            spent, expected = at - prev, iround(exp[k])
            rows.append({
                "assignment_id": self.assignment_id, "report_index": self.index, "label": self.display_label,
                "checkpoint": k + 1, "name": cp["name"],
                "active_s": spent, "expected_s": expected, "deviation_s": spent - expected,
                "reached_at_s": at, "expected_at_s": iround(exp_at),
                "ended_by": "next part" if k < len(reached) else "finish" if k == len(reached) else "not reached",
            })
            prev = at
        return rows


def _cp_fields(x: Any) -> Dict[str, Any]:
    """The checkpoint fields of a report or the current report, for the browser."""
    return {"plan": _copy_plan(x.plan), "splits": list(x.splits), "split_ts_ms": [t * 1000 for t in x.split_ts]}


@dataclass
class Break:
    """A paused segment of a session. A break is not counted. Overhead is marking work on no report."""
    index: int
    session_id: int
    start_ts: float
    end_ts: Optional[float]
    during_report_index: int
    reason: str = ""
    note: str = ""
    source: str = "user"  # "user", or "gap" when GAP_CLASSIFIED created it
    kind: str = BREAK
    removed_as: str = ""  # set by BREAK_REMOVED: "none" or "report"

    def duration(self, now: Optional[float] = None) -> float:
        end = self.end_ts if self.end_ts is not None else now
        return 0.0 if end is None else max(0.0, end - self.start_ts)

    def to_dict(self, assignment_id: str = "") -> Dict[str, Any]:
        return {
            "assignment_id": assignment_id,
            "session_id": self.session_id,
            "break_index": self.index,
            "kind": self.kind,
            "start_ts": s_to_iso(self.start_ts),
            "end_ts": s_to_iso(self.end_ts),
            "duration_s": iround(self.duration()) if self.end_ts is not None else "",
            "during_report_index": self.during_report_index,
            "reason": self.reason,
            "note": self.note,
        }


@dataclass
class Session:
    id: int
    start_ts: float
    end_ts: Optional[float] = None
    removed_s: float = 0.0  # breaks removed without marking time; not part of the wall time

    def wall(self, now: Optional[float] = None) -> float:
        end = self.end_ts if self.end_ts is not None else now
        return 0.0 if end is None else max(0.0, end - self.start_ts - self.removed_s)


@dataclass
class Current:
    """The in-progress report interval."""
    index: int
    start_ts: Optional[float] = None   # set at the first boundary, a session start or the previous finish
    active_exact: float = 0.0          # active seconds accrued up to `mark`
    mark: Optional[float] = None       # when running: timestamp from which active time accrues
    break_s_within: float = 0.0
    label: str = ""
    # How it became current: "new" (a new report), "picked" (picked up from the set-aside list) or
    # "auto" (picked up automatically when the last new report finished).
    origin: str = "new"
    picked_ts: Optional[float] = None  # when it was picked up
    picked_active: float = 0.0         # its active time at that moment
    plan: List[Dict[str, Any]] = field(default_factory=list)  # checkpoints this report is timed with
    splits: List[float] = field(default_factory=list)         # active time at each checkpoint reached
    split_ts: List[float] = field(default_factory=list)       # when each was reached


@dataclass
class Adjustment:
    """A correction of the current report's elapsed time (REPORT_TIME_ADJUSTED).

    Time removed counts as break time, like the time of a report labelled "error". Time added was not
    timed in any session, so it is reported separately: wall + added = active + break + overhead.
    """
    ts: float
    report_index: int
    session_id: int
    old_s: float  # elapsed time before the correction
    new_s: int

    @property
    def removed_s(self) -> float:
        return max(0.0, self.old_s - self.new_s)

    @property
    def added_s(self) -> float:
        return max(0.0, self.new_s - self.old_s)

    def to_dict(self) -> Dict[str, Any]:
        return {"ts": s_to_iso(self.ts), "report_index": self.report_index, "session_id": self.session_id,
                "old_s": iround(self.old_s), "new_s": self.new_s, "change_s": self.new_s - iround(self.old_s)}


@dataclass
class ParamChange:
    ts: float
    field: str
    old: Any
    new: Any


# --------------------------------------------------------------------------- assignment

@dataclass
class Assignment:
    id: str = ""
    name: str = ""
    course: str = ""
    n_total: int = 0
    target_s: int = 900
    checkpoints: List[Dict[str, Any]] = field(default_factory=list)  # for reports started from now on
    created_ts: Optional[float] = None
    completed_ts: Optional[float] = None
    status: str = IDLE
    reports: List[Report] = field(default_factory=list)
    breaks: List[Break] = field(default_factory=list)
    overhead: List[Break] = field(default_factory=list)
    sessions: List[Session] = field(default_factory=list)
    param_changes: List[ParamChange] = field(default_factory=list)
    cur: Current = field(default_factory=lambda: Current(index=1))
    aside: List[Current] = field(default_factory=list)  # set-aside reports, in report order
    discarded: List[Report] = field(default_factory=list)  # finished reports labelled "error", in removal order
    removed_breaks: List[Break] = field(default_factory=list)  # breaks removed by BREAK_REMOVED, in removal order
    adjustments: List[Adjustment] = field(default_factory=list)  # elapsed-time corrections, in order
    last_ts: Optional[float] = None
    events: List[Dict[str, Any]] = field(default_factory=list)

    # ---- construction

    @classmethod
    def replay(cls, events: Iterable[Dict[str, Any]]) -> "Assignment":
        a = cls()
        for ev in events:
            a.apply(ev)
        return a

    # ---- derived properties

    @property
    def graded(self) -> int:
        return len(self.reports)

    @property
    def remaining(self) -> int:
        return self.n_total - self.graded

    @property
    def open_count(self) -> int:
        """Reports neither finished nor set aside, the current one included."""
        return self.n_total - self.graded - len(self.aside)

    @property
    def open_session(self) -> Optional[Session]:
        if self.sessions and self.sessions[-1].end_ts is None:
            return self.sessions[-1]
        return None

    @property
    def open_break(self) -> Optional[Break]:
        if self.breaks and self.breaks[-1].end_ts is None:
            return self.breaks[-1]
        return None

    @property
    def open_overhead(self) -> Optional[Break]:
        if self.overhead and self.overhead[-1].end_ts is None:
            return self.overhead[-1]
        return None

    @property
    def current_session_id(self) -> int:
        """Open session id, else the most recent session id, else 0."""
        return self.sessions[-1].id if self.sessions else 0

    @property
    def is_completed(self) -> bool:
        return self.status == COMPLETED

    @property
    def in_progress(self) -> bool:
        """A report is in progress. There is something left to grade and timing has begun."""
        return self.remaining > 0 and self.cur.start_ts is not None

    # ---- live quantities at time `now`, in epoch seconds

    def t_cur(self, now: float) -> float:
        t = self.cur.active_exact
        if self.status == RUNNING and self.cur.mark is not None:
            t += max(0.0, now - self.cur.mark)
        return t

    def active_finished(self) -> float:
        return float(sum(r.active_s for r in self.reports))

    def active_aside(self) -> float:
        """Active time already spent on set-aside reports."""
        return sum(x.active_exact for x in self.aside)

    def over_aside(self) -> float:
        """How far set-aside reports are already over target, counted against the balance."""
        return sum(max(0.0, x.active_exact - self.target_s) for x in self.aside)

    def active_total(self, now: float) -> float:
        """A_active = Σt_i + set aside + t_cur. Time after the last report (r = 0) belongs to no report."""
        return self.active_finished() + self.active_aside() + (self.t_cur(now) if self.in_progress else 0.0)

    def wall_total(self, now: Optional[float] = None) -> float:
        return sum(s.wall(now) for s in self.sessions)

    def discarded_total(self, session_id: Optional[int] = None) -> float:
        """Active time of reports labelled "error". It counts as break time."""
        return float(sum(r.active_s for r in self.discarded if session_id is None or r.session_id == session_id))

    def removed_total(self, session_id: Optional[int] = None) -> float:
        """Time taken off reports by elapsed-time corrections. It counts as break time."""
        return sum(x.removed_s for x in self.adjustments if session_id is None or x.session_id == session_id)

    def added_total(self) -> float:
        """Time put on reports by elapsed-time corrections. It is active time outside any session."""
        return sum(x.added_s for x in self.adjustments)

    def break_total(self, now: Optional[float] = None) -> float:
        return sum(b.duration(now) for b in self.breaks) + self.discarded_total() + self.removed_total()

    def overhead_total(self, now: Optional[float] = None) -> float:
        """Marking work not attributed to any report. Not part of budget, balance, pace or ETA."""
        return sum(o.duration(now) for o in self.overhead)

    def on_task_total(self, now: float) -> float:
        """Time actually spent on the assignment: report time plus overhead."""
        return self.active_total(now) + self.overhead_total(now)

    def balance_completed(self) -> int:
        return sum(r.target_s - r.active_s for r in self.reports)

    def balance_live(self, now: float) -> float:
        b = float(self.balance_completed()) - self.over_aside()
        if self.in_progress:
            b -= max(0.0, self.t_cur(now) - self.target_s)
        return b

    def budget_total(self) -> int:
        """Σ T_i over finished reports + r·T. Equals N·T when the target never changed."""
        return sum(r.target_s for r in self.reports) + max(0, self.remaining) * self.target_s

    def budget_remaining(self, now: float) -> float:
        return self.budget_total() - self.active_total(now)

    def pace(self, history: Optional[List[Report]] = None) -> Dict[str, Any]:
        """Per-report pace used for projections (§5.3) and which basis was used."""
        if len(self.reports) >= 3:
            return {"pace_s": statistics.mean(r.active_s for r in self.reports), "basis": "assignment"}
        if history:
            ratio = statistics.mean(r.active_s / r.target_s for r in history)
            return {"pace_s": ratio * self.target_s, "basis": "historical"}
        return {"pace_s": float(self.target_s), "basis": "target"}

    def projected_remaining(self, now: float, history: Optional[List[Report]] = None) -> float:
        r = max(0, self.remaining)
        spent = self.active_aside() + (self.t_cur(now) if self.in_progress else 0.0)
        return max(0.0, r * self.pace(history)["pace_s"] - spent)

    def session_reports(self, session_id: Optional[int] = None) -> List[Report]:
        sid = self.current_session_id if session_id is None else session_id
        return [r for r in self.reports if r.session_id == sid]

    # ---- event application

    def apply(self, ev: Dict[str, Any]) -> None:
        etype = ev.get("event_type")
        if etype not in EVENT_TYPES:
            raise EventError(f"Unknown event type: {etype!r}")
        ts = iso_to_s(ev["timestamp"])
        p = ev.get("payload") or {}

        if self.created_ts is None:
            if etype != ASSIGNMENT_CREATED:
                raise EventError("First event must be ASSIGNMENT_CREATED")
            self._created(ev, ts, p)
        else:
            if etype == ASSIGNMENT_CREATED:
                raise EventError("Assignment already created")
            if self.status == COMPLETED:
                raise EventError("Assignment is completed and read-only")
            if self.last_ts is not None and ts < self.last_ts - _EPS:
                raise EventError("Event timestamp is earlier than the previous event")
            getattr(self, "_" + etype.lower())(ts, p)
        self.last_ts = ts
        self.events.append(ev)

    # ---- helpers

    def _require(self, cond: bool, msg: str) -> None:
        if not cond:
            raise EventError(msg)

    def _accrue(self, ts: float) -> None:
        if self.status == RUNNING and self.cur.mark is not None:
            self.cur.active_exact += max(0.0, ts - self.cur.mark)
            self.cur.mark = ts

    def _close_break(self, end: float) -> None:
        b = self.open_break
        assert b is not None
        end = max(end, b.start_ts)
        b.end_ts = end
        self.cur.break_s_within += end - b.start_ts

    def _close_overhead(self, end: float) -> Break:
        o = self.open_overhead
        assert o is not None
        o.end_ts = max(end, o.start_ts)
        return o

    def _segment(self, kind: str, start: float, end: Optional[float], reason: str = "", note: str = "",
                 source: str = "user") -> Break:
        segs = self.breaks if kind == BREAK else self.overhead
        used = len(segs) + (len(self.removed_breaks) if kind == BREAK else 0)  # a removed break keeps its number
        seg = Break(index=used + 1, session_id=self.current_session_id, start_ts=start, end_ts=end,
                    during_report_index=self.cur.index, reason=reason, note=note, source=source, kind=kind)
        segs.append(seg)
        return seg

    def _end_session(self, end: float) -> None:
        if self.status == RUNNING:
            self._accrue(end)
        elif self.status == ON_BREAK:
            self._close_break(end)
        elif self.status == ON_OVERHEAD:
            self._close_overhead(end)
        s = self.open_session
        assert s is not None
        s.end_ts = max(end, s.start_ts)
        self.cur.mark = None
        self.status = IDLE

    def _next_index(self) -> int:
        """The number for a new report: one past every number used by a finished or set-aside report.

        Removed ("error") reports don't count, so the report started after one is removed takes its
        number, and the current number stays at graded + set aside + 1.
        """
        used = [r.index for r in self.reports] + [x.index for x in self.aside]
        return max(used + [0]) + 1

    def _discard(self, r: Report) -> None:
        """Remove a finished report labelled "error"."""
        self.reports.remove(r)
        self.discarded.append(r)

    def _last_finished(self) -> Optional[Report]:
        """The report undo reopens: the most recently finished one, removed or not."""
        cands = self.reports[-1:] + self.discarded
        return max(cands, key=lambda r: r.finish_ts) if cands else None

    def _park(self, c: Current) -> None:
        """Put a report on the set-aside list, keeping its time and label."""
        c.mark = None
        c.origin, c.picked_ts, c.picked_active = "picked", None, 0.0
        self.aside.append(c)
        self.aside.sort(key=lambda x: x.index)

    def _pick(self, c: Current, ts: float, origin: str) -> None:
        """Make a set-aside report current, timing from `ts`."""
        self.aside.remove(c)
        c.mark, c.origin, c.picked_ts, c.picked_active = ts, origin, ts, c.active_exact
        self.cur = c

    def _untouched(self, c: Current) -> bool:
        """A new report with only a few seconds on it and nothing else: dropped rather than set aside."""
        return (c.origin == "new" and not c.label and c.active_exact < UNTOUCHED_S and c.break_s_within == 0
                and not c.splits and not self._has_segments(c.index))

    def _has_segments(self, index: int) -> bool:
        """A break (removed or not), overhead or time correction was recorded while this report was current."""
        return (any(b.during_report_index == index for b in self._segments())
                or any(x.report_index == index for x in self.adjustments))

    def _segments(self) -> List[Break]:
        """Every break and overhead segment, removed breaks included."""
        return self.breaks + self.overhead + self.removed_breaks

    def _break_owner(self, b: Break) -> Any:
        """The report a break interrupted: the current, a set-aside, a finished or a removed report, or None.

        A removed ("error") report's number can be used again, so the break's start time picks between them.
        """
        k, t = b.during_report_index, b.start_ts
        cands: List[Any] = [self.cur] + self.aside
        for c in cands:
            if c.index == k and (c.start_ts is None or c.start_ts <= t + _EPS):
                return c
        for r in self.reports + self.discarded:
            if r.index == k and r.start_ts <= t + _EPS and t <= r.finish_ts + _EPS:
                return r
        return None

    def _mark_target(self, b: Break) -> Any:
        """Where a removed break's time can go as active time, or None if it was not during a report."""
        owner = self._break_owner(b)
        if owner is self.cur:
            return owner if self.in_progress else None
        if any(r is owner for r in self.discarded):
            return None
        return owner

    def _new_current(self, index: int, ts: float) -> Current:
        """A new report, timed from `ts`, with the assignment's checkpoints."""
        return Current(index=index, start_ts=ts, mark=ts, plan=_copy_plan(self.checkpoints))

    def _checkpoint_after(self, ts: float) -> bool:
        """The current report reached a checkpoint at or after `ts`."""
        return bool(self.cur.split_ts) and self.cur.split_ts[-1] >= ts

    @staticmethod
    def _int(p: Dict[str, Any], key: str, minimum: int) -> int:
        try:
            v = int(p[key])
        except (KeyError, TypeError, ValueError):
            raise EventError(f"{key} must be an integer")
        if v < minimum:
            raise EventError(f"{key} must be ≥ {minimum}")
        return v

    # ---- handlers

    def _created(self, ev: Dict[str, Any], ts: float, p: Dict[str, Any]) -> None:
        name = str(p.get("name", "")).strip()
        self._require(bool(name), "name is required")
        self.id = str(ev.get("assignment_id", ""))
        self.name = name
        self.course = str(p.get("course", "") or "").strip()
        self.n_total = self._int(p, "n_total", 1)
        self.target_s = self._int(p, "target_s", 1) if "target_s" in p else 900
        self.checkpoints = parse_checkpoints(p.get("checkpoints"))
        self.cur.plan = _copy_plan(self.checkpoints)
        self.created_ts = ts

    def _param_changed(self, ts: float, p: Dict[str, Any]) -> None:
        changed = False
        if "n_total" in p:
            n = self._int(p, "n_total", 1)
            self._require(n >= self.graded, f"N cannot be less than the number graded ({self.graded})")
            if self.aside:
                least = self.graded + len(self.aside) + 1
                self._require(n >= least, f"N cannot be less than graded + set aside + the current report ({least})")
            if n != self.n_total:
                self.param_changes.append(ParamChange(ts, "n_total", self.n_total, n))
                self.n_total, changed = n, True
        if "target_s" in p:
            t = self._int(p, "target_s", 1)
            if t != self.target_s:
                self.param_changes.append(ParamChange(ts, "target_s", self.target_s, t))
                self.target_s, changed = t, True
        for key in ("name", "course"):
            if key in p:
                v = str(p[key] or "").strip()
                self._require(key != "name" or bool(v), "name is required")
                if v != getattr(self, key):
                    self.param_changes.append(ParamChange(ts, key, getattr(self, key), v))
                    setattr(self, key, v)
                    changed = True
        if "checkpoints" in p:
            cps = parse_checkpoints(p["checkpoints"])
            if cps != self.checkpoints:
                self.param_changes.append(ParamChange(ts, "checkpoints", self.checkpoints, cps))
                self.checkpoints, changed = cps, True
                # Reports that have reached a checkpoint keep the checkpoints they were timed with.
                for x in [self.cur] + self.aside:
                    if not x.splits:
                        x.plan = _copy_plan(cps)
        self._require(changed, "PARAM_CHANGED changes nothing")

    def _session_start(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == IDLE, "A session is already active")
        self.sessions.append(Session(id=len(self.sessions) + 1, start_ts=ts))
        if self.cur.start_ts is None:
            self.cur.start_ts = ts
        self.cur.mark = ts
        self.status = RUNNING

    def _session_end(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status in (RUNNING, ON_BREAK, ON_OVERHEAD), "No active session")
        self._end_session(ts)

    def _break_start(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status != ON_OVERHEAD, "End overhead before pausing")
        self._require(self.status == RUNNING, "Can only pause while timing")
        self._accrue(ts)
        self._segment(BREAK, ts, None, str(p.get("reason", "") or ""), str(p.get("note", "") or ""))
        self.cur.mark = None
        self.status = ON_BREAK

    def _break_end(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == ON_BREAK, "Not on a break")
        b = self.open_break
        self._close_break(ts)
        if p.get("reason"):
            b.reason = str(p["reason"])
        if p.get("note"):
            b.note = str(p["note"])
        self.cur.mark = ts
        self.status = RUNNING

    def _overhead_start(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == RUNNING, "Overhead can only start while timing (not on break)")
        self._accrue(ts)
        self._segment(OVERHEAD, ts, None, str(p.get("reason", "") or ""), str(p.get("note", "") or ""))
        self.cur.mark = None
        self.status = ON_OVERHEAD

    def _overhead_end(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == ON_OVERHEAD, "No overhead in progress")
        o = self._close_overhead(ts)
        if p.get("reason"):
            o.reason = str(p["reason"])
        if p.get("note"):
            o.note = str(p["note"])
        self.cur.mark = ts
        self.status = RUNNING

    def _report_finished(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == RUNNING, "Finish is only available while timing (not on break)")
        self._require(self.remaining > 0, "All reports are graded — increase N or complete the assignment")
        self._accrue(ts)
        c = self.cur
        label = str(p.get("label") or c.label or "").strip()
        self.reports.append(Report(
            index=c.index, label=label, session_id=self.current_session_id,
            start_ts=c.start_ts if c.start_ts is not None else ts, finish_ts=ts,
            active_exact=c.active_exact, break_s_within=c.break_s_within,
            target_s=self.target_s, assignment_id=self.id,
            plan=c.plan, splits=list(c.splits), split_ts=list(c.split_ts),
        ))
        if is_error_label(label):
            self._discard(self.reports[-1])
        if self.open_count >= 1:
            self.cur = self._new_current(self._next_index(), ts)
        elif self.aside:  # no new report left: carry on with the first set-aside one
            self._pick(self.aside[0], ts, "auto")
        else:
            self.cur = self._new_current(c.index + 1, ts)

    def _report_undone(self, ts: float, p: Dict[str, Any]) -> None:
        last = self._last_finished()
        self._require(last is not None, "Nothing to undo")
        # Undo takes back the latest action first, so a checkpoint reached since the finish goes first.
        self._require(not self._checkpoint_after(last.finish_ts), "Undo the last checkpoint first")
        self._accrue(ts)
        if any(r is last for r in self.discarded):  # reopened without the "error" label, so finishing it again keeps it
            self.discarded.remove(last)
            last.label = ""
        else:
            self.reports.pop()
        c = self.cur
        if c.origin == "new" and c.start_ts is not None and abs(c.start_ts - last.finish_ts) <= _EPS:
            # The report that finish started: its time was really the undone report's.
            for b in self._segments():
                if b.during_report_index == c.index:
                    b.during_report_index = last.index
            for x in self.adjustments:
                if x.report_index == c.index:
                    x.report_index = last.index
            self.cur = Current(
                index=last.index, start_ts=last.start_ts,
                active_exact=last.active_exact + c.active_exact, mark=c.mark,
                break_s_within=last.break_s_within + c.break_s_within,
                label=last.label or c.label,
                plan=last.plan, splits=list(last.splits), split_ts=list(last.split_ts),
            )
            return
        # A picked-up or set-aside-started report goes (back) to the set-aside list. If finishing picked it
        # up automatically, the time since then was still the undone report's.
        extra = 0.0
        if c.origin == "auto" and c.picked_ts is not None and abs(c.picked_ts - last.finish_ts) <= _EPS:
            extra = c.active_exact - c.picked_active
            c.active_exact = c.picked_active
        mark = c.mark
        self._park(c)
        self.cur = Current(
            index=last.index, start_ts=last.start_ts, active_exact=last.active_exact + extra,
            mark=None if mark is None else ts, break_s_within=last.break_s_within, label=last.label,
            plan=last.plan, splits=list(last.splits), split_ts=list(last.split_ts),
        )

    def _checkpoint_reached(self, ts: float, p: Dict[str, Any]) -> None:
        """The current part of the current report is done; the next one starts. Finish ends the last part."""
        self._require(self.status == RUNNING, "Next part is only available while timing (not on break)")
        self._require(self.in_progress, "No report in progress")
        c = self.cur
        n = len(c.plan)
        self._require(n >= 2, "This report has no checkpoints")
        if p.get("report_index") not in (None, ""):
            idx = self._int(p, "report_index", 1)
            self._require(idx == c.index, f"Report #{idx} is not the current report")
        k = len(c.splits) + 1
        if p.get("checkpoint") not in (None, ""):
            self._require(self._int(p, "checkpoint", 1) == k, f"The current part is {k}")
        self._require(k < n, "This is the last part; Finish records it")
        self._accrue(ts)
        c.splits.append(c.active_exact)
        c.split_ts.append(ts)

    def _checkpoint_undone(self, ts: float, p: Dict[str, Any]) -> None:
        """Take back the current report's last checkpoint. Its time goes back to the part before it."""
        self._require(bool(self.cur.splits), "No checkpoint to undo")
        self._accrue(ts)
        self.cur.splits.pop()
        self.cur.split_ts.pop()

    def _report_set_aside(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == RUNNING, "Set aside is only available while timing")
        self._require(self.open_count >= 2, "No other report left to start; pick up a set-aside report or finish this one")
        self._accrue(ts)
        self._park(self.cur)
        self.cur = self._new_current(self._next_index(), ts)

    def _report_picked_up(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status == RUNNING, "Pick up is only available while timing")
        idx = self._int(p, "report_index", 1)
        target = next((x for x in self.aside if x.index == idx), None)
        self._require(target is not None, f"Report #{idx} is not set aside")
        self._accrue(ts)
        c = self.cur
        if self._untouched(c):
            target.active_exact += c.active_exact
        else:
            self._park(c)
        self._pick(target, ts, "picked")

    def _report_time_adjusted(self, ts: float, p: Dict[str, Any]) -> None:
        """Set the current report's elapsed time, for example after forgetting to pause or to start.

        The new value applies at `ts`; when running, the timer carries on from it.
        """
        self._require(self.status in (RUNNING, ON_BREAK) and self.in_progress,
                      "The elapsed time can be corrected only while a report is timed or paused")
        idx = self._int(p, "report_index", 1)
        self._require(idx == self.cur.index, f"Report #{idx} is not the current report")
        new = self._int(p, "elapsed_s", 0)
        self._accrue(ts)
        c = self.cur
        self.adjustments.append(Adjustment(ts=ts, report_index=c.index, session_id=self.current_session_id,
                                           old_s=c.active_exact, new_s=new))
        c.active_exact = float(new)
        # After an automatic pick up, undo hands the time since then to the undone report. A correction
        # applies to that time first, so undo never hands over a negative amount.
        c.picked_active = min(c.picked_active, c.active_exact)

    def _find_report(self, p: Dict[str, Any]) -> Report:
        idx = self._int(p, "report_index", 1)
        for r in self.reports:
            if r.index == idx:
                return r
        raise EventError(f"No finished report #{idx}")

    def _report_excluded(self, ts: float, p: Dict[str, Any]) -> None:
        pass  # The exclude feature was removed; the event is kept so old events logs still load.

    def _report_labeled(self, ts: float, p: Dict[str, Any]) -> None:
        label = str(p.get("label", "") or "").strip()
        if p.get("report_index") in (None, "", "current"):
            self.cur.label = label
        else:
            r = self._find_report(p)
            r.label = label
            if is_error_label(label):
                self._discard(r)

    def _gap_classified(self, ts: float, p: Dict[str, Any]) -> None:
        self._require(self.status in (RUNNING, ON_BREAK, ON_OVERHEAD), "No active session to classify a gap in")
        cls = p.get("classification")
        self._require(cls in GAP_CLASSES, f"classification must be one of {GAP_CLASSES}")
        try:
            gs = iso_to_s(p["gap_start"])
        except (KeyError, TypeError, ValueError):
            raise EventError("gap_start must be an ISO timestamp")
        self._require(self.last_ts is None or gs >= self.last_ts - _EPS, "gap_start precedes the last event")
        self._require(gs <= ts + _EPS, "gap_start is after the classification time")
        gs = min(max(gs, self.last_ts or gs), ts)

        reason, note = str(p.get("reason", "") or "other"), str(p.get("note", "") or "unrecorded gap")
        if cls == "active":
            # A break or overhead actually ended at the last event; RUNNING already counts the gap.
            if self.status in (ON_BREAK, ON_OVERHEAD):
                if self.status == ON_BREAK:
                    self._close_break(gs)
                else:
                    self._close_overhead(gs)
                self.cur.mark = gs
                self.status = RUNNING
        elif cls == "break":
            if self.status == RUNNING:
                self._accrue(gs)
                self._segment(BREAK, gs, ts, reason, note, source="gap")
                self.cur.break_s_within += ts - gs
                self.cur.mark = ts
            elif self.status == ON_OVERHEAD:  # away during overhead, so record the break, then resume overhead
                o = self._close_overhead(gs)
                self._segment(BREAK, gs, ts, reason, note, source="gap")
                self.cur.break_s_within += ts - gs
                self._segment(OVERHEAD, ts, None, o.reason, o.note)
            # ON_BREAK: the break continues.
        elif cls == "overhead":
            if self.status in (RUNNING, ON_BREAK):  # the gap was overhead work; then resume the report
                if self.status == RUNNING:
                    self._accrue(gs)
                else:
                    self._close_break(gs)
                self._segment(OVERHEAD, gs, ts, str(p.get("reason", "") or ""), note, source="gap")
                self.cur.mark = ts
                self.status = RUNNING
            # ON_OVERHEAD: the overhead continues.
        else:  # session_end at the last event
            self._end_session(gs)

    def _break_removed(self, ts: float, p: Dict[str, Any]) -> None:
        """Remove a break recorded in error. The BREAK_START and BREAK_END events stay in the log.

        "none": the break's time leaves the session's wall time, as if the session had stopped while it lasted.
        An open break is removed by ending the session when it started.
        "report": the time counts as active time on the report the break interrupted.
        """
        idx = self._int(p, "break_index", 1)
        b = next((x for x in self.breaks if x.index == idx), None)
        self._require(b is not None, f"No break #{idx}")
        how = p.get("count_as")
        self._require(how in REMOVE_MODES, f"count_as must be one of {REMOVE_MODES}")
        if b.end_ts is None:
            self._require(how == "none", "An open break can only be removed by ending the session when it started")
            self._end_session(b.start_ts)  # closes the break with no length
        else:
            d = b.duration()
            owner = self._break_owner(b)
            if how == "none":
                self.sessions[b.session_id - 1].removed_s += d
            else:
                target = self._mark_target(b)
                self._require(target is not None, f"Break #{idx} was not during a report that can take its time")
                target.active_exact += d
            if owner is not None:
                owner.break_s_within = max(0.0, owner.break_s_within - d)
        self.breaks.remove(b)
        b.removed_as = how
        self.removed_breaks.append(b)

    def _assignment_completed(self, ts: float, p: Dict[str, Any]) -> None:
        if self.status in (RUNNING, ON_BREAK, ON_OVERHEAD):
            self._end_session(ts)
        if p.get("set_n_to_graded") and self.graded >= 1 and self.graded != self.n_total:
            self.param_changes.append(ParamChange(ts, "n_total", self.n_total, self.graded))
            self.n_total = self.graded
        self.completed_ts = ts
        self.cur.mark = None
        self.status = COMPLETED

    # ---- snapshot for the browser

    def snapshot(self, now: float, history: Optional[List[Report]] = None) -> Dict[str, Any]:
        """Everything the UI needs. The browser works out live values from the *_ms anchors."""
        ob, oo, os_ = self.open_break, self.open_overhead, self.open_session
        closed_wall = sum(s.wall() for s in self.sessions if s.end_ts is not None)
        closed_break = sum(b.duration() for b in self.breaks if b.end_ts is not None)
        closed_overhead = sum(o.duration() for o in self.overhead if o.end_ts is not None)
        sid = self.current_session_id
        pace = self.pace(history)
        last_ev = self.events[-1] if self.events else None
        sess = self.sessions[-1] if self.sessions else None
        last_fin = self._last_finished()
        return {
            "id": self.id, "name": self.name, "course": self.course,
            "n_total": self.n_total, "target_s": self.target_s, "status": self.status,
            "checkpoints": _copy_plan(self.checkpoints),
            "created_ts": s_to_iso(self.created_ts), "completed_ts": s_to_iso(self.completed_ts),
            "graded": self.graded, "remaining": self.remaining,
            "in_progress": self.in_progress,
            "current": {
                "index": self.cur.index, "label": self.cur.label,
                "started": self.cur.start_ts is not None,
                "active_s_at_mark": self.cur.active_exact,
                "mark_ms": None if self.cur.mark is None or self.status != RUNNING else self.cur.mark * 1000,
                "origin": self.cur.origin, "picked_active_s": self.cur.picked_active,
                "merge_on_undo": last_fin is not None and self.cur.origin == "new" and self.cur.start_ts is not None
                and abs(self.cur.start_ts - last_fin.finish_ts) <= _EPS,
                "untouched_ok": not self._has_segments(self.cur.index),
                **_cp_fields(self.cur),
            },
            "aside": [{"index": x.index, "label": x.label, "active_s": x.active_exact,
                       "break_s_within": x.break_s_within, **_cp_fields(x)} for x in self.aside],
            "open_count": self.open_count,
            "open_break": None if ob is None else {
                "index": ob.index, "start_ms": ob.start_ts * 1000, "reason": ob.reason, "note": ob.note,
                "during_report_index": ob.during_report_index},
            "open_overhead": None if oo is None else {
                "index": oo.index, "start_ms": oo.start_ts * 1000, "reason": oo.reason, "note": oo.note,
                "during_report_index": oo.during_report_index},
            "open_session": None if os_ is None else {"id": os_.id, "start_ms": os_.start_ts * 1000,
                                                      "removed_s": os_.removed_s},
            "closed": {
                "wall_s": closed_wall, "break_s": closed_break + self.discarded_total() + self.removed_total(),
                "break_count": len(self.breaks), "active_finished_s": self.active_finished(),
                "overhead_s": closed_overhead, "overhead_count": len(self.overhead),
                "aside_active_s": self.active_aside(), "added_s": self.added_total(),
            },
            "balance_completed_s": self.balance_completed(),
            "balance_aside_s": -self.over_aside(),
            "budget_total_s": self.budget_total(),
            "pace_s": pace["pace_s"], "pace_basis": pace["basis"],
            "stats": {
                "session": deviation_stats(self.session_reports()),
                "session_id": sid,
                "session_break_s": sum(b.duration() for b in self.breaks
                                       if b.session_id == sid and b.end_ts is not None)
                + self.discarded_total(sid) + self.removed_total(sid),
                "session_overhead_s": sum(o.duration() for o in self.overhead
                                          if o.session_id == sid and o.end_ts is not None),
                "session_wall_closed_s": 0.0 if sess is None or sess.end_ts is None else sess.wall(),
                "assignment": deviation_stats(self.reports),
                "historical": deviation_stats(history or []),
            },
            "reports": [{**r.to_dict(), **r.cp_fields()} for r in self.reports],
            "discarded": [{**r.to_dict(), **r.cp_fields()} for r in self.discarded],
            "adjustments": [x.to_dict() for x in self.adjustments],
            # can_mark: the break can be removed with its time counted on the report it interrupted
            "breaks": [dict(b.to_dict(self.id), can_mark=self._mark_target(b) is not None) for b in self.breaks],
            "removed_breaks": [dict(b.to_dict(self.id), count_as=b.removed_as) for b in self.removed_breaks],
            "overhead": [o.to_dict(self.id) for o in self.overhead],
            "sessions": [{"id": s.id, "start_ts": s_to_iso(s.start_ts), "end_ts": s_to_iso(s.end_ts),
                          "wall_s": iround(s.wall()) if s.end_ts is not None else None}
                         for s in self.sessions],
            "param_changes": [{"ts": s_to_iso(c.ts), "field": c.field, "old": c.old, "new": c.new}
                              for c in self.param_changes],
            "last_event": None if last_ev is None else {
                "event_id": last_ev.get("event_id"), "event_type": last_ev["event_type"],
                "timestamp": last_ev["timestamp"], "ts_ms": iso_to_s(last_ev["timestamp"]) * 1000},
        }


# --------------------------------------------------------------------------- statistics

def deviation_stats(reports: Iterable[Report]) -> Dict[str, Any]:
    """§5.4 statistics over finished reports."""
    rs = list(reports)
    n = len(rs)
    if n == 0:
        return {"count": 0, "mean_dev_s": None, "mad_s": None, "mean_dev_pct": None, "on_target_rate": None}
    devs = [r.deviation_s for r in rs]
    return {
        "count": n,
        "mean_dev_s": statistics.mean(devs),
        "mad_s": statistics.mean(abs(d) for d in devs),
        "mean_dev_pct": statistics.mean(r.deviation_pct for r in rs),
        "on_target_rate": sum(1 for r in rs if r.active_s <= r.target_s) / n,
    }


def duration_stats(values: List[float]) -> Dict[str, Any]:
    """Count, mean, median, sample SD, min, max, quartiles and IQR (§5.5)."""
    n = len(values)
    out: Dict[str, Any] = {"count": n, "mean": None, "median": None, "std": None,
                           "min": None, "max": None, "q1": None, "q3": None, "iqr": None}
    if n == 0:
        return out
    out.update(mean=statistics.mean(values), median=statistics.median(values),
               min=min(values), max=max(values))
    if n >= 2:
        out["std"] = statistics.stdev(values)
        q1, _, q3 = statistics.quantiles(values, n=4, method="inclusive")
        out.update(q1=q1, q3=q3, iqr=q3 - q1)
    else:
        out.update(std=0.0, q1=values[0], q3=values[0], iqr=0.0)
    return out


def overhead_share(assignments: Iterable[Assignment]) -> Dict[str, Any]:
    """Overhead divided by on-task time, pooled across assignments that recorded overhead.

    Assignments without any overhead are skipped. Most of them predate overhead tracking, and
    including them would pull the historical share towards zero.
    """
    oh = on_task = 0.0
    n = 0
    for x in assignments:
        o = x.overhead_total(x.last_ts)
        if o <= 0:
            continue
        t = x.active_finished() + x.active_aside() + (x.cur.active_exact if x.in_progress else 0.0) + o
        oh, on_task, n = oh + o, on_task + t, n + 1
    return {"assignments": n, "overhead_s": oh, "on_task_s": on_task,
            "ratio": (oh / on_task) if on_task > 0 else None}


def checkpoint_summary(reports: Iterable[Report]) -> Dict[str, Any]:
    """Mean time per checkpoint over the reports timed with checkpoints, against its share of
    the target. Checkpoints are matched by name, in the order they first appear."""
    groups: Dict[str, Dict[str, Any]] = {}
    n = 0
    for r in reports:
        if not r.plan:
            continue
        n += 1
        for row in r.checkpoint_rows():
            g = groups.setdefault(row["name"], {"name": row["name"], "times": [], "expected": [], "shares": [],
                                                "on_time": 0})
            g["times"].append(row["active_s"])
            g["expected"].append(row["expected_s"])
            g["shares"].append(row["expected_s"] / r.target_s)
            g["on_time"] += row["reached_at_s"] <= row["expected_at_s"]
    total = sum(statistics.mean(g["times"]) for g in groups.values())
    rows = []
    for g in groups.values():
        mean_s, exp_s = statistics.mean(g["times"]), statistics.mean(g["expected"])
        rows.append({
            "name": g["name"], "count": len(g["times"]), "mean_s": mean_s, "expected_s": exp_s,
            "diff_s": mean_s - exp_s, "share_of_time": (mean_s / total) if total > 0 else None,
            "share_of_target": statistics.mean(g["shares"]), "on_time_rate": g["on_time"] / len(g["times"]),
        })
    return {"reports": n, "rows": rows}


def summary_stats(a: Assignment, history: Optional[List[Report]] = None,
                  history_assignments: Optional[List[Assignment]] = None) -> Dict[str, Any]:
    """All figures for the completion summary (§5.5, §8). `history` excludes `a` itself.

    `history_assignments`, the other completed assignments, gives the historical overhead share.
    """
    history = [r for r in (history or []) if r.assignment_id != a.id]
    hist_a = [x for x in (history_assignments or []) if x.id != a.id]
    times = [float(r.active_s) for r in a.reports]
    wall, brk = a.wall_total(), a.break_total()
    active = a.active_finished() + a.active_aside() + (a.cur.active_exact if a.in_progress else 0.0)

    breaks = [b for b in a.breaks if b.end_ts is not None]
    durations = [b.duration() for b in breaks]
    overhead = [o for o in a.overhead if o.end_ts is not None]
    oh_durations = [o.duration() for o in overhead]
    oh_total = sum(oh_durations)
    on_task = active + oh_total
    by_reason: Dict[str, List[float]] = {}
    for o in overhead:
        by_reason.setdefault(o.reason or "", []).append(o.duration())

    sessions = []
    for s in a.sessions:
        srs = a.session_reports(s.id)
        sessions.append({
            "session_id": s.id, "date": local_date(s.start_ts),
            "start_ts": s_to_iso(s.start_ts), "end_ts": s_to_iso(s.end_ts),
            "wall_s": s.wall(), "reports": len(srs),
            "mean_report_s": statistics.mean(r.active_s for r in srs) if srs else None,
            "break_s": sum(b.duration() for b in breaks if b.session_id == s.id) + a.discarded_total(s.id)
            + a.removed_total(s.id),
            "break_count": sum(1 for b in breaks if b.session_id == s.id),
            "overhead_s": sum(o.duration() for o in overhead if o.session_id == s.id),
        })

    half = len(times) // 2
    first = times[:half]
    second = times[len(times) - half:] if half else []

    dev_a = deviation_stats(a.reports)
    dev_h = deviation_stats(history)
    diff_pct = (dev_a["mean_dev_pct"] - dev_h["mean_dev_pct"]
                if dev_a["mean_dev_pct"] is not None and dev_h["mean_dev_pct"] is not None else None)

    # cumulative balance by report index, for the charts
    cum, cum_balance = 0, []
    for r in a.reports:
        cum += r.target_s - r.active_s
        cum_balance.append(cum)

    first_ts = a.sessions[0].start_ts if a.sessions else a.created_ts
    last_ts = (a.sessions[-1].end_ts or a.last_ts) if a.sessions else a.completed_ts
    return {
        "assignment_id": a.id, "name": a.name, "course": a.course,
        "created_ts": s_to_iso(a.created_ts), "completed_ts": s_to_iso(a.completed_ts),
        "date_from": local_date(first_ts) if first_ts else "",
        "date_to": local_date(last_ts) if last_ts else "",
        "n_total": a.n_total, "graded": a.graded,
        "target_s": a.target_s,
        "target_changes": [{"ts": s_to_iso(c.ts), "old": c.old, "new": c.new}
                           for c in a.param_changes if c.field == "target_s"],
        "n_changes": [{"ts": s_to_iso(c.ts), "old": c.old, "new": c.new}
                      for c in a.param_changes if c.field == "n_total"],
        "sessions_count": len(a.sessions),
        "wall_s": wall, "active_s": active, "break_s": brk,
        "overhead_s": oh_total, "on_task_s": on_task,
        "budget_s": a.budget_total(), "budget_minus_active_s": a.budget_total() - active,
        "final_balance_s": a.balance_completed(),
        "durations": duration_stats(times),
        "deviation": dev_a,
        "historical_deviation": dev_h,
        "historical_assignments": len({r.assignment_id for r in history}),
        "diff_mean_dev_pct_vs_hist": diff_pct,
        "breaks": {
            "count": len(breaks), "total_s": sum(durations),
            "mean_s": statistics.mean(durations) if durations else None,
            "longest_s": max(durations) if durations else None,
            "ratio_to_wall": (brk / wall) if wall > 0 else None,
        },
        "overhead": {
            "count": len(overhead), "total_s": oh_total,
            "mean_s": statistics.mean(oh_durations) if oh_durations else None,
            "longest_s": max(oh_durations) if oh_durations else None,
            "ratio_to_on_task": (oh_total / on_task) if on_task > 0 else None,
            "by_reason": sorted(({"reason": k, "count": len(v), "total_s": sum(v)} for k, v in by_reason.items()),
                                key=lambda r: -r["total_s"]),
            "historical": overhead_share(hist_a),
        },
        "sessions": sessions,
        "first_half_mean_s": statistics.mean(first) if first else None,
        "second_half_mean_s": statistics.mean(second) if second else None,
        "half_change_s": (statistics.mean(second) - statistics.mean(first)) if first and second else None,
        "remaining": a.remaining,
        "discarded": [{"report_index": r.index, "active_s": r.active_s} for r in a.discarded],
        "adjustments": [x.to_dict() for x in a.adjustments],
        "added_s": a.added_total(), "removed_s": a.removed_total(),
        "set_aside": [{"report_index": x.index, "label": x.label, "active_s": iround(x.active_exact)} for x in a.aside],
        "cumulative_balance": cum_balance,
        "checkpoints": checkpoint_summary(a.reports),
        "report_rows": [r.to_dict() for r in a.reports],
        "break_rows": [b.to_dict(a.id) for b in breaks],
        "removed_break_rows": [dict(b.to_dict(a.id), count_as=b.removed_as) for b in a.removed_breaks],
        "overhead_rows": [o.to_dict(a.id) for o in overhead],
    }
