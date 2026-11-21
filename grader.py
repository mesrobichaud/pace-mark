#!/usr/bin/env python3
"""Grading Pace Tracker — start the local server and open the UI.

    python3 grader.py                     # data in ./data, opens the browser
    python3 grader.py --data-dir ~/marking --port 8765 --no-browser
"""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

if sys.version_info < (3, 8):
    sys.exit("Python 3.8 or newer is required.")

from pacetracker import __version__
from pacetracker.server import serve
from pacetracker.store import Store


def main() -> None:
    ap = argparse.ArgumentParser(description="Grading Pace Tracker")
    ap.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parent / "data",
                    help="folder for CSVs and summaries (default: ./data)")
    ap.add_argument("--port", type=int, default=8765, help="preferred port (default: 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    args = ap.parse_args()

    store = Store(args.data_dir.expanduser())
    httpd = serve(store, args.port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Grading Pace Tracker {__version__}")
    print(f"  UI:   {url}")
    print(f"  Data: {store.dir.resolve()}")
    for aid, err in store.load_errors.items():
        print(f"  ! could not load {aid}: {err}")
    print("Press Ctrl+C to stop. (Events are saved as they happen; stopping is always safe.)", flush=True)
    if not args.no_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
