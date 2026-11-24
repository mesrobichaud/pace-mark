"""Glue between demo.js and the app's Python, running in Pyodide inside the browser tab.

The page's requests to /api/... are handed to :func:`handle`, which calls the same
``pacemarker.api.dispatch`` the real server uses. The data folder is Pyodide's in-memory file
system, so everything disappears when the tab is closed or reloaded.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Optional

from demo import scenario
from pacemarker.api import dispatch, json_response
from pacemarker.store import Store

DATA_DIR = Path("/this-browser-tab/PaceMarker")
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
    except Exception as e:  # noqa: BLE001 - same last-resort guard as the real server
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
