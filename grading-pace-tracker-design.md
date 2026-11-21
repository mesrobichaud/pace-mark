# Grading Pace Tracker — Design Feature Document

**Version:** 0.1 (draft)
**Date:** 2026-11-21
**Status:** Specification for implementation

---

## 1. Purpose

A timing tool for marking a batch of reports against a fixed per-report time target. Unlike a countdown timer, it does not reset or expire. It keeps a continuous record of per-report durations, a cumulative time balance (ahead/behind target), break time, and remaining workload. Each assignment is stored as a separate record. Data is saved as CSV. A summary document is generated when the assignment is completed.

## 2. Scope

### 2.1 In scope
- Per-assignment setup: name, number of reports, target time per report.
- Live tracking: graded count, remaining count, time remaining, current report time, cumulative balance.
- Deviation statistics for the current session, the current assignment, and all past assignments.
- Finish-report control, break (pause/resume) control with break log, complete-assignment control.
- Total elapsed time (wall-clock, active, and break) per assignment.
- Persistence across page reloads and across multiple marking days.
- CSV export/import and summary document generation.

### 2.2 Out of scope (v1)
- Grade entry or rubric scoring.
- Integration with an LMS (e.g., LEARN/D2L).
- Multi-user or cloud synchronization.
- Automatic idle detection (listed as a future option, §12).

## 3. Definitions

| Term | Definition |
|---|---|
| **Assignment** | One marking batch. Attributes: name, total reports `N`, target per report `T`. |
| **Session** | A contiguous marking period within an assignment (e.g., one sitting). An assignment may span multiple sessions/days. |
| **Report interval** | Active time between the previous report boundary (session start, resume, or previous finish) and the current Finish press, excluding breaks. |
| **Break** | A paused period. Break time is excluded from report intervals. |
| **Active time** | Wall-clock time minus break time minus time between sessions. |
| **Deviation** | `d_i = t_i − T` for report `i`. Positive = over target (slower); negative = under target (faster). |
| **Balance** | Cumulative time saved or lost relative to target. Positive = ahead; negative = behind. |

## 4. Functional requirements

### 4.1 Assignment setup
- **FR-1** Create assignment with fields: `name` (required), `course` (optional), `N` total reports (integer ≥ 1), `T` target per report (mm:ss, default 15:00).
- **FR-2** `N` and `T` are editable mid-assignment. Each change is logged as a parameter-change event; per-report deviations use the target in effect when that report was finished.
- **FR-3** Multiple assignments may exist; exactly one is active at a time. An incomplete assignment can be resumed.

### 4.2 Session control
- **FR-4** *Start session* begins timing the first (or next) report.
- **FR-5** *End session* stops timing without completing the assignment (e.g., end of day). Time between sessions is not counted as active or break time. A report in progress at session end retains its accumulated active time and continues on the next *Start session*.

### 4.3 Report control
- **FR-6** *Finish report* records the current report interval, increments graded count, and immediately starts the next report interval.
- **FR-7** Optional report label (student ID or name) entered before or after pressing Finish. Default label: sequential index.
- **FR-8** *Undo last finish* removes the most recent report record; its active time merges back into the current in-progress interval. Undo depth: unlimited within the active assignment.
- **FR-9** *Exclude report* flag (e.g., missing submission, partial report). Excluded reports count toward graded/remaining but are omitted from deviation statistics.
- **FR-10** Finish is disabled while on break (prevents misattribution).

### 4.4 Break control
- **FR-11** *Pause* starts a break; the current report clock freezes. *Resume* ends the break.
- **FR-12** Each break is logged with start, end, duration, the report index during which it occurred, and an optional reason (free text or preset: personal, interruption, meal, other).
- **FR-13** Break time is displayed live and accumulated per session and per assignment.

### 4.5 Live display
The following values are displayed and updated at ≥ 1 Hz:

