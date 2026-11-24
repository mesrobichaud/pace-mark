#!/usr/bin/env python3
"""Build the static browser demo.

    python3 demo/build.py [OUT_DIR]      # default: _site

Copies the app's page (pacemarker/static), adds the demo shim (demo.js, demo.css), and bundles
the Python that runs in the browser (pacemarker/*.py plus demo/scenario.py and demo/bridge.py)
into py-bundle.json. Serve OUT_DIR with any static web server, e.g.

    python3 -m http.server -d _site 8000
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
STATIC = ROOT / "pacemarker" / "static"
PY_FILES = sorted((ROOT / "pacemarker").glob("*.py")) + [DEMO / "scenario.py", DEMO / "bridge.py"]


def insert(html: str, anchor: str, text: str, before: bool = True) -> str:
    if html.count(anchor) != 1:
        raise SystemExit(f"build: expected exactly one {anchor!r} in index.html")
    return html.replace(anchor, text + anchor if before else anchor + text)


def build(out: Path) -> None:
    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(STATIC, out)
    for name in ("demo.js", "demo.css"):
        shutil.copy2(DEMO / name, out / name)

    page = out / "index.html"
    html = page.read_text(encoding="utf-8")
    html = insert(html, '<link rel="stylesheet" href="style.css">', '\n<link rel="stylesheet" href="demo.css">',
                  before=False)
    html = insert(html, '<script src="app.js"></script>', '<script src="demo.js"></script>\n')
    html = html.replace("<title>Pace Marker</title>", "<title>Pace Marker demo</title>")
    page.write_text(html, encoding="utf-8")

    bundle = {str(p.relative_to(ROOT)).replace("\\", "/"): p.read_text(encoding="utf-8") for p in PY_FILES}
    (out / "py-bundle.json").write_text(json.dumps(bundle), encoding="utf-8")
    (out / ".nojekyll").write_text("", encoding="utf-8")
    print(f"Built the demo in {out} ({len(bundle)} Python files)")


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "_site")
