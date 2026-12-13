"""The report-time trend popup of the Session average tile (issue #27): its markup and the state it draws from."""
from __future__ import annotations

import tempfile
import time
import unittest
from pathlib import Path

from demo import scenario
from pacemark.api import build_state
from pacemark.store import Store

STATIC = Path(__file__).resolve().parent.parent / "pacemark" / "static"


class TrendPopupMarkupTests(unittest.TestCase):
    def test_tile_opens_the_popup_and_is_keyboard_focusable(self):
        html = (STATIC / "index.html").read_text(encoding="utf-8")
        self.assertIn('<dialog id="dlg-trend" class="modal trend-dlg"', html)
        self.assertIn('id="trend-body"', html)
        tile = html[html.index('id="s-avg-tile"') - 40:html.index('id="s-avg"')]
        for attr in ('role="button"', 'tabindex="0"', 'aria-haspopup="dialog"', 'aria-controls="dlg-trend"'):
            self.assertIn(attr, tile)

    def test_app_wires_the_tile_and_redraws_while_open(self):
        js = (STATIC / "app.js").read_text(encoding="utf-8")
        self.assertIn("function renderTrend(a)", js)
        self.assertIn("if ($('dlg-trend').open) renderTrend(a);", js)
        self.assertIn("avgTile.addEventListener('click', () => openTrend(true));", js)
        # A non-modal preview must not block the keyboard shortcuts or the page's scrolling.
        self.assertIn("document.querySelector('dialog:modal')", js)
        css = (STATIC / "style.css").read_text(encoding="utf-8")
        self.assertIn("html:has(dialog:modal)", css)


class TrendPopupStateTests(unittest.TestCase):
    """The popup reads every finished report of the assignment from the active state."""

    def test_reports_carry_what_the_chart_needs(self):
        for seed in range(10):
            with self.subTest(seed=seed):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                store = Store(Path(tmp.name))
                scenario.build(store, seed, "marking", time.time())
                a = build_state(store)["active"]
                self.assertTrue(a["reports"])
                session_ids = {s["id"] for s in a["sessions"]}
                self.assertIn(a["stats"]["session_id"], session_ids)
                for r in a["reports"]:
                    for key in ("report_index", "label", "session_id", "active_s", "target_s"):
                        self.assertIn(key, r)
                    self.assertIn(r["session_id"], session_ids)
                    self.assertGreater(r["target_s"], 0)
                # The whole assignment, not only the current session.
                self.assertEqual(len(a["reports"]), a["graded"])


if __name__ == "__main__":
    unittest.main()
