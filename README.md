# pace-mark: track your grading

P<small>ACE</small>M<small>ARK</small> tracks time spent grading using per-report targets and an overall marking budget. It runs in your browser. 

[Try the demo](https://mesrobichaud.github.io/pace-mark/) in your browser. It uses made-up data and saves nothing.

## Install

Requires base Python 3.8 or later. 

**With pipx.** This gives you a `pacemark` command you can run from any folder.

```bash
pipx install git+https://github.com/mesrobichaud/pace-mark.git
pacemark
```

To update, run `pipx upgrade pacemark`.

**With git.** 

```bash
git clone https://github.com/mesrobichaud/pace-mark.git
cd pace-mark
python3 grader.py
```

**As a ZIP.** 

On GitHub, choose **Code → Download ZIP**, unzip it, and run `python3 grader.py` in
that folder. To update, download the ZIP again.


## Run

```bash
pacemark            # starts the server and opens http://127.0.0.1:8765/
```

Options:

- `--data-dir PATH` stores data in PATH instead of your user data folder. See [Data](#data).
- `--port N` tries port N first. The default is 8765, and PaceMark moves to the next free port if it's taken.
- `--no-browser` starts the server without opening a browser tab.

The server listens on
`127.0.0.1`. Stopping with Ctrl+C is safe (no data loss).

## Usage

For each _assignment_ there are `N` _reports_, and grading takes place over one or more grading _sessions_. Statistics are computed at each of these three levels. 

1. **Create an assignment**: name, course, # reports `N`, 
   target time `T`. 
2. **Start session** (`Enter`) to start the clock.
3. **Finish report** concludes the report and starts the next one. 

    Optionally you may label reports first (see [Privacy](#privacy)).
4. **Pause** (`B`) for breaks. 
5. **Overhead** (`O`, or selecting *Overhead* in the header) is for marking work that isn't a report (e.g., cross-checks, general feedback).

   Overhead counts toward on-task time only and is excluded from performance metrics.
6. **End session** at the end of a sitting. 
7. **Complete assignment** writes the final CSV files and a summary, in Markdown and as printable
   HTML with charts.

| Key | Action |
|---|---|
| Enter | Finish report (or begin session when idle) |
| Space or B | Pause or resume |
| O | Start or end overhead |
| Ctrl+Z (⌘Z) | Undo the last finish, as many times as you like |
| X | Exclude or include the last report |
| L | Go to the label field (Esc leaves it) |

If you closed the page or the computer slept during a session, P<small>ACE</small>M<small>ARK</small> asks how to count the
gap when you come back. 

## Data

PaceMark stores everything as plain CSV in a data folder outside the code folder, in your
operating system's per-user app data location:

| OS | Data folder |
|---|---|
| macOS | `~/Library/Application Support/PaceMark` |
| Windows | `%APPDATA%\PaceMark` |
| Linux and others | `$XDG_DATA_HOME/PaceMark`, or `~/.local/share/PaceMark` |

To use another folder, pass `--data-dir` or set the `PACEMARK_DATA_DIR` environment variable. PaceMark prints the folder in use at startup and shows it on
the Assignments screen, where *Open data folder* opens it.

```
PaceMark/
  assignments.csv                         one row per assignment, across all assignments
  settings.json
  2026-11-21_eng-123-lab-3/
    2026-11-21_eng-123-lab-3_events.csv   the event log, only ever appended to
    2026-11-21_eng-123-lab-3_reports.csv  derived from the event log
    2026-11-21_eng-123-lab-3_breaks.csv   derived; breaks and overhead, told apart by the kind column
    2026-11-21_eng-123-lab-3_summary.md / .html
```

`events.csv` is the only source of truth. PaceMark recomputes every other file and every number
on screen from it, so undo, crash recovery and target changes always give the same result. To move
an assignment to another machine, copy its folder into the other data folder, or use
*Import events.csv*. To delete an assignment, stop the server and delete its folder.

## Privacy

- **Local only.** PaceMark makes no network requests and listens only on `127.0.0.1`. All data
  stays in your data folder. That folder is outside the code folder, so it can't be committed to git and agents working in the repository won't see it.
- **What is stored.** P<small>ACE</small>M<small>ARK</small> logs times plus anything you
  type into labels, notes and assignment names. If student IDs or names are used as labels, the data folder should be handled like any grading record according to
  institutional policies.
- **Sharing.** Labels also appear in `reports.csv`, `events.csv` and the summary documents. Note however they aren't required or used in the calculation of any statistics.

## Development

```bash
python3 -m unittest discover -s tests -t .    # includes the acceptance tests
```

The code is laid out as follows:

- `grader.py` is the entry point.
- `pacemark/engine.py` replays events and computes the statistics.
- `pacemark/store.py` reads and writes the CSV files.
- `pacemark/api.py` answers the JSON API.
- `pacemark/server.py` is the local HTTP server.
- `pacemark/summary.py` writes the summary documents.
- `pacemark/static/` contains the page.

## License

Copyright (C) 2026 Matt Robichaud

P<small>ACE</small>M<small>ARK</small> is free software: you can redistribute it and/or modify it under the terms of the
[GNU Affero General Public License](LICENSE) as published by the Free Software Foundation,
either version 3 of the License or any later version.