"""The browser demo's scenario generator and the API dispatch it relies on."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from demo import scenario
from pacemark.api import build_state, dispatch
from pacemark.store import Store

STATUS = {"marking": "running", "warning": "running", "over": "running", "break": "break",
          "overhead": "overhead", "idle": "idle", "fresh": "idle", "away": "running"}


class ScenarioTests(unittest.TestCase):
    def build(self, seed, name=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = Store(Path(tmp.name))
        now = time.time()
        info = scenario.build(store, seed, name, now)
        return store, info, now

    def test_every_scenario_replays_and_lands_in_its_state(self):
        for name in scenario.SCENARIOS:
            for seed in range(15):
                with self.subTest(scenario=name, seed=seed):
                    store, info, now = self.build(seed, name)
                    s = build_state(store)
                    a = s["active"]
                    self.assertEqual(a["id"], info["assignment_id"])
                    self.assertEqual(a["status"], STATUS[name])
                    self.assertEqual(s["summary_errors"], {})
                    self.assertLessEqual(a["last_event"]["ts_ms"], now * 1000 + 1)
                    # No assignment except the active one may have a session open.
                    for aid, other in store.assignments.items():
                        if aid != a["id"]:
                            self.assertIsNone(other.open_session)

    def test_target_relation(self):
        for seed in range(15):
            store, _, now = self.build(seed, "warning")
            a = store.assignments[store.settings["active_assignment_id"]]
            self.assertTrue(0.8 * a.target_s < a.t_cur(now) < a.target_s)
            store, _, now = self.build(seed, "over")
            a = store.assignments[store.settings["active_assignment_id"]]
            self.assertGreater(a.t_cur(now), a.target_s)

    def test_same_seed_same_history(self):
        s1, _, _ = self.build(7)
        s2, _, _ = self.build(7)
        rows = lambda s: [(r["name"], r["course"], r["n_total"], r["target_s"]) for r in s.index_rows()]
        self.assertEqual(rows(s1), rows(s2))

    def test_random_pick_covers_the_scenarios(self):
        seen = {scenario.build(Store(Path(tempfile.mkdtemp())), seed, None, time.time())["scenario"]
                for seed in range(80)}
        self.assertGreaterEqual(len(seen), 6)
        self.assertNotIn("fresh", seen)  # a new assignment is only started on request


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_static_paths_are_not_api(self):
        self.assertIsNone(dispatch(self.store, "GET", "/index.html"))

    def test_reveal_without_a_folder_opener(self):
        r = dispatch(self.store, "POST", "/api/reveal", {})
        self.assertEqual(r.status, 400)

    def test_event_flow(self):
        r = dispatch(self.store, "POST", "/api/assignments", {"name": "Lab 1", "n_total": 3, "target_s": 600})
        aid = json.loads(r.body)["active"]["id"]
        r = dispatch(self.store, "POST", "/api/event", {"assignment_id": aid, "event_type": "BREAK_END"})
        self.assertEqual(r.status, 409)
        r = dispatch(self.store, "GET", f"/api/file?assignment_id={aid}&table=events&download=1")
        self.assertEqual(r.status, 200)
        self.assertIn("attachment", r.headers["Content-Disposition"])


if __name__ == "__main__":
    unittest.main()
