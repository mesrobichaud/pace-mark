"""Durable CSV store (design doc §7.3).

Layout under the data directory:

    data/
      settings.json                 UI settings and the active assignment
      assignments.csv               cumulative index, one row per assignment
      <assignment_id>/              assignment_id = YYYY-MM-DD_<slug>
        <assignment_id>_events.csv  canonical append-only event log
        <assignment_id>_reports.csv derived, rewritten after every event
        <assignment_id>_breaks.csv  derived, rewritten after every event (breaks and overhead)
        <assignment_id>_checkpoints.csv  derived, one row per checkpoint of each finished report;
                                    only for assignments with checkpoints
        <assignment_id>_summary.md  generated on completion or on request
        <assignment_id>_summary.html
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import engine
from .engine import Assignment, EventError, Report, deviation_stats, iround
from .timeutil import iso_to_s, local_date, ms_to_iso, now_ms, s_to_iso

EVENT_COLUMNS = ["event_id", "assignment_id", "session_id", "timestamp", "event_type", "payload"]
REPORT_COLUMNS = ["assignment_id", "session_id", "report_index", "label", "start_ts", "finish_ts",
                  "active_s", "break_s_within", "target_s", "deviation_s", "deviation_pct"]
BREAK_COLUMNS = ["assignment_id", "session_id", "break_index", "kind", "start_ts", "end_ts", "duration_s",
                 "during_report_index", "reason", "note"]
CHECKPOINT_COLUMNS = ["assignment_id", "report_index", "label", "checkpoint", "name", "active_s", "expected_s",
                      "deviation_s", "reached_at_s", "expected_at_s", "ended_by"]
ASSIGNMENT_COLUMNS = ["assignment_id", "name", "course", "created_ts", "completed_ts", "n_total",
                      "n_graded", "target_s", "sessions", "wall_s", "active_s", "break_s",
                      "overhead_s", "mean_report_s", "mean_deviation_s", "mean_deviation_pct", "mad_s", "on_target_rate"]

DEFAULT_SETTINGS: Dict[str, Any] = {
    "active_assignment_id": None,
    "warn_ratio": 0.8,          # §6.3 warning threshold as a fraction of T
    "over_ratio": 1.0,          # §6.3 over threshold as a fraction of T
    "audio_cue": False,         # single cue when t_cur reaches T
    "wake_lock": True,          # NFR-6
    "gap_prompt_s": 60,         # FR-18: prompt when the page was gone longer than this
    "idle_prompt_min": 10,      # issue #6: ask about time away after this long without input; 0 = off
    "break_check_min": 5,       # issue #6: "Still on break?" banner after this long on a break; 0 = off
    "break_check_tone": False,  # soft tone when that banner appears
}


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:60] or "assignment"


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _csv_text(columns: List[str], rows: List[Dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore", lineterminator="\n")
    w.writeheader()
    for row in rows:
        w.writerow({k: _cell(row.get(k)) for k in columns})
    return buf.getvalue()


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return round(v, 4)
    return v


def parse_events_csv(text: str) -> List[Dict[str, Any]]:
    events = []
    reader = csv.DictReader(io.StringIO(text))
    missing = set(EVENT_COLUMNS) - set(reader.fieldnames or [])
    if missing:
        raise EventError(f"events.csv is missing columns: {', '.join(sorted(missing))}")
    for row in reader:
        try:
            payload = json.loads(row["payload"]) if row["payload"] else {}
        except json.JSONDecodeError as e:
            raise EventError(f"Bad payload JSON in event {row.get('event_id')}: {e}")
        events.append({
            "event_id": int(row["event_id"]),
            "assignment_id": row["assignment_id"],
            "session_id": int(row["session_id"] or 0),
            "timestamp": row["timestamp"],
            "event_type": row["event_type"],
            "payload": payload,
        })
    return events


def has_checkpoints(a: Assignment) -> bool:
    """The assignment has checkpoints now, or had them for a finished report."""
    return bool(a.checkpoints) or any(r.plan for r in a.reports)


def assignment_row(a: Assignment) -> Dict[str, Any]:
    d = deviation_stats(a.reports)
    times = [r.active_s for r in a.reports]
    return {
        "assignment_id": a.id, "name": a.name, "course": a.course,
        "created_ts": s_to_iso(a.created_ts), "completed_ts": s_to_iso(a.completed_ts),
        "n_total": a.n_total, "n_graded": a.graded,
        "target_s": a.target_s, "sessions": len(a.sessions),
        "wall_s": iround(a.wall_total(a.last_ts)), "active_s": iround(a.active_total(a.last_ts or 0)),
        "break_s": iround(a.break_total(a.last_ts)),
        "overhead_s": iround(a.overhead_total(a.last_ts)),
        "mean_report_s": round(sum(times) / len(times), 2) if times else None,
        "mean_deviation_s": None if d["mean_dev_s"] is None else round(d["mean_dev_s"], 2),
        "mean_deviation_pct": None if d["mean_dev_pct"] is None else round(d["mean_dev_pct"], 2),
        "mad_s": None if d["mad_s"] is None else round(d["mad_s"], 2),
        "on_target_rate": None if d["on_target_rate"] is None else round(d["on_target_rate"], 4),
    }


class Store:
    """Owns the data directory. All public methods are thread-safe."""

    def __init__(self, data_dir: Path):
        self.dir = Path(data_dir)
        self.dir.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.assignments: Dict[str, Assignment] = {}
        self.load_errors: Dict[str, str] = {}
        self.summary_errors: Dict[str, str] = {}
        self._seen_uids: Dict[str, set] = {}
        self.settings = dict(DEFAULT_SETTINGS)
        self._load_settings()
        self._load_all()

    # ---- paths

    def folder(self, aid: str) -> Path:
        return self.dir / aid

    def path(self, aid: str, table: str) -> Path:
        ext = {"summary_md": ".md", "summary_html": ".html"}.get(table, ".csv")
        name = {"summary_md": "summary", "summary_html": "summary"}.get(table, table)
        return self.folder(aid) / f"{aid}_{name}{ext}"

    @property
    def index_path(self) -> Path:
        return self.dir / "assignments.csv"

    # ---- loading

    def _load_settings(self) -> None:
        p = self.dir / "settings.json"
        if p.exists():
            try:
                self.settings.update(json.loads(p.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError):
                pass

    def save_settings(self, updates: Dict[str, Any]) -> Dict[str, Any]:
        with self.lock:
            for k, v in updates.items():
                if k in DEFAULT_SETTINGS:
                    self.settings[k] = v
            _atomic_write(self.dir / "settings.json", json.dumps(self.settings, indent=2))
            return dict(self.settings)

    def _load_all(self) -> None:
        for sub in sorted(self.dir.iterdir()):
            if not sub.is_dir() or sub.name.startswith("."):
                continue
            ev_path = sub / f"{sub.name}_events.csv"
            if not ev_path.exists():
                continue
            try:
                events = parse_events_csv(ev_path.read_text(encoding="utf-8"))
                self.assignments[sub.name] = Assignment.replay(events)
            except (EventError, ValueError, KeyError, OSError) as e:
                self.load_errors[sub.name] = str(e)
        if self.settings.get("active_assignment_id") not in self.assignments:
            self.settings["active_assignment_id"] = None

    # ---- queries

    def history_reports(self, exclude_id: Optional[str] = None) -> List[Report]:
        """Reports pooled across all completed assignments (D-11), excluding `exclude_id`."""
        out: List[Report] = []
        for aid, a in self.assignments.items():
            if a.is_completed and aid != exclude_id:
                out.extend(a.reports)
        return out

    def history_assignments(self, exclude_id: Optional[str] = None) -> List[Assignment]:
        return [a for aid, a in self.assignments.items() if a.is_completed and aid != exclude_id]

    def index_rows(self) -> List[Dict[str, Any]]:
        rows = [assignment_row(a) for a in self.assignments.values()]
        rows.sort(key=lambda r: r["created_ts"])
        return rows

    # ---- writing

    def _new_id(self, name: str, ts_s: float) -> str:
        base = f"{local_date(ts_s)}_{slugify(name)}"
        aid, n = base, 2
        while aid in self.assignments or self.folder(aid).exists():
            aid, n = f"{base}-{n}", n + 1
        return aid

    def create_assignment(self, name: str, course: str, n_total: int, target_s: int,
                          ts_ms: Optional[int] = None, checkpoints: Optional[List[Any]] = None) -> Assignment:
        with self.lock:
            ts_ms = ts_ms or now_ms()
            aid = self._new_id(name, ts_ms / 1000)
            payload: Dict[str, Any] = {"name": name, "course": course, "n_total": n_total, "target_s": target_s}
            if checkpoints:
                payload["checkpoints"] = checkpoints
            ev = {"event_id": 1, "assignment_id": aid, "session_id": 0, "timestamp": ms_to_iso(ts_ms),
                  "event_type": engine.ASSIGNMENT_CREATED, "payload": payload}
            a = Assignment.replay([ev])  # validates
            self.folder(aid).mkdir(parents=True, exist_ok=False)
            self._append_event_row(aid, ev, header=True)
            self.assignments[aid] = a
            self._write_derived(a)
            self.save_settings({"active_assignment_id": aid})
            return a

    def append_event(self, aid: str, event_type: str, payload: Optional[Dict[str, Any]] = None,
                     ts_ms: Optional[float] = None, uid: Optional[str] = None) -> Tuple[Assignment, bool]:
        """Validate and durably append one event. Returns (assignment, was_new)."""
        with self.lock:
            a = self.assignments.get(aid)
            if a is None:
                raise EventError(f"Unknown assignment {aid!r}")
            seen = self._seen_uids.setdefault(aid, set())
            if uid and uid in seen:
                return a, False  # idempotent retry of an already-stored event
            ts_ms = float(ts_ms if ts_ms is not None else now_ms())
            if a.last_ts is not None:
                ts_ms = max(ts_ms, a.last_ts * 1000)  # keep the log monotonic
            ev = {"event_id": len(a.events) + 1, "assignment_id": aid, "session_id": 0,
                  "timestamp": ms_to_iso(ts_ms), "event_type": event_type, "payload": payload or {}}
            # The uid set is in memory only. After a server restart, a retried event is an exact
            # repeat of the last stored one, with the same client timestamp to the millisecond, type and payload.
            last = a.events[-1] if a.events else None
            if uid and last and (last["event_type"], last["timestamp"], last["payload"]) == \
                    (ev["event_type"], ev["timestamp"], ev["payload"]):
                seen.add(uid)
                return a, False
            # Validate on a fresh replay so a rejected event cannot corrupt in-memory state.
            trial = Assignment.replay(a.events)
            trial.apply(ev)
            ev["session_id"] = trial.current_session_id
            self._append_event_row(aid, ev, header=False)
            self.assignments[aid] = trial
            if uid:
                seen.add(uid)
            self._write_derived(trial)
            if trial.is_completed:
                self._try_summary(aid)
            return trial, True

    def _try_summary(self, aid: str) -> None:
        """Generate the summary. A failure here must never undo or block an event that is already stored."""
        try:
            self.write_summary(aid)
            self.summary_errors.pop(aid, None)
        except Exception as e:  # noqa: BLE001
            # The UI shows the error through state.summary_errors.
            self.summary_errors[aid] = f"{type(e).__name__}: {e}"

    def _append_event_row(self, aid: str, ev: Dict[str, Any], header: bool) -> None:
        p = self.path(aid, "events")
        with open(p, "a", encoding="utf-8", newline="") as f:
            w = csv.writer(f, lineterminator="\n")
            if header:
                w.writerow(EVENT_COLUMNS)
            w.writerow([ev["event_id"], ev["assignment_id"], ev["session_id"], ev["timestamp"],
                        ev["event_type"], json.dumps(ev["payload"], ensure_ascii=False, sort_keys=True)])
            f.flush()
            os.fsync(f.fileno())

    def _write_derived(self, a: Assignment) -> None:
        _atomic_write(self.path(a.id, "reports"), _csv_text(REPORT_COLUMNS, [r.to_dict() for r in a.reports]))
        segments = sorted(a.breaks + a.overhead, key=lambda b: b.start_ts)
        _atomic_write(self.path(a.id, "breaks"), _csv_text(BREAK_COLUMNS, [b.to_dict(a.id) for b in segments]))
        if has_checkpoints(a):
            rows = [row for r in a.reports for row in r.checkpoint_rows()]
            _atomic_write(self.path(a.id, "checkpoints"), _csv_text(CHECKPOINT_COLUMNS, rows))
        _atomic_write(self.index_path, _csv_text(ASSIGNMENT_COLUMNS, self.index_rows()))

    def write_summary(self, aid: str) -> Tuple[Path, Path]:
        from . import summary  # local import: summary depends on engine only
        with self.lock:
            a = self.assignments[aid]
            md, html = summary.generate(a, self.history_reports(exclude_id=aid),
                                        self.history_assignments(exclude_id=aid))
            p_md, p_html = self.path(aid, "summary_md"), self.path(aid, "summary_html")
            _atomic_write(p_md, md)
            _atomic_write(p_html, html)
            return p_md, p_html

    def import_events(self, text: str) -> Assignment:
        """Import an events.csv exported from another machine or saved as a backup."""
        with self.lock:
            events = parse_events_csv(text)
            if not events:
                raise EventError("events.csv has no events")
            a = Assignment.replay(events)
            aid = a.id
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", aid or ""):
                raise EventError(f"Invalid assignment_id {aid!r}")
            if aid in self.assignments or self.folder(aid).exists():
                raise EventError(f"Assignment {aid!r} already exists")
            self.folder(aid).mkdir(parents=True)
            _atomic_write(self.path(aid, "events"), _csv_text(
                EVENT_COLUMNS, [{**e, "payload": json.dumps(e["payload"], ensure_ascii=False, sort_keys=True)}
                                for e in events]))
            self.assignments[aid] = a
            self._write_derived(a)
            if a.is_completed:
                self._try_summary(aid)
            return a
