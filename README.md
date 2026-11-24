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
   field, then Enter. Labels are not needed for any statistic. If a label identifies a
   student, see [Privacy](#privacy).
4. **Pause** (`B`) for breaks. Pick a reason (personal, interruption, meal, other) and an
   optional note while paused. Finish is disabled during a break.
5. **Overhead** (`O`, or *+ Overhead* in the current-report header) for marking work that isn't
   on one report: calibration, cross-checks, rubric questions, class-wide feedback. The report
   clock freezes and an overhead clock runs; press `O` or *End overhead* to go back. Overhead
   counts toward **on-task** time only. Session average, balance, ETA and Performance stay report-only.
6. **End session** at the end of a sitting. The report in progress keeps its time, and the gap
   until the next *Start session* counts as neither active nor break time.
7. **Complete assignment** writes the final CSVs and a summary (Markdown plus printable HTML with charts).

You can change `N` and `T` in Settings at any time. Finished reports keep the target they were
timed against, and balance and Performance count them at that target. Once all `N` reports are graded,
Finish is disabled: raise `N` in Settings to keep going, or complete the assignment.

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
A quick reload (within about a minute) doesn't ask. The question also appears if the computer
slept for more than 5 minutes with the page open.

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
  2026-11-21_eng-123-lab-3/
    2026-11-21_eng-123-lab-3_events.csv   canonical append-only event log
    2026-11-21_eng-123-lab-3_reports.csv  derived
    2026-11-21_eng-123-lab-3_breaks.csv   derived (breaks and overhead, `kind` column)
    2026-11-21_eng-123-lab-3_summary.md / .html
```

The design is **event-sourced**. `events.csv` is the only source of truth, and every other file
and every number on screen is recomputed from it, which makes undo, crash recovery and target
changes deterministic. To move an assignment to another machine, copy its folder into
the other data folder (or use *Import events.csv*). To delete an assignment, delete its folder
while the server is stopped.

Historical statistics pool every report from all completed assignments in the data folder.

## Privacy

- **Local only.** The tool makes no network requests and listens only on `127.0.0.1`. All data
  stays in your data folder, which is outside the code folder, so it can't be committed to git
  by accident.
- **What is stored.** Times (report durations, breaks, overhead) plus anything you type into
  labels, notes and assignment names. If you enter student IDs or names, the data folder holds
  student information: handle it like the rest of your grading records, under your
  institution's policies.
- **Sharing.** Labels appear in `reports.csv`, `events.csv` and the summary documents. Check
  them before sending these files to anyone.
- **This repository** contains code only. No marking data has ever been committed to it.

## Development

```bash
python3 -m unittest discover -s tests -t .    # includes the acceptance tests
```

Layout: `pacemarker/engine.py` (event replay and statistics), `store.py` (CSV persistence),
`api.py` (JSON API), `server.py` (local HTTP server), `summary.py` (summary documents), `static/` (UI);
`grader.py` is the entry point.

### Browser demo

`demo/` builds a static copy of the app that runs entirely in the browser, with made-up data.
[Pyodide](https://pyodide.org) runs the app's own Python in the page, and `demo/demo.js` answers the
page's `/api/` requests from it, so the demo always matches the real engine. Each load generates a new
history (course, assignments, and a situation such as on a break or over target); `?scenario=` picks the
situation and `?seed=` repeats a history. Nothing is saved or sent anywhere.

```bash
python3 demo/build.py                  # writes _site/
python3 -m http.server -d _site 8000   # then open http://127.0.0.1:8000/
```

`.github/workflows/pages.yml` runs the tests and publishes the demo to GitHub Pages on every push to `main`.
