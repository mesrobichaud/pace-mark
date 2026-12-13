"""Store (CSV persistence) and HTTP server tests."""
from __future__ import annotations

import csv
import http.client
import json
import tempfile
import threading
import unittest
from pathlib import Path

from pacemark import engine
from pacemark.engine import Assignment, EventError
from pacemark.server import serve
from pacemark.store import Store, parse_events_csv

from tests.helpers import T0

MS = 1000


def read_csv(p: Path):
    with open(p, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.store = Store(self.dir)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, name="ENG 123 Lab 3", n=10, t=900, start=T0):
        a = self.store.create_assignment(name, "ENG 123", n, t, ts_ms=int(start * MS))
        return a.id

    def ev(self, aid, etype, t, **payload):
        a, _ = self.store.append_event(aid, etype, payload, ts_ms=(T0 + t) * MS)
        return a

    def run_ac1(self, aid):
        self.ev(aid, engine.SESSION_START, 0)
        for t in (840, 1800, 2730):
            self.ev(aid, engine.REPORT_FINISHED, t)

    def test_file_layout_and_naming(self):
        aid = self.make()
        self.assertRegex(aid, r"^\d{4}-\d{2}-\d{2}_eng-123-lab-3$")
        for table in ("events", "reports", "breaks"):
            self.assertTrue((self.dir / aid / f"{aid}_{table}.csv").exists(), table)
        self.assertTrue((self.dir / "assignments.csv").exists())
        self.assertNotEqual(self.make(), aid)  # the same name on the same day still gets a unique id

    def test_persistence_across_restart(self):  # FR-17
        aid = self.make()
        self.run_ac1(aid)
        self.ev(aid, engine.BREAK_START, 2800)
        reloaded = Store(self.dir)
        a = reloaded.assignments[aid]
        self.assertEqual(a.graded, 3)
        self.assertEqual(a.status, "break")
        self.assertEqual(reloaded.settings["active_assignment_id"], aid)

    def test_rejected_event_not_stored(self):
        aid = self.make()
        before = (self.dir / aid / f"{aid}_events.csv").read_text()
        with self.assertRaises(EventError):
            self.ev(aid, engine.REPORT_FINISHED, 10)  # no session
        self.assertEqual((self.dir / aid / f"{aid}_events.csv").read_text(), before)
        self.assertEqual(len(self.store.assignments[aid].events), 1)

    def test_uid_dedup_and_monotonic_clamp(self):
        aid = self.make()
        self.store.append_event(aid, engine.SESSION_START, {}, ts_ms=(T0 + 100) * MS, uid="u1")
        _, new = self.store.append_event(aid, engine.SESSION_START, {}, ts_ms=(T0 + 100) * MS, uid="u1")
        self.assertFalse(new)
        # retry after a server restart (in-memory uid set lost) is still deduplicated
        restarted = Store(self.dir)
        _, new = restarted.append_event(aid, engine.SESSION_START, {}, ts_ms=(T0 + 100) * MS, uid="u1")
        self.assertFalse(new)
        self.assertEqual(len(restarted.assignments[aid].events), 2)
        self.store = restarted
        a, _ = self.store.append_event(aid, engine.BREAK_START, {}, ts_ms=(T0 + 50) * MS)  # an earlier timestamp is clamped
        self.assertAlmostEqual(a.breaks[0].start_ts, T0 + 100, places=2)

    def test_reports_csv_columns_and_values(self):
        aid = self.make()
        self.run_ac1(aid)
        rows = read_csv(self.dir / aid / f"{aid}_reports.csv")
        self.assertEqual(list(rows[0].keys())[:4], ["assignment_id", "session_id", "report_index", "label"])
        self.assertNotIn("excluded", rows[0])
        self.assertEqual([r["active_s"] for r in rows], ["840", "960", "930"])
        self.assertEqual([r["deviation_s"] for r in rows], ["-60", "60", "30"])
        self.assertEqual(rows[0]["label"], "1")

    def test_old_log_with_excluded_event_loads(self):
        # REPORT_EXCLUDED is no longer sent, but old events logs contain it. It is ignored on replay.
        aid = self.make()
        self.run_ac1(aid)
        self.ev(aid, engine.REPORT_EXCLUDED, 2731, report_index=2, excluded=True)
        reloaded = Store(self.dir)
        a = reloaded.assignments[aid]
        self.assertEqual(a.graded, 3)
        self.assertEqual(engine.deviation_stats(a.reports)["count"], 3)
        idx = {r["assignment_id"]: r for r in read_csv(self.dir / "assignments.csv")}[aid]
        self.assertNotIn("n_excluded", idx)
        self.assertEqual(float(idx["mean_report_s"]), 910.0)
        self.assertEqual(len(read_csv(self.dir / aid / f"{aid}_reports.csv")), 3)

    def test_breaks_csv_holds_breaks_and_overhead(self):
        aid = self.make()
        self.ev(aid, engine.SESSION_START, 0)
        self.ev(aid, engine.OVERHEAD_START, 100)
        self.ev(aid, engine.OVERHEAD_END, 400, reason="calibration")
        self.ev(aid, engine.BREAK_START, 500)
        self.ev(aid, engine.BREAK_END, 560, reason="personal")
        rows = read_csv(self.dir / aid / f"{aid}_breaks.csv")
        self.assertEqual([(r["kind"], r["break_index"], r["duration_s"], r["reason"]) for r in rows],
                         [("overhead", "1", "300", "calibration"), ("break", "1", "60", "personal")])
        idx = {r["assignment_id"]: r for r in read_csv(self.dir / "assignments.csv")}[aid]
        self.assertEqual(idx["overhead_s"], "300")
        self.assertEqual(idx["break_s"], "60")

    def test_events_csv_format(self):
        aid = self.make()
        self.run_ac1(aid)
        rows = read_csv(self.dir / aid / f"{aid}_events.csv")
        self.assertEqual(list(rows[0].keys()), ["event_id", "assignment_id", "session_id", "timestamp",
                                                "event_type", "payload"])
        self.assertEqual([r["event_id"] for r in rows], ["1", "2", "3", "4", "5"])
        self.assertEqual(rows[1]["session_id"], "1")
        self.assertRegex(rows[1]["timestamp"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}[+-]\d\d:\d\d$")
        json.loads(rows[0]["payload"])

    def test_ac8_completion_outputs_match_recomputation(self):
        aid = self.make()
        self.run_ac1(aid)
        self.ev(aid, engine.BREAK_START, 2800)
        self.ev(aid, engine.BREAK_END, 3100, reason="meal", note="lunch")
        self.ev(aid, engine.REPORT_FINISHED, 3400)
        self.ev(aid, engine.ASSIGNMENT_COMPLETED, 3401, set_n_to_graded=True)
        folder = self.dir / aid
        for f in ("events.csv", "reports.csv", "breaks.csv", "summary.md", "summary.html"):
            self.assertTrue((folder / f"{aid}_{f}").exists(), f)
        # Recompute from events.csv alone and compare with every derived file.
        a = Assignment.replay(parse_events_csv((folder / f"{aid}_events.csv").read_text()))
        reports = read_csv(folder / f"{aid}_reports.csv")
        self.assertEqual([int(r["active_s"]) for r in reports], [r.active_s for r in a.reports])
        breaks = read_csv(folder / f"{aid}_breaks.csv")
        self.assertEqual(int(breaks[0]["duration_s"]), 300)
        self.assertEqual(breaks[0]["reason"], "meal")
        idx = {r["assignment_id"]: r for r in read_csv(self.dir / "assignments.csv")}[aid]
        self.assertEqual(int(idx["n_graded"]), 4)
        self.assertEqual(int(idx["n_total"]), 4)
        self.assertEqual(int(idx["active_s"]), 840 + 960 + 930 + 370)
        self.assertEqual(int(idx["break_s"]), 300)
        self.assertEqual(int(idx["wall_s"]), 3401)  # the session closes at completion, and the last second belongs to no report
        self.assertTrue(idx["completed_ts"])
        md = (folder / f"{aid}_summary.md").read_text()
        self.assertIn("ENG 123 Lab 3", md)

    def test_ac9_history_across_assignments(self):
        a1 = self.make("Lab 1")
        self.run_ac1(a1)
        self.ev(a1, engine.ASSIGNMENT_COMPLETED, 2731)
        a2 = self.make("Lab 2", t=600, start=T0 + 3000)
        self.ev(a2, engine.SESSION_START, 3000)
        self.ev(a2, engine.REPORT_FINISHED, 3660)
        self.ev(a2, engine.ASSIGNMENT_COMPLETED, 3661)
        hist = self.store.history_reports()
        self.assertEqual(len(hist), 4)
        self.assertEqual(len(self.store.history_reports(exclude_id=a1)), 1)

    def test_import_roundtrip(self):
        aid = self.make()
        self.run_ac1(aid)
        text = (self.dir / aid / f"{aid}_events.csv").read_text()
        other = Store(Path(self.tmp.name) / "other")
        a = other.import_events(text)
        self.assertEqual(a.graded, 3)
        with self.assertRaises(EventError):
            other.import_events(text)  # already exists

    def test_no_checkpoints_csv_without_checkpoints(self):
        aid = self.make()
        self.run_ac1(aid)
        self.assertFalse((self.dir / aid / f"{aid}_checkpoints.csv").exists())
        payload = json.loads(read_csv(self.dir / aid / f"{aid}_events.csv")[0]["payload"])
        self.assertNotIn("checkpoints", payload)

    def test_checkpoints_csv(self):
        a = self.store.create_assignment("Lab 4", "", 5, 600, ts_ms=int(T0 * MS),
                                         checkpoints=[{"name": "Q1", "target_s": 120}, {"name": "Q2"}])
        aid = a.id
        self.ev(aid, engine.SESSION_START, 0)
        self.ev(aid, engine.CHECKPOINT_REACHED, 150, report_index=1, checkpoint=1)
        self.ev(aid, engine.REPORT_FINISHED, 500)
        rows = read_csv(self.dir / aid / f"{aid}_checkpoints.csv")
        self.assertEqual([(r["checkpoint"], r["name"], r["active_s"], r["expected_s"], r["deviation_s"],
                           r["ended_by"]) for r in rows],
                         [("1", "Q1", "150", "120", "30", "next part"), ("2", "Q2", "350", "480", "-130", "finish")])
        self.ev(aid, engine.ASSIGNMENT_COMPLETED, 501)
        md = (self.dir / aid / f"{aid}_summary.md").read_text()
        self.assertIn("## Checkpoints", md)
        self.assertIn("| Q1 | 1 | 02:30 | 02:00 | +00:30 |", md)
        self.assertTrue(Store(self.dir).assignments[aid].checkpoints)  # replays from events.csv


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.store = Store(Path(cls.tmp.name))
        cls.httpd = serve(cls.store, 18765)
        cls.port = cls.httpd.server_address[1]
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.tmp.cleanup()

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        h = {"Content-Type": "application/json"} if body is not None else {}
        h.update(headers or {})
        c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, data

    def test_flow(self):
        s, d = self.req("POST", "/api/assignments", {"name": "Srv", "n_total": 5, "target_s": 600})
        self.assertEqual(s, 200, d)
        aid = json.loads(d)["active"]["id"]
        s, d = self.req("POST", "/api/event", {"assignment_id": aid, "event_type": "SESSION_START"})
        self.assertEqual(s, 200, d)
        self.assertEqual(json.loads(d)["active"]["status"], "running")
        s, d = self.req("POST", "/api/event", {"assignment_id": aid, "event_type": "BREAK_END"})
        self.assertEqual(s, 409)
        self.assertIn("error", json.loads(d))
        s, d = self.req("POST", "/api/activate", {"assignment_id": None})
        self.assertEqual(s, 409)  # with a session open, it must end first
        s, d = self.req("GET", f"/api/file?assignment_id={aid}&table=events&download=1")
        self.assertEqual(s, 200)
        self.assertIn(b"SESSION_START", d)
        s, _ = self.req("GET", "/")
        self.assertIn(s, (200, 404))  # 404 only if the static UI is absent

    def test_security_guards(self):
        s, _ = self.req("GET", "/api/state", headers={"Host": "evil.example"})
        self.assertEqual(s, 403)
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        c.request("POST", "/api/settings", body="audio_cue=true",
                  headers={"Content-Type": "application/x-www-form-urlencoded"})
        self.assertEqual(c.getresponse().status, 415)
        c.close()
        s, _ = self.req("GET", "/../store.py")
        self.assertEqual(s, 404)


if __name__ == "__main__":
    unittest.main()
