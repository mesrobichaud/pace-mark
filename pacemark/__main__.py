"""Start the PaceMark server and open the UI.

    pacemark                              # data in your user data folder, opens the browser
    pacemark --data-dir ~/marking --port 8765 --no-browser

``python3 -m pacemark`` and ``python3 grader.py`` run the same thing.

The data folder is --data-dir, else $PACEMARK_DATA_DIR, else the operating system's per-user
app data folder. See pacemark/paths.py. It is never inside the code folder.
"""
from __future__ import annotations

import argparse
import threading
import webbrowser
from pathlib import Path

from . import __version__
from .paths import ENV_VAR, default_data_dir, legacy_data_notice, nested_data_notice, resolve_data_dir
from .server import serve
from .store import Store

# Earlier versions kept data in ./data next to grader.py. An installed copy has no such folder.
LEGACY_DATA_DIR = Path(__file__).resolve().parent.parent / "data"


def main() -> None:
    ap = argparse.ArgumentParser(prog="pacemark", description="PaceMark")
    ap.add_argument("--data-dir", type=Path, default=None,
                    help=f"folder for CSVs and summaries (default: ${ENV_VAR} if set, else {default_data_dir()})")
    ap.add_argument("--port", type=int, default=8765, help="preferred port (default: 8765)")
    ap.add_argument("--no-browser", action="store_true", help="do not open a browser window")
    ap.add_argument("--version", action="version", version=f"PaceMark {__version__}")
    args = ap.parse_args()

    data_dir = resolve_data_dir(args.data_dir)
    notices = [nested_data_notice(data_dir)]
    if args.data_dir is None:  # only when the default folder or the environment variable is in use
        notices.append(legacy_data_notice(LEGACY_DATA_DIR, data_dir))
    store = Store(data_dir)
    httpd = serve(store, args.port)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"
    print(f"PaceMark {__version__}")
    print(f"  UI:   {url}")
    print(f"  Data: {store.dir.resolve()}")
    for notice in filter(None, notices):
        print(f"  {notice}")
    for aid, err in store.load_errors.items():
        print(f"  ! could not load {aid}: {err}")
    print("Press Ctrl+C to stop.", flush=True)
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
