"""Overhead: marking work not attributed to any report (issue #2).

Overhead counts toward on-task time only. Report times, budget, balance, pace, ETA and
Performance (deviation) statistics are identical with and without it.
"""
from __future__ import annotations

import unittest

from pacetracker.engine import (
    ASSIGNMENT_COMPLETED, BREAK_END, BREAK_START, GAP_CLASSIFIED, OVERHEAD_END, OVERHEAD_START,
    REPORT_FINISHED, REPORT_UNDONE, SESSION_END, SESSION_START, EventError, deviation_stats,
    summary_stats,
)

from tests.helpers import Log


def base() -> Log:
    """Session start, report 1 at 14:00, then 5:00 into report 2."""
    return Log(n_total=3, target_s=900).add(SESSION_START).wait(840).add(REPORT_FINISHED).wait(300)


def check_invariant(tc: unittest.TestCase, a, now: float) -> None:
    """Every moment of a session is report time, overhead or break (while a report is in progress)."""
    tc.assertAlmostEqual(a.wall_total(now), a.active_total(now) + a.overhead_total(now) + a.break_total(now),
                         places=2)


class Overhead(unittest.TestCase):
    def test_overhead_excluded_from_report_counted_on_task(self):
        log = base().add(OVERHEAD_START).wait(600).add(OVERHEAD_END, reason="cross-check", note="Q3")
        log.wait(400).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports[1].active_s, 700)
        self.assertAlmostEqual(a.overhead_total(log.now), 600)
        self.assertAlmostEqual(a.active_total(log.now), 840 + 700)
        self.assertAlmostEqual(a.on_task_total(log.now), 840 + 700 + 600)
        o = a.overhead[0].to_dict(a.id)
        self.assertEqual((o["kind"], o["duration_s"], o["during_report_index"]), ("overhead", 600, 2))
        self.assertEqual((o["reason"], o["note"]), ("cross-check", "Q3"))
        self.assertEqual(a.breaks, [])
        check_invariant(self, a, log.now)

    def test_report_metrics_identical_without_overhead(self):
        with_oh = base().add(OVERHEAD_START).wait(600).add(OVERHEAD_END).wait(400).add(REPORT_FINISHED)
        without = base().wait(400).add(REPORT_FINISHED)
        a, b = with_oh.replay(), without.replay()
        self.assertEqual([r.active_s for r in a.reports], [r.active_s for r in b.reports])
        self.assertEqual(deviation_stats(a.reports), deviation_stats(b.reports))
        self.assertEqual(a.balance_completed(), b.balance_completed())
        self.assertEqual(a.pace(), b.pace())
        self.assertAlmostEqual(a.budget_remaining(with_oh.now), b.budget_remaining(without.now))
        self.assertAlmostEqual(a.projected_remaining(with_oh.now), b.projected_remaining(without.now))

    def test_report_clock_frozen_during_overhead(self):
        log = base().add(OVERHEAD_START).wait(120)
        a = log.replay()
        self.assertEqual(a.status, "overhead")
        self.assertAlmostEqual(a.t_cur(log.now), 300)
        self.assertAlmostEqual(a.t_cur(log.now + 50), 300)
        self.assertAlmostEqual(a.overhead_total(log.now), 120)
        snap = a.snapshot(log.now)
        self.assertIsNone(snap["current"]["mark_ms"])
        self.assertEqual(snap["open_overhead"]["during_report_index"], 2)
        self.assertEqual(snap["closed"]["overhead_count"], 1)
        check_invariant(self, a, log.now)

    def test_state_rules(self):
        log = base().add(OVERHEAD_START)
        for etype in (REPORT_FINISHED, BREAK_START, OVERHEAD_START):
            with self.assertRaises(EventError, msg=etype):
                log.replay().apply(_ev(log, etype))
        with self.assertRaises(EventError):  # overhead from a break
            b = base().add(BREAK_START)
            b.replay().apply(_ev(b, OVERHEAD_START))
        with self.assertRaises(EventError):  # nothing to end
            b = base()
            b.replay().apply(_ev(b, OVERHEAD_END))
        with self.assertRaises(EventError):  # no session
            b = Log()
            b.replay().apply(_ev(b, OVERHEAD_START))

    def test_session_end_closes_overhead(self):
        log = base().add(OVERHEAD_START).wait(200).add(SESSION_END).wait(5000).add(SESSION_START).wait(100)
        a = log.replay()
        self.assertEqual(a.status, "running")
        self.assertAlmostEqual(a.overhead[0].duration(), 200)
        self.assertAlmostEqual(a.t_cur(log.now), 400)

    def test_complete_during_overhead(self):
        log = base().add(OVERHEAD_START).wait(60).add(ASSIGNMENT_COMPLETED)
        a = log.replay()
        self.assertTrue(a.is_completed)
        self.assertAlmostEqual(a.overhead[0].duration(), 60)

    def test_overhead_after_last_report(self):
        log = Log(n_total=1, target_s=900).add(SESSION_START).wait(800).add(REPORT_FINISHED)
        log.wait(30).add(OVERHEAD_START).wait(900).add(OVERHEAD_END, reason="feedback")
        a = log.replay()
        self.assertEqual(a.remaining, 0)
        self.assertAlmostEqual(a.on_task_total(log.now), 800 + 900)
        self.assertEqual(a.overhead[0].during_report_index, 2)  # i.e. after report #1

    def test_undo_reassigns_overhead_report(self):
        log = base().add(OVERHEAD_START).wait(60).add(OVERHEAD_END).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.overhead[0].during_report_index, 1)
        self.assertAlmostEqual(a.t_cur(log.now), 840 + 300)

    def test_old_logs_replay_unchanged(self):
        log = base().add(BREAK_START).wait(60).add(BREAK_END).wait(100).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.overhead, [])
        self.assertEqual(a.breaks[0].kind, "break")
        self.assertEqual(a.reports[1].active_s, 400)


class OverheadGaps(unittest.TestCase):
    def gap(self, log: Log, cls: str, dt: float = 600) -> "tuple":
        start = log.iso(log.t)
        log.wait(dt).add(GAP_CLASSIFIED, classification=cls, gap_start=start)
        return log, log.replay()

    def test_running_gap_as_overhead(self):
        log, a = self.gap(base(), "overhead")
        self.assertEqual(a.status, "running")
        self.assertAlmostEqual(a.t_cur(log.now), 300)
        self.assertAlmostEqual(a.overhead_total(log.now), 600)
        self.assertEqual(a.overhead[0].source, "gap")
        check_invariant(self, a, log.now)

    def test_break_gap_as_overhead(self):
        log, a = self.gap(base().add(BREAK_START), "overhead")
        self.assertEqual(a.status, "running")
        self.assertAlmostEqual(a.break_total(log.now), 0)
        self.assertAlmostEqual(a.overhead_total(log.now), 600)
        check_invariant(self, a, log.now)

    def test_overhead_gap_continues(self):
        log, a = self.gap(base().add(OVERHEAD_START), "overhead")
        self.assertEqual(a.status, "overhead")
        self.assertAlmostEqual(a.overhead_total(log.now), 600)

    def test_overhead_gap_as_active(self):
        log, a = self.gap(base().add(OVERHEAD_START), "active")
        self.assertEqual(a.status, "running")
        self.assertAlmostEqual(a.overhead_total(log.now), 0)
        self.assertAlmostEqual(a.t_cur(log.now), 900)
        check_invariant(self, a, log.now)

    def test_overhead_gap_as_break_then_overhead_resumes(self):
        log = base().add(OVERHEAD_START, ).wait(100)
        log, a = self.gap(log, "break")
        self.assertEqual(a.status, "overhead")
        self.assertAlmostEqual(a.break_total(log.now), 600)
        self.assertAlmostEqual(a.overhead_total(log.now + 30), 130)
        self.assertEqual(len(a.overhead), 2)
        check_invariant(self, a, log.now + 30)

    def test_overhead_gap_as_session_end(self):
        log = base().add(OVERHEAD_START).wait(100)
        log, a = self.gap(log, "session_end")
        self.assertEqual(a.status, "idle")
        self.assertAlmostEqual(a.overhead_total(), 100)


class OverheadSummary(unittest.TestCase):
    def test_summary_stats(self):
        log = base().add(OVERHEAD_START).wait(600).add(OVERHEAD_END, reason="rubric").wait(400).add(REPORT_FINISHED)
        log.add(OVERHEAD_START).wait(300).add(OVERHEAD_END, reason="rubric")
        log.add(OVERHEAD_START).wait(100).add(OVERHEAD_END).wait(500).add(REPORT_FINISHED)
        log.add(ASSIGNMENT_COMPLETED)
        a = log.replay()
        st = summary_stats(a, [], [a])  # an assignment is never its own history
        oh = st["overhead"]
        self.assertEqual(oh["count"], 3)
        self.assertAlmostEqual(oh["total_s"], 1000)
        self.assertAlmostEqual(st["on_task_s"], st["active_s"] + 1000)
        self.assertAlmostEqual(oh["ratio_to_on_task"], 1000 / st["on_task_s"])
        self.assertEqual([(r["reason"], r["count"]) for r in oh["by_reason"]], [("rubric", 2), ("", 1)])
        self.assertEqual(oh["historical"]["assignments"], 0)
        self.assertAlmostEqual(sum(s["overhead_s"] for s in st["sessions"]), 1000)


def _ev(log: Log, event_type: str, **payload):
    return {"event_id": len(log.events) + 1, "assignment_id": log.aid, "session_id": 0,
            "timestamp": log.iso(log.t), "event_type": event_type, "payload": payload}


if __name__ == "__main__":
    unittest.main()