| ID | Display item | Definition |
|---|---|---|
| D-1 | Graded | `g` = number of finished reports |
| D-2 | Remaining | `r = N − g` |
| D-3 | Current report time | `t_cur` (active time of in-progress report), with color state (§6.3) |
| D-4 | Target | `T` |
| D-5 | Balance (ahead/behind) | see §5.2 |
| D-6 | Time remaining — budget | `N·T − A_active` |
| D-7 | Time remaining — projected | see §5.3 |
| D-8 | Projected finish (clock time) | `now + D-7` (active marking only; excludes future breaks) |
| D-9 | Mean deviation — this session | §5.4 |
| D-10 | Mean deviation — this assignment | §5.4 |
| D-11 | Mean deviation — historical | §5.4, across all completed assignments |
| D-12 | Elapsed — wall-clock | sum over sessions of (session end − session start) |
| D-13 | Elapsed — active | `A_active` |
| D-14 | Elapsed — breaks | total break time; count of breaks |

### 4.6 Assignment completion
- **FR-14** *Complete assignment* requires confirmation. If `r > 0`, the confirmation states the remaining count and offers to set `N = g`.
- **FR-15** On completion: final CSVs are written/exported (§7), and the summary document is generated (§8).
- **FR-16** Completed assignments are read-only except for re-generation of the summary, and contribute to historical statistics.

### 4.7 Persistence and recovery
- **FR-17** State is saved after every event (no data loss on tab close, reload, or crash).
- **FR-18** On reload while a session was active, the app reports the gap since the last recorded event and prompts the user to classify it as: active time on the current report, break, or session end at the last event.

## 5. Calculations

Notation: `N` total reports, `g` graded, `r = N − g`, `T` target, `t_i` active duration of finished report `i`, `t_cur` active time of in-progress report, `A_active = Σt_i + t_cur`.

### 5.1 Report interval
```
t_i = (finish_ts_i − boundary_ts_i) − Σ(break durations within interval) − Σ(inter-session gaps within interval)
```
`boundary_ts_i` = timestamp of the previous Finish, or session start if first in session.

### 5.2 Balance
```
balance_completed = Σ_{i=1..g} (T_i − t_i)
balance_live      = balance_completed − max(0, t_cur − T)
```
`balance_live` only penalizes the in-progress report once it exceeds `T`; it does not credit unspent time on an unfinished report. Display as `+mm:ss ahead` / `−mm:ss behind`.

### 5.3 Projected time remaining
```
t̄ = mean(t_i) over non-excluded reports in this assignment
projected_remaining = max(0, r·t̄ − t_cur)
```
Fallback for `g < 3`: use the historical mean ratio `t/T` × `T` if history exists; otherwise `T`. The fallback in use is indicated in the UI.

### 5.4 Deviation statistics
For each scope (session, assignment, historical), over non-excluded reports:

| Statistic | Formula |
|---|---|
| Mean signed deviation | `mean(d_i)` |
| Mean absolute deviation | `mean(|d_i|)` |
| Relative mean deviation | `mean(d_i / T_i) × 100 %` |
| On-target rate | fraction of reports with `t_i ≤ T_i` |

Historical statistics pool individual reports across all completed assignments, using relative deviation as the primary figure because `T` may differ between assignments. Absolute deviation in mm:ss is shown alongside.

### 5.5 Summary statistics (computed at completion)
Count, mean, median, standard deviation, min, max, and interquartile range of `t_i`; deviation statistics (§5.4); break count, total, mean, longest; ratio of break time to wall-clock time; number of sessions; per-session mean report time (to show drift across sittings); first-half vs second-half mean report time (to show fatigue or speed-up within the assignment).

## 6. User interface

