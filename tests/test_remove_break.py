"""BREAK_REMOVED: a break recorded in error is removed, its time either left out or counted on its report (#26)."""
from __future__ import annotations

import json
import unittest

from pacemark.engine import (BREAK_END, BREAK_REMOVED, BREAK_START, GAP_CLASSIFIED, PARAM_CHANGED, REPORT_FINISHED,
                             REPORT_LABELED, REPORT_SET_ASIDE, REPORT_UNDONE, SESSION_END, SESSION_START, EventError,
                             summary_stats)
from pacemark.summary import generate

from tests.helpers import T0, Log
from tests.test_set_aside import check_conserved

NIGHT = 10 * 3600


def overnight(n_total: int = 10) -> Log:
    """Report #1 finished in 600 s; #2 runs 300 s, then a 10-hour break, then 200 s more."""
    log = Log(n_total=n_total, target_s=900)
    log.add(SESSION_START)
    log.wait(600).add(REPORT_FINISHED)
    log.wait(300).add(BREAK_START).wait(NIGHT).add(BREAK_END).wait(200)
    return log


class RemoveWithoutMarkingTime(unittest.TestCase):
    def test_time_leaves_the_session(self):
        log = overnight()
        log.add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        self.assertEqual(a.breaks, [])
        self.assertEqual([b.index for b in a.removed_breaks], [1])
        self.assertAlmostEqual(a.break_total(log.now), 0.0)
        self.assertAlmostEqual(a.wall_total(log.now), 1100.0)
        self.assertAlmostEqual(a.t_cur(log.now), 500.0)  # the report's own time is unchanged
        self.assertAlmostEqual(a.cur.break_s_within, 0.0)
        self.assertEqual(len(a.sessions), 1)
        check_conserved(self, a, log.now)

    def test_after_the_session_ended(self):
        log = overnight()
        log.add(SESSION_END).wait(3600).add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        self.assertAlmostEqual(a.wall_total(), 1100.0)
        log.wait(60).add(SESSION_START).wait(100)
        a = log.replay()
        self.assertAlmostEqual(a.wall_total(log.now), 1200.0)
        check_conserved(self, a, log.now)

    def test_between_reports_only_without_marking_time(self):
        log = Log(n_total=1, target_s=900)
        log.add(SESSION_START).wait(600).add(REPORT_FINISHED)
        log.wait(5).add(BREAK_START).wait(NIGHT).add(BREAK_END)
        a = log.replay()
        self.assertEqual(a.breaks[0].during_report_index, 2)
        self.assertFalse(a.snapshot(log.now)["breaks"][0]["can_mark"])
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_REMOVED, break_index=1, count_as="report"))
        log.add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        self.assertAlmostEqual(a.break_total(log.now), 0.0)
        self.assertAlmostEqual(a.wall_total(log.now), 605.0)

    def test_new_break_numbers_stay_unique(self):
        log = overnight()
        log.add(BREAK_REMOVED, break_index=1, count_as="none")
        log.wait(10).add(BREAK_START).wait(30).add(BREAK_END)
        a = log.replay()
        self.assertEqual([b.index for b in a.breaks], [2])
        with self.assertRaises(EventError):  # already removed
            a.apply(_ev(log, BREAK_REMOVED, break_index=1, count_as="none"))

    def test_open_break_ends_the_session_when_it_started(self):
        log = Log(n_total=10, target_s=900)
        log.add(SESSION_START).wait(600).add(REPORT_FINISHED).wait(300).add(BREAK_START)
        start = log.t
        log.wait(NIGHT).add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        self.assertEqual(a.status, "idle")
        self.assertEqual(a.breaks, [])
        self.assertAlmostEqual(a.sessions[0].end_ts, T0 + start, places=2)
        self.assertAlmostEqual(a.wall_total(), 900.0)
        self.assertAlmostEqual(a.t_cur(log.now), 300.0)
        check_conserved(self, a, log.now)
        log.wait(60).add(SESSION_START).wait(100).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports[-1].active_s, 400)
        check_conserved(self, a, log.now)

    def test_open_break_cannot_be_marked_on_its_report(self):
        log = Log(n_total=10, target_s=900)
        log.add(SESSION_START).wait(300).add(BREAK_START).wait(600)
        a = log.replay()
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_REMOVED, break_index=1, count_as="report"))

    def test_rejects_bad_payloads(self):
        a = overnight().replay()
        log = overnight()
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_REMOVED, break_index=1, count_as="maybe"))
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_REMOVED, break_index=7, count_as="none"))
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_REMOVED, count_as="none"))


