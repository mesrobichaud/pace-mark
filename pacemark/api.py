"""The JSON API as a plain function, independent of any HTTP server.

``server.py`` calls :func:`dispatch` for every ``/api/`` request. The browser demo in ``demo/``
calls the same function from Pyodide, so both answer requests with the same code.

All POST bodies are JSON. Every successful call returns the full state unless noted otherwise.

  GET  /api/state                         -> state
  GET  /api/assignment?assignment_id=ID   -> {"snapshot": ...} for any assignment (read-only view)
  GET  /api/file?assignment_id=ID&table=T[&download=1]
           T in events|reports|breaks (including overhead)|checkpoints|summary_md|summary_html ;
           or table=assignments (no id)
  GET  /api/idle                          -> {"supported": bool, "idle_s": seconds since the last input | null}
  POST /api/assignments {name, course, n_total, target_s, ts_ms, checkpoints?}
           checkpoints: [{name, target_s or null}, ...], optional
  POST /api/activate    {assignment_id | null}
  POST /api/event       {assignment_id, event_type, payload, ts_ms, uid}
  POST /api/settings    {key: value, ...}
  POST /api/summary     {assignment_id}            (re)generate summary.md / summary.html
  POST /api/reveal      {assignment_id?}           open the folder in Finder/Explorer
  POST /api/import      {csv: "<events.csv text>"}

Errors return HTTP 4xx with {"error": "..."}. 409 means the engine rejected the event.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, NamedTuple, Optional
from urllib.parse import parse_qs, urlparse

from . import __version__
from .engine import EventError
from .store import Store, has_checkpoints

TABLES = ("events", "reports", "breaks", "checkpoints", "summary_md", "summary_html")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class Response(NamedTuple):
    status: int
    body: bytes
    ctype: str
    headers: Dict[str, str]


def json_response(obj: Any, status: int = 200) -> Response:
    return Response(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8", {})


def build_state(store: Store) -> Dict[str, Any]:
    with store.lock:
        now = time.time()
        aid = store.settings.get("active_assignment_id")
        active = store.assignments.get(aid) if aid else None
        rows = store.index_rows()
        for row in rows:
            a = store.assignments[row["assignment_id"]]
            row["status"] = a.status
            row["has_checkpoints"] = has_checkpoints(a)
        return {
            "version": __version__,
            "server_time_ms": now * 1000,
            "data_dir": str(store.dir.resolve()),
            "settings": dict(store.settings),
            "assignments": rows,
            "load_errors": store.load_errors,
            "summary_errors": store.summary_errors,
            "active": None if active is None else active.snapshot(
                now, store.history_reports(exclude_id=active.id)),
        }


def dispatch(store: Store, method: str, raw_path: str, body: Optional[Dict[str, Any]] = None,
             reveal: Optional[Callable[[Path], None]] = None,
             idle: Optional[Callable[[], Optional[float]]] = None) -> Optional[Response]:
    """Answer one API request. ``raw_path`` may include a query string. ``body`` is the parsed
    JSON object of a POST. Returns None when the path is not part of the API, for example a
    static file. ``reveal`` opens a folder for /api/reveal. Without it, that call returns an error.
    ``idle`` returns the computer's idle seconds, or None, for /api/idle. Without it, idle time is
    reported as not supported."""
    url = urlparse(raw_path)
    if not url.path.startswith("/api/"):
        return None
    try:
        if method == "GET":
            if url.path == "/api/idle":
                idle_s = idle() if idle is not None else None
                return json_response({"supported": idle_s is not None, "idle_s": idle_s})
            return _get(store, url.path, {k: v[0] for k, v in parse_qs(url.query).items()})
        if method == "POST":
            return _post(store, url.path, body or {}, reveal)
        raise ApiError(405, "Method not allowed")
    except ApiError as e:
        return json_response({"error": str(e)}, e.status)
    except EventError as e:
        return json_response({"error": str(e)}, 409)


def _get(store: Store, path: str, q: Dict[str, str]) -> Response:
    if path == "/api/state":
        return json_response(build_state(store))
    if path == "/api/assignment":
        a = store.assignments.get(q.get("assignment_id", ""))
        if a is None:
            raise ApiError(404, "Unknown assignment")
        with store.lock:
            return json_response({"snapshot": a.snapshot(time.time(), store.history_reports(exclude_id=a.id))})
    if path == "/api/file":
        return _file(store, q)
    raise ApiError(404, "Not found")


def _file(store: Store, q: Dict[str, str]) -> Response:
    table = q.get("table", "")
    if table == "assignments":
        p = store.index_path
    else:
        aid = q.get("assignment_id", "")
        if aid not in store.assignments or table not in TABLES:
            raise ApiError(404, "Unknown file")
        p = store.path(aid, table)
    if not p.exists():
        raise ApiError(404, "File not generated yet")
    ctype = {".csv": "text/csv", ".md": "text/markdown", ".html": "text/html"}[p.suffix] + "; charset=utf-8"
    extra = {"Content-Disposition": f'attachment; filename="{p.name}"'} if q.get("download") else {}
    return Response(200, p.read_bytes(), ctype, extra)


def _post(store: Store, path: str, body: Dict[str, Any], reveal: Optional[Callable[[Path], None]]) -> Response:
    if path == "/api/assignments":
        name = str(body.get("name", "")).strip()
        if not name:
            raise ApiError(400, "Name is required")
        _require_switchable(store, None)
        store.create_assignment(name, str(body.get("course", "") or ""), int(body.get("n_total", 0)),
                                int(body.get("target_s", 900)), body.get("ts_ms"), body.get("checkpoints"))
    elif path == "/api/activate":
        aid = body.get("assignment_id")
        if aid is not None and aid not in store.assignments:
            raise ApiError(404, "Unknown assignment")
        _require_switchable(store, aid)
        store.save_settings({"active_assignment_id": aid})
    elif path == "/api/event":
        store.append_event(str(body.get("assignment_id", "")), str(body.get("event_type", "")),
                           body.get("payload") or {}, body.get("ts_ms"), body.get("uid"))
    elif path == "/api/settings":
        body.pop("active_assignment_id", None)
        store.save_settings(body)
    elif path == "/api/summary":
        aid = str(body.get("assignment_id", ""))
        if aid not in store.assignments:
            raise ApiError(404, "Unknown assignment")
        store.write_summary(aid)
    elif path == "/api/reveal":
        if reveal is None:
            raise ApiError(400, "Opening the data folder isn't available here")
        aid = body.get("assignment_id")
        reveal(store.folder(aid) if aid in store.assignments else store.dir)
    elif path == "/api/import":
        a = store.import_events(str(body.get("csv", "")))
        return json_response({**build_state(store), "imported": a.id})
    else:
        raise ApiError(404, "Not found")
    return json_response(build_state(store))


def _require_switchable(store: Store, new_id: Optional[str]) -> None:
    cur_id = store.settings.get("active_assignment_id")
    cur = store.assignments.get(cur_id) if cur_id else None
    if cur is not None and cur_id != new_id and cur.open_session is not None:
        raise ApiError(409, f"End the session in “{cur.name}” before switching assignments")