### 6.1 Layout (single screen)
```
┌───────────────────────────────────────────────────────────────┐
│ Assignment: BME 550 Lab 3          Target 15:00   [Settings] │
├───────────────────────────────────────────────────────────────┤
│                 CURRENT REPORT  #13                            │
│                      12:47                                     │
│            [ FINISH REPORT ]   [ PAUSE ]                       │
├──────────────┬───────────────┬────────────────────────────────┤
│ Graded 12    │ Remaining 28  │ Balance  +04:10 ahead          │
│ Budget left  7:03:13 │ Projected left 6:41:20 │ ETA 18:42      │
├──────────────┴───────────────┴────────────────────────────────┤
│ Deviation   session −0:21 (−2.3 %)  assignment −0:21  hist +1:05│
│ Elapsed     wall 3:22:40   active 2:56:47   breaks 0:25:53 (3)  │
├───────────────────────────────────────────────────────────────┤
│ Recent reports (last 5)  · Break log (last 5)   [Undo] [Exclude]│
├───────────────────────────────────────────────────────────────┤
│ [End session]        [Export CSV]        [Complete assignment] │
└───────────────────────────────────────────────────────────────┘
```

### 6.2 Keyboard shortcuts
| Key | Action |
|---|---|
| `Space` or `Enter` | Finish report |
| `B` | Pause / resume |
| `Ctrl+Z` | Undo last finish |
| `X` | Toggle exclude on last report |
| `L` | Focus label field |

Shortcuts are inactive while a text field has focus, except `Esc` to leave the field.

### 6.3 Color states for the current report timer
| State | Condition |
|---|---|
| Neutral | `t_cur < 0.8·T` |
| Warning | `0.8·T ≤ t_cur < T` |
| Over | `t_cur ≥ T` (display also shows `+mm:ss over`) |
| Break | on break (timer frozen, break timer displayed) |

The thresholds are configurable. The color states supplement the numeric display rather than replacing it. Optional single audible cue at `t_cur = T`; off by default.

## 7. Data model and storage

### 7.1 Architecture
Event-sourced: the stored record is an append-only event log; all displayed values and CSV tables are derived from it. This makes undo, recovery, and recalculation (e.g., after a target change) deterministic.

### 7.2 Event types
`ASSIGNMENT_CREATED`, `PARAM_CHANGED`, `SESSION_START`, `SESSION_END`, `REPORT_FINISHED`, `REPORT_UNDONE`, `REPORT_EXCLUDED`, `REPORT_LABELED`, `BREAK_START`, `BREAK_END`, `GAP_CLASSIFIED`, `ASSIGNMENT_COMPLETED`.

### 7.3 CSV files
All timestamps are ISO 8601 with local UTC offset; durations are integer seconds.

**`events.csv`** (canonical, per assignment)
| Column | Type |
|---|---|
| event_id | integer, sequential |
| assignment_id | string (UUID or slug) |
| session_id | integer |
| timestamp | ISO 8601 |
| event_type | enum (§7.2) |
| payload | JSON string (e.g., `{"label":"S1234","reason":"meal"}`) |

**`reports.csv`** (derived)
`assignment_id, session_id, report_index, label, start_ts, finish_ts, active_s, break_s_within, target_s, deviation_s, deviation_pct, excluded`

**`breaks.csv`** (derived)
`assignment_id, session_id, break_index, start_ts, end_ts, duration_s, during_report_index, reason`

**`assignments.csv`** (index of all assignments; one row each)
`assignment_id, name, course, created_ts, completed_ts, n_total, n_graded, n_excluded, target_s, sessions, wall_s, active_s, break_s, mean_report_s, mean_deviation_s, mean_deviation_pct, mad_s, on_target_rate`

File naming: `YYYY-MM-DD_<assignment-slug>_<table>.csv`; `assignments.csv` is a single cumulative file.

### 7.4 Storage mechanism
| Layer | Mechanism | Role |
|---|---|---|
| Working store | Browser `localStorage` or IndexedDB (event log as JSON) | Autosave after every event; recovery |
| Durable store | CSV files | Archive, historical statistics, external analysis |

CSV writing options (select one at implementation; see §11):
1. **File System Access API** (Chromium browsers): user selects a data folder once; the app writes CSVs directly and reads past `assignments.csv`/`reports.csv` for historical statistics. Not supported in Firefox or Safari.
2. **Download/upload**: CSVs are downloaded on export/completion; historical data is loaded by importing prior CSVs. Works in all browsers; requires manual file handling.
3. **Local Python application** (e.g., PySide6 or a small local web server): direct file I/O on any platform, at the cost of an installation step.