class RemoveMarkingTime(unittest.TestCase):
    def test_during_the_current_report(self):
        log = overnight()
        log.add(BREAK_REMOVED, break_index=1, count_as="report")
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 500.0 + NIGHT)
        self.assertAlmostEqual(a.break_total(log.now), 0.0)
        self.assertAlmostEqual(a.wall_total(log.now), 1100.0 + NIGHT)
        check_conserved(self, a, log.now)
        log.wait(10).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports[-1].active_s, 510 + NIGHT)
        self.assertEqual(a.reports[-1].break_s_within, 0)

    def test_finished_report_grows(self):
        log = overnight()
        log.add(REPORT_FINISHED).wait(100)
        a = log.replay()
        self.assertEqual(a.reports[1].active_s, 500)
        self.assertTrue(a.snapshot(log.now)["breaks"][0]["can_mark"])
        log.add(BREAK_REMOVED, break_index=1, count_as="report")
        a = log.replay()
        self.assertEqual(a.reports[1].active_s, 500 + NIGHT)
        self.assertEqual(a.balance_completed(), 300 + (900 - 500 - NIGHT))
        self.assertEqual(a.reports[1].break_s_within, 0)
        check_conserved(self, a, log.now)

    def test_set_aside_report_takes_the_time(self):
        log = Log(n_total=10, target_s=900)
        log.add(SESSION_START).wait(200).add(BREAK_START).wait(1000).add(BREAK_END).wait(100)
        log.add(REPORT_SET_ASIDE).wait(50)
        log.add(BREAK_REMOVED, break_index=1, count_as="report")
        a = log.replay()
        self.assertAlmostEqual(a.aside[0].active_exact, 1300.0)
        self.assertAlmostEqual(a.t_cur(log.now), 50.0)
        check_conserved(self, a, log.now)

    def test_report_number_used_again_after_error_label(self):
        """A break during a removed ("error") report is not counted on the new report with the same number."""
        log = Log(n_total=10, target_s=900)
        log.add(SESSION_START).wait(100).add(BREAK_START).wait(500).add(BREAK_END).wait(100)
        log.add(REPORT_FINISHED, label="error").wait(300)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertFalse(a.snapshot(log.now)["breaks"][0]["can_mark"])
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_REMOVED, break_index=1, count_as="report"))
        log.add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 300.0)
        check_conserved(self, a, log.now)

    def test_undo_after_removal_keeps_the_time(self):
        log = overnight()
        log.add(BREAK_REMOVED, break_index=1, count_as="report")
        log.add(REPORT_FINISHED).wait(20).add(REPORT_UNDONE)
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 520.0 + NIGHT)
        self.assertEqual(a.removed_breaks[0].during_report_index, 2)
        check_conserved(self, a, log.now)


class SnapshotAndSummary(unittest.TestCase):
    def test_snapshot_matches_totals(self):
        log = overnight()
        log.add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        snap = a.snapshot(log.now)
        json.dumps(snap)
        self.assertEqual(snap["breaks"], [])
        self.assertEqual([b["break_index"] for b in snap["removed_breaks"]], [1])
        self.assertEqual(snap["removed_breaks"][0]["count_as"], "none")
        self.assertAlmostEqual(snap["open_session"]["removed_s"], NIGHT)
        self.assertEqual(snap["closed"]["break_count"], 0)
        self.assertAlmostEqual(snap["closed"]["break_s"], 0.0)
        live_wall = snap["closed"]["wall_s"] + (log.now * 1000 - snap["open_session"]["start_ms"]) / 1000 \
            - snap["open_session"]["removed_s"]
        self.assertAlmostEqual(live_wall, a.wall_total(log.now), places=2)

    def test_summary_sessions_agree(self):
        log = overnight()
        log.add(BREAK_REMOVED, break_index=1, count_as="none").add(SESSION_END)
        a = log.replay()
        s = summary_stats(a)
        self.assertAlmostEqual(s["wall_s"], 1100.0)
        self.assertAlmostEqual(s["break_s"], 0.0)
        self.assertEqual(s["breaks"]["count"], 0)
        self.assertAlmostEqual(sum(x["wall_s"] for x in s["sessions"]), s["wall_s"])
        self.assertAlmostEqual(a.snapshot(log.now)["sessions"][0]["wall_s"], 1100)
        self.assertEqual(s["removed_break_rows"][0]["count_as"], "none")
        md, html = generate(a, [])
        for doc in (md, html):
            self.assertIn("Removed break #", doc)
            self.assertIn("not counted", doc)


class LongBreakOnReturn(unittest.TestCase):
    """The gap dialog during an open break: keep it, or end the session when the break started."""

    def test_keep_as_break(self):
        log = Log(n_total=10, target_s=900)
        log.add(SESSION_START).wait(300).add(BREAK_START)
        last = log.t
        log.wait(NIGHT).add(GAP_CLASSIFIED, classification="break", gap_start=log.iso(last))
        a = log.replay()
        self.assertEqual(a.status, "break")
        self.assertAlmostEqual(a.break_total(log.now), NIGHT)

    def test_end_when_the_break_started_after_other_events(self):
        log = Log(n_total=10, target_s=900)
        log.add(SESSION_START).wait(300).add(BREAK_START)
        start = log.t
        log.wait(60).add(REPORT_LABELED, report_index="current", label="S1")
        log.wait(30).add(PARAM_CHANGED, n_total=12)
        log.wait(NIGHT).add(BREAK_REMOVED, break_index=1, count_as="none")
        a = log.replay()
        self.assertEqual(a.status, "idle")
        self.assertAlmostEqual(a.sessions[0].end_ts, T0 + start, places=2)
        self.assertAlmostEqual(a.wall_total(), 300.0)
        check_conserved(self, a, log.now)


def _ev(log: Log, etype: str, **payload):
    return {"event_id": 999, "assignment_id": log.aid, "session_id": 0, "timestamp": log.iso(log.t),
            "event_type": etype, "payload": payload}


if __name__ == "__main__":
    unittest.main()
