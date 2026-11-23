"""Local HTTP server (stdlib only). Binds to 127.0.0.1; serves the UI and a small JSON API.

API (all POST bodies are JSON; every success returns the full state unless noted):

  GET  /api/state                         -> state
  GET  /api/assignment?assignment_id=ID   -> {"snapshot": ...} for any assignment (read-only view)
  GET  /api/file?assignment_id=ID&table=T[&download=1]
           T in events|reports|breaks (incl. overhead)|summary_md|summary_html ; or table=assignments (no id)
  POST /api/assignments {name, course, n_total, target_s, ts_ms}
  POST /api/activate    {assignment_id | null}
  POST /api/event       {assignment_id, event_type, payload, ts_ms, uid}
  POST /api/settings    {key: value, ...}
  POST /api/summary     {assignment_id}            (re)generate summary.md / summary.html
  POST /api/reveal      {assignment_id?}           open the folder in Finder/Explorer
  POST /api/import      {csv: "<events.csv text>"}

Errors: HTTP 4xx with {"error": "..."}; 409 means the event was rejected by the engine.
"""
from __future__ import annotations

import json
import mimetypes
import platform
import subprocess
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import parse_qs, urlparse

from . import __version__
from .engine import EventError
from .store import Store

STATIC_DIR = Path(__file__).parent / "static"
TABLES = ("events", "reports", "breaks", "summary_md", "summary_html")


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def build_state(store: Store) -> Dict[str, Any]:
    with store.lock:
        now = time.time()
        aid = store.settings.get("active_assignment_id")
        active = store.assignments.get(aid) if aid else None
        rows = store.index_rows()
        for row in rows:
            row["status"] = store.assignments[row["assignment_id"]].status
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


def make_handler(store: Store):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"PaceTracker/{__version__}"

        def log_message(self, fmt: str, *args: Any) -> None:  # quiet console
            pass

        # ---- plumbing

        def _send(self, status: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def _json(self, obj: Any, status: int = 200) -> None:
            self._send(status, json.dumps(obj).encode("utf-8"), "application/json; charset=utf-8")

        def _check_host(self) -> None:
            # Defend against DNS rebinding: only accept requests addressed to localhost.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if host not in ("127.0.0.1", "localhost", "::1"):
                raise ApiError(403, "Forbidden host")

        def _body(self) -> Dict[str, Any]:
            # Requiring JSON forces a CORS preflight for cross-origin pages, which we never answer.
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                raise ApiError(415, "Content-Type must be application/json")
            n = int(self.headers.get("Content-Length") or 0)
            if n > 20_000_000:
                raise ApiError(413, "Request too large")
            try:
                data = json.loads(self.rfile.read(n) or b"{}")
            except json.JSONDecodeError:
                raise ApiError(400, "Invalid JSON")
            if not isinstance(data, dict):
                raise ApiError(400, "JSON body must be an object")
            return data

        def _handle(self, fn) -> None:
            try:
                self._check_host()
                fn()
            except ApiError as e:
                self._json({"error": str(e)}, e.status)
            except EventError as e:
                self._json({"error": str(e)}, 409)
            except Exception as e:  # pragma: no cover - last-resort guard
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        # ---- routing

        def do_GET(self) -> None:
            self._handle(self._get)

        def do_POST(self) -> None:
            self._handle(self._post)

        def _get(self) -> None:
            url = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if url.path == "/api/state":
                return self._json(build_state(store))
            if url.path == "/api/assignment":
                a = store.assignments.get(q.get("assignment_id", ""))
                if a is None:
                    raise ApiError(404, "Unknown assignment")
                with store.lock:
                    return self._json({"snapshot": a.snapshot(time.time(), store.history_reports(exclude_id=a.id))})
            if url.path == "/api/file":
                return self._file(q)
            return self._static(url.path)

        def _static(self, path: str) -> None:
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve() or not target.is_file():
                raise ApiError(404, "Not found")
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            self._send(200, target.read_bytes(), ctype)

        def _file(self, q: Dict[str, str]) -> None:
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
            self._send(200, p.read_bytes(), ctype, extra)

        def _post(self) -> None:
            path = urlparse(self.path).path
            body = self._body()
            if path == "/api/assignments":
                name = str(body.get("name", "")).strip()
                if not name:
                    raise ApiError(400, "Name is required")
                self._require_switchable(None)
                store.create_assignment(name, str(body.get("course", "") or ""), int(body.get("n_total", 0)),
                                        int(body.get("target_s", 900)), body.get("ts_ms"))
            elif path == "/api/activate":
                aid = body.get("assignment_id")
                if aid is not None and aid not in store.assignments:
                    raise ApiError(404, "Unknown assignment")
                self._require_switchable(aid)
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
                aid = body.get("assignment_id")
                folder = store.folder(aid) if aid in store.assignments else store.dir
                _reveal(folder)
            elif path == "/api/import":
                a = store.import_events(str(body.get("csv", "")))
                return self._json({**build_state(store), "imported": a.id})
            else:
                raise ApiError(404, "Not found")
            self._json(build_state(store))

        def _require_switchable(self, new_id: Optional[str]) -> None:
            cur_id = store.settings.get("active_assignment_id")
            cur = store.assignments.get(cur_id) if cur_id else None
            if cur is not None and cur_id != new_id and cur.open_session is not None:
                raise ApiError(409, f"End the session in “{cur.name}” before switching assignments")

    return Handler


def _reveal(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    system = platform.system()
    cmd = {"Darwin": ["open", str(folder)], "Windows": ["explorer", str(folder)]}.get(system, ["xdg-open", str(folder)])
    try:
        subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as e:
        raise ApiError(500, f"Could not open folder: {e}")


def serve(store: Store, port: int) -> ThreadingHTTPServer:
    """Bind to the first free port at or above `port` on 127.0.0.1."""
    last_err: Optional[OSError] = None
    for p in range(port, port + 20):
        try:
            return ThreadingHTTPServer(("127.0.0.1", p), make_handler(store))
        except OSError as e:
            last_err = e
    raise SystemExit(f"No free port in {port}–{port + 19}: {last_err}")