## 8. Summary document

Generated on *Complete assignment*; re-generatable from stored data.

- **Format:** Markdown (`YYYY-MM-DD_<slug>_summary.md`). Optional printable HTML version with embedded charts.
- **Contents:**
  1. Header: assignment name, course, date range, number of sessions.
  2. Workload: `N`, graded, excluded, target `T` (and any target changes).
  3. Time: wall-clock, active, break totals; budget (`N·T`) vs actual active; final balance.
  4. Report duration statistics (§5.5).
  5. Deviation statistics for this assignment and comparison with historical values (difference in mean relative deviation).
  6. Break log table and break statistics.
  7. Per-session table: date, reports graded, mean report time, break time.
  8. Charts (HTML version): report duration by index with target line; cumulative balance over report index; histogram of report durations.
  9. Full per-report table (optional appendix).

## 9. Non-functional requirements

- **NFR-1 Timing accuracy:** all durations computed from stored timestamps (`Date.now()`), not from counting timer ticks; display refresh via `setInterval`/`requestAnimationFrame` is cosmetic only. This avoids drift when background tabs are throttled.
- **NFR-2 Offline:** no network dependency; single self-contained HTML file (inline CSS/JS, no external libraries) for option 1/2.
- **NFR-3 Data integrity:** autosave latency < 1 s after each event; CSV export reproduces the full event log.
- **NFR-4 Privacy:** student labels stored locally only.
- **NFR-5 Responsiveness:** Finish and Pause respond within 100 ms; buttons sized for reliable keyboard/mouse use without visual confirmation.
- **NFR-6 Optional:** Screen Wake Lock API to prevent display sleep during an active session.

## 10. Acceptance criteria

| ID | Test | Expected result |
|---|---|---|
| AC-1 | Create assignment N=10, T=15:00; finish 3 reports at 14:00, 16:00, 15:30 | Graded 3, remaining 7, balance −0:30, mean deviation +0:10 |
| AC-2 | Pause 5:00 during report 4, resume, finish at 10:00 active | Report 4 `active_s = 600`; break logged with `during_report_index = 4`, `duration_s = 300` |
| AC-3 | Undo report 4 | Graded 3; current report time resumes from 10:00 |
| AC-4 | Close tab during report, reopen after 20 min | Gap prompt shown; selected classification applied correctly |
| AC-5 | End session; start next day | Inter-session gap excluded from wall, active, and break totals |
| AC-6 | Exclude one report | Counted in graded; omitted from deviation statistics |
| AC-7 | Change T mid-assignment | Earlier reports keep original target in deviation calculations |
| AC-8 | Complete assignment | CSVs and summary produced; values in summary match recomputation from `events.csv` |
| AC-9 | Complete a second assignment | Historical deviation reflects reports from both assignments |
| AC-10 | Background tab for 30 min | Elapsed time correct to ±1 s on return |

## 11. Open decisions

1. **Storage option** (§7.4): File System Access API (Chromium only), download/upload, or local Python application.
2. **Definition of "time left" shown most prominently:** budget remaining (D-6) or projected remaining (D-7).
3. **Start of first report:** at *Start session* (default) or at an explicit *Start report* press.
4. **Historical scope:** all completed assignments, or filterable by course/assignment type (report lengths may differ systematically between assignment types).
5. **Outlier handling:** include all non-excluded reports (default), or additionally report statistics with values beyond a threshold (e.g., > 3·T) removed.
6. **Summary format:** Markdown only, or Markdown plus printable HTML with charts.
7. **Break reasons:** free text, presets, or none.

## 12. Future options

- Idle detection (no input for a configurable period → prompt to classify as break).
- Per-report notes field exported to CSV.
- Expected break time incorporated into projected finish time, using historical break-to-active ratio.
- Comparison of per-report duration against report length or rubric section count, if those are entered.
