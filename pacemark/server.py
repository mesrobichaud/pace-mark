"""Local HTTP server, using only the standard library. It listens on 127.0.0.1 and serves the UI
and the JSON API.

The API itself is in ``api.py``. This module adds only the HTTP parts: the host check, JSON body
parsing, static files and opening folders.
"""
from __future__ import annotations

import json
import mimetypes
import platform
import subprocess
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from . import __version__
from .api import ApiError, Response, dispatch
from .idle import idle_seconds
from .store import Store

STATIC_DIR = Path(__file__).parent / "static"


def make_handler(store: Store):
    class Handler(BaseHTTPRequestHandler):
        server_version = f"PaceMark/{__version__}"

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
            # Accept only requests addressed to localhost. This blocks DNS rebinding attacks.
            host = (self.headers.get("Host") or "").rsplit(":", 1)[0].strip("[]")
            if host not in ("127.0.0.1", "localhost", "::1"):
                raise ApiError(403, "Forbidden host")

        def _body(self) -> Dict[str, Any]:
            # Requiring JSON forces a CORS preflight for cross-origin pages, which this server never answers.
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
            except Exception as e:  # pragma: no cover, last-resort catch
                self._json({"error": f"{type(e).__name__}: {e}"}, 500)

        # ---- routing

        def do_GET(self) -> None:
            self._handle(self._get)

        def do_POST(self) -> None:
            self._handle(self._post)

        def _get(self) -> None:
            r = dispatch(store, "GET", self.path, idle=idle_seconds)
            if r is None:
                r = self._static(self.path.split("?", 1)[0])
            self._reply(r)

        def _post(self) -> None:
            body = self._body()
            r = dispatch(store, "POST", self.path, body, reveal=_reveal)
            self._reply(r or Response(404, b'{"error": "Not found"}', "application/json; charset=utf-8", {}))

        def _reply(self, r: Response) -> None:
            self._send(r.status, r.body, r.ctype, r.headers)

        def _static(self, path: str) -> Response:
            rel = "index.html" if path in ("/", "") else path.lstrip("/")
            target = (STATIC_DIR / rel).resolve()
            if STATIC_DIR.resolve() not in target.parents and target != STATIC_DIR.resolve() or not target.is_file():
                raise ApiError(404, "Not found")
            ctype = mimetypes.guess_type(str(target))[0] or "application/octet-stream"
            if ctype.startswith("text/") or ctype in ("application/javascript",):
                ctype += "; charset=utf-8"
            return Response(200, target.read_bytes(), ctype, {})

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
