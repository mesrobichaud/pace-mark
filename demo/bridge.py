"""Connects demo.js to the app's Python, which runs in Pyodide inside the browser tab.

demo.js passes the page's /api/ requests to :func:`handle`, which calls ``pacemark.api.dispatch``,
the same function the real server uses. The data folder is in Pyodide's in-memory file system,
so closing or reloading the tab deletes everything.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from demo import scenario
from pacemark.api import dispatch, json_response
from pacemark.store import Store

DATA_DIR = Path("/this-browser-tab/PaceMark")
_store: Optional[Store] = None


def start(seed: int, name: str = "") -> str:
    """Create the made-up history. Returns JSON describing the scenario."""
    global _store
    _store = Store(DATA_DIR)
    return json.dumps(scenario.build(_store, int(seed), name or None, time.time()))


def scenarios() -> str:
    return json.dumps(scenario.SCENARIOS)


def handle(method: str, path: str, body_text: str = "") -> str:
    """Answer one request. Returns JSON: {status, ctype, headers, text}."""
    try:
        r = _answer(method, path, body_text)
    except Exception as e:  # noqa: BLE001
        # The real server has the same last-resort catch.
        r = json_response({"error": f"{type(e).__name__}: {e}"}, 500)
    return json.dumps({"status": r.status, "ctype": r.ctype, "headers": r.headers,
                       "text": r.body.decode("utf-8")})


def _answer(method: str, path: str, body_text: str):
    body = None
    if method == "POST":
        try:
            body = json.loads(body_text or "{}")
        except ValueError:
            body = None
        r = (dispatch(_store, method, path, body) if isinstance(body, dict)
             else json_response({"error": "JSON body must be an object"}, 400))
    else:
        r = dispatch(_store, method, path)
    return r or json_response({"error": "Not found"}, 404)
