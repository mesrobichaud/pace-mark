# Pace Marker: Tracking tools for grading

A timing tool for marking a batch of reports against a per-report time target. It keeps a continuous record of how long each report took,
performance (ahead of or behind target), break time, and the remaining workload. 

## Run

```bash
python3 grader.py                    # opens http://127.0.0.1:8765/ ; data goes to your user data folder
python3 grader.py --data-dir ~/marking-data --port 8800 --no-browser
```

Requires Python ≥ 3.8 and uses only the standard library. The server binds to `127.0.0.1` with no network dependency. Stopping it (Ctrl+C) is always safe,
because every event is written to disk as it happens.

## Using it

1. **Create an assignment**: name, optional course, number of reports `N`, and target time `T` (default 15:00).
2. **Start session**: the clock for report #1 starts immediately.
3. **Finish report** (Space / Enter) records the report and starts the next one. You can
   optionally type a label first, such as a note for yourself; press `L` to jump to the label
   field, then Enter. Labels are not needed for any statistic. Do not enter student names, IDs
   or other identifying information (see [Privacy](#privacy)).
4. **Pause** (`B`) for breaks. Pick a reason (personal, interruption, meal, other) and an
   optional note while paused. Finish is disabled during a break.
5. **Overhead** (`O`, or *+ Overhead* in the current-report header) for marking work that isn't
   on one report: calibration, cross-checks, rubric questions, class-wide feedback. The report
   clock freezes and an overhead clock runs; press `O` or *End overhead* to go back. Overhead
   counts toward **on-task** time only. Budget, balance, ETA and Performance stay report-only.
6. **End session** at the end of a sitting. The report in progress keeps its time, and the gap
   until the next *Start session* counts as neither active nor break time.
7. **Complete assignment** writes the final CSVs and a summary (Markdown plus printable HTML with charts).

| Key | Action |
|---|---|
| Space / Enter | Finish report |
| B | Pause / resume |
| O | Start / end overhead |
| Ctrl+Z (⌘Z) | Undo last finish (unlimited) |
| X | Toggle exclude on the last report |
| L | Focus label field (Esc to leave) |

If the page was closed (or the laptop slept) during a session, you're asked on return how the
gap should count: active time on the current report, overhead, a break, or the session ending at the last event.

## Data

Everything is plain CSV in a data folder **outside the code folder**, in your operating
system's per-user app-data location:

| OS | Data folder |
|---|---|
| macOS | `~/Library/Application Support/PaceMarker` |
| Windows | `%APPDATA%\PaceMarker` |
| Linux / other | `$XDG_DATA_HOME/PaceMarker`, or `~/.local/share/PaceMarker` |

To use another folder, pass `--data-dir`, or set the `PACEMARKER_DATA_DIR` environment
variable (`--data-dir` wins). The folder in use is printed at startup and shown on the
Assignments screen; *Open data folder* opens it. Earlier versions kept data in `./data` inside
the code folder; if that folder still holds data, a notice at startup says so. Data is never
moved automatically: move the folder's contents into the new folder, or keep using it with
`--data-dir ./data`.

```
PaceMarker/
  assignments.csv                         one row per assignment (cumulative index)
  settings.json
  2026-11-21_bme-550-lab-3/
    2026-11-21_bme-550-lab-3_events.csv   canonical append-only event log
    2026-11-21_bme-550-lab-3_reports.csv  derived
    2026-11-21_bme-550-lab-3_breaks.csv   derived (breaks and overhead, `kind` column)
    2026-11-21_bme-550-lab-3_summary.md / .html
```

The design is **event-sourced**. `events.csv` is the only source of truth, and every other file
and every number on screen is recomputed from it, which makes undo, crash recovery and target
changes deterministic. To move an assignment to another machine, copy its folder into
the other data folder (or use *Import events.csv*). To delete an assignment, delete its folder
while the server is stopped.

Historical statistics pool every report from all completed assignments in the data folder.

## Privacy

- The tool records **times**, not student information: report numbers, durations, breaks and
  overhead. It makes no network requests and listens only on `127.0.0.1`. Your data stays in
  a local folder outside the code folder, so it can't be committed to git by accident.
- Labels, notes and assignment names are free text. Whatever you type into them is stored in
  the CSV files and appears in the summary documents. Do not enter student names, IDs or other
  identifying information.
- No marking data has ever been committed to this repository.

## Implementation decisions (design doc §11)

| Open decision | Choice |
|---|---|
| 1. Storage | Local Python app: stdlib `http.server` plus browser UI, with direct CSV file I/O. The browser also queues events in `localStorage` if the server is unreachable. |
| 2. Prominent "time left" | Budget remaining (D-6); projected remaining and ETA are shown alongside |
| 3. First report start | At *Start session* |
| 4. Historical scope | All completed assignments |
| 5. Outliers | All non-excluded reports; no outlier view |
| 6. Summary format | Markdown + printable HTML with inline SVG charts |
| 7. Break reasons | Presets plus an optional free-text note (an extra `note` column in `breaks.csv`) |

Smaller interpretations:

- **Budget** (D-6) is `Σ T_i (finished) + r·T − A_active`. This equals `N·T − A_active` unless `T`
  was changed mid-assignment, and it stays consistent with the balance.
- **Gap prompt** (FR-18) is skipped when the page was open within the last 60 s (a plain reload).
  It is also triggered if the computer slept for more than 5 minutes with the page open.
- **Finishing past N** is blocked; raise `N` in Settings, or complete the assignment.
- **Event timestamps** are captured in the browser at the moment of the key press and stored
  with millisecond precision; durations in derived CSVs are integer seconds.

## Development

```bash
python3 -m unittest discover -s tests -t .    # includes the §10 acceptance criteria
```

Layout: `pacemarker/engine.py` (event replay and statistics), `store.py` (CSV persistence),
`server.py` (JSON API), `summary.py` (summary documents), `static/` (UI); `grader.py` is the entry point.
