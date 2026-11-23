#!/usr/bin/env python3
"""Pace Marker — start the local server and open the UI.

    python3 grader.py                     # data in your user data folder, opens the browser
    python3 grader.py --data-dir ~/marking --port 8765 --no-browser

Data folder: --data-dir, else $PACEMARKER_DATA_DIR, else the OS per-user app-data folder
(see pacemarker/paths.py). It is never inside the code folder.
"""
from __future__ import annotations

import argparse
import sys
import threading
import webbrowser
from pathlib import Path

if sys.version_info < (3, 8):
    sys.exit("Python 3.8 or newer is required.")

from pacemarker import __version__
from pacemarker.paths import (
    ENV_VAR, default_data_dir, legacy_data_notice, nested_data_notice, resolve_data_dir,
)
from pacemarker.server import serve
from pacemarker.store import Store


def main() -> None:
    ap = argparse.ArgumentParser(description="Pace Marker")
    ap.add_argument("--data-dir", type=Path, default=None,
                    help=f"folder for CSVs and summaries (default: ${ENV_VAR} if set, else {default_data_dir()})")
    ap.add_argument("--port", type=int, default=8765, help="preferred port (default: 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    args = ap.parse_args()

    data_dir = resolve_data_dir(args.data_dir)
    notices = [nested_data_notice(data_dir)]
    if args.data_dir is None:  # only when the default (or env var) is in use
        notices.append(legacy_data_notice(Path(__file__).resolve().parent / "data", data_dir))
    store = Store(data_dir)
    httpd = serve(store, args.port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"Pace Marker {__version__}")
    print(f"  UI:   {url}")
    print(f"  Data: {store.dir.resolve()}")
    for notice in filter(None, notices):
        print(f"  {notice}")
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
