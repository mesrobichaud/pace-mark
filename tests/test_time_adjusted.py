"""Correcting the current report's elapsed time (REPORT_TIME_ADJUSTED)."""
from __future__ import annotations

import json
import unittest

from pacemark import summary
from pacemark.engine import (ASSIGNMENT_COMPLETED, BREAK_END, BREAK_START, OVERHEAD_START, REPORT_FINISHED,
                             REPORT_PICKED_UP, REPORT_SET_ASIDE, REPORT_TIME_ADJUSTED, REPORT_UNDONE, SESSION_END,
                             SESSION_START, EventError, summary_stats)

from tests.helpers import Log
from tests.test_set_aside import check_conserved


def started(n_total: int = 10) -> Log:
    log = Log(n_total=n_total, target_s=900)
    log.add(SESSION_START)
    return log


def adjust(log: Log, index: int, elapsed_s) -> Log:
    return log.add(REPORT_TIME_ADJUSTED, report_index=index, elapsed_s=elapsed_s)


class Lowering(unittest.TestCase):
    def test_removed_time_counts_as_break(self):
        log = started()
        log.wait(1200)
        adjust(log, 1, 300)  # forgot to pause for 15 minutes
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 300.0)
        self.assertAlmostEqual(a.break_total(log.now), 900.0)
        self.assertAlmostEqual(a.removed_total(), 900.0)
        self.assertEqual(a.added_total(), 0.0)
        check_conserved(self, a, log.now)
        log.wait(60)
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 360.0)  # the timer carries on from the new value
        check_conserved(self, a, log.now)

    def test_finished_report_keeps_the_new_time(self):
        log = started()
        log.wait(1200)
        adjust(log, 1, 300).wait(100).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports[0].active_s, 400)
        self.assertEqual(a.balance_completed(), 500)
        self.assertAlmostEqual(a.active_total(log.now), 400.0)
        check_conserved(self, a, log.now)

    def test_balance_and_projection_use_the_new_time(self):
        log = started()
        log.wait(1500)
        a = log.replay()
        self.assertAlmostEqual(a.balance_live(log.now), -600.0)
        adjust(log, 1, 600)
        a = log.replay()
        self.assertAlmostEqual(a.balance_live(log.now), 0.0)
        self.assertAlmostEqual(a.projected_remaining(log.now), 10 * 900 - 600)

    def test_on_break(self):
        log = started()
        log.wait(500).add(BREAK_START).wait(100)
        adjust(log, 1, 200)
        a = log.replay()
        self.assertEqual(a.status, "break")
        self.assertAlmostEqual(a.t_cur(log.now), 200.0)
        self.assertAlmostEqual(a.break_total(log.now), 100.0 + 300.0)
        check_conserved(self, a, log.now)
        log.wait(50).add(BREAK_END).wait(10)
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 210.0)
        check_conserved(self, a, log.now)

    def test_to_zero(self):
        log = started()
        log.wait(90)
        adjust(log, 1, 0)
        self.assertAlmostEqual(log.replay().t_cur(log.now), 0.0)


class Raising(unittest.TestCase):
    def test_added_time_is_reported_separately(self):
        log = started()
        log.wait(60)
        adjust(log, 1, 600)  # started marking 9 minutes before pressing Start
        log.wait(30)
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 630.0)
        self.assertAlmostEqual(a.added_total(), 540.0)
        self.assertEqual(a.removed_total(), 0.0)
        self.assertAlmostEqual(a.break_total(log.now), 0.0)
        self.assertAlmostEqual(a.wall_total(log.now) + a.added_total(),
                               a.active_total(log.now) + a.break_total(log.now) + a.overhead_total(log.now))

    def test_finish_and_totals(self):
        log = started()
        log.wait(60)
        adjust(log, 1, 1000).wait(20).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports[0].active_s, 1020)
        self.assertEqual(a.balance_completed(), -120)

    def test_two_corrections(self):
        log = started()
        log.wait(100)
        adjust(log, 1, 400).wait(100)
        adjust(log, 1, 200)
        a = log.replay()
        self.assertAlmostEqual(a.added_total(), 300.0)
        self.assertAlmostEqual(a.removed_total(), 300.0)
        self.assertAlmostEqual(a.t_cur(log.now), 200.0)


class Invalid(unittest.TestCase):
    def assertRejected(self, log: Log, msg: str = ""):
        with self.assertRaises(EventError) as cm:
            log.replay()
        if msg:
            self.assertIn(msg, str(cm.exception))

    def test_bad_values(self):
        for bad in (-1, "abc", None, "", "5:00"):
            log = started().wait(60)
            adjust(log, 1, bad)
            self.assertRejected(log, "elapsed_s")

    def test_missing_value(self):
        log = started().wait(60).add(REPORT_TIME_ADJUSTED, report_index=1)
        self.assertRejected(log, "elapsed_s")

    def test_not_the_current_report(self):
        log = started().wait(60).add(REPORT_FINISHED).wait(10)
        adjust(log, 1, 30)
        self.assertRejected(log, "not the current report")

    def test_before_start_and_after_session_end(self):
        log = Log()
        adjust(log, 1, 30)
        self.assertRejected(log, "only while")
        log = started().wait(60).add(SESSION_END).wait(10)
        adjust(log, 1, 30)
        self.assertRejected(log, "only while")

    def test_during_overhead(self):
        log = started().wait(60).add(OVERHEAD_START).wait(10)
        adjust(log, 1, 30)
        self.assertRejected(log, "only while")

    def test_all_reports_graded(self):
        log = started(n_total=1).wait(60).add(REPORT_FINISHED).wait(10)
        adjust(log, 2, 30)
        self.assertRejected(log, "only while")

    def test_completed(self):
        log = started().wait(60).add(ASSIGNMENT_COMPLETED).wait(10)
        adjust(log, 1, 30)
        self.assertRejected(log, "read-only")


class Undo(unittest.TestCase):
    def test_undoing_a_finish_keeps_the_corrected_time(self):
        log = started()
        log.wait(1200)
        adjust(log, 1, 300).wait(100).add(REPORT_FINISHED).wait(50).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertAlmostEqual(a.t_cur(log.now), 450.0)
        self.assertEqual(a.graded, 0)
        check_conserved(self, a, log.now)

    def test_correction_after_finish_moves_with_undo(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED).wait(500)
        adjust(log, 2, 100).wait(10).add(REPORT_UNDONE)  # report 2's time merges back into report 1
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertAlmostEqual(a.t_cur(log.now), 710.0)
        self.assertEqual([x.report_index for x in a.adjustments], [1])
        check_conserved(self, a, log.now)

    def test_correction_after_automatic_pick_up(self):
        log = started(n_total=2)
        log.wait(300).add(REPORT_SET_ASIDE)  # report 1 set aside with 5:00
        log.wait(600).add(REPORT_FINISHED)   # report 2 finished; report 1 picked up automatically
        log.wait(60)
        adjust(log, 1, 120)  # below the 5:00 it had when picked up
        log.wait(10).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 2)
        # Report 2 gets back only the 10 s timed after the correction, never a negative amount.
        self.assertAlmostEqual(a.t_cur(log.now), 610.0)
        self.assertEqual([(x.index, x.active_exact) for x in a.aside], [(1, 120.0)])
        check_conserved(self, a, log.now)


class PickUp(unittest.TestCase):
    def test_corrected_new_report_is_not_dropped(self):
        log = started()
        log.wait(300).add(REPORT_SET_ASIDE).wait(60)
        adjust(log, 2, 5)
        log.wait(1).add(REPORT_PICKED_UP, report_index=1)
        a = log.replay()
        self.assertEqual([(x.index, x.active_exact) for x in a.aside], [(2, 6.0)])
        self.assertEqual(a.cur.index, 1)


class Outputs(unittest.TestCase):
    def build(self) -> Log:
        log = started()
        log.wait(1200)
        adjust(log, 1, 300).wait(100).add(REPORT_FINISHED).wait(30)
        adjust(log, 2, 600).wait(100).add(REPORT_FINISHED).add(SESSION_END)
        return log

    def test_snapshot(self):
        log = started()
        log.wait(1200)
        adjust(log, 1, 300).wait(60)
        adjust(log, 1, 400)
        a = log.replay()
        snap = a.snapshot(log.now)
        json.dumps(snap)
        self.assertAlmostEqual(snap["closed"]["break_s"], 900.0)
        self.assertAlmostEqual(snap["stats"]["session_break_s"], 900.0)
        self.assertAlmostEqual(snap["closed"]["added_s"], 40.0)
        self.assertAlmostEqual(snap["current"]["active_s_at_mark"], 400.0)
        self.assertFalse(snap["current"]["untouched_ok"])
        self.assertEqual([(x["old_s"], x["new_s"], x["change_s"]) for x in snap["adjustments"]],
                         [(1200, 300, -900), (360, 400, 40)])

    def test_summary_stats(self):
        log = self.build()
        a = log.replay()
        s = summary_stats(a)
        self.assertEqual([r["active_s"] for r in s["report_rows"]], [400, 700])
        self.assertAlmostEqual(s["removed_s"], 900.0)
        self.assertAlmostEqual(s["added_s"], 570.0)
        self.assertAlmostEqual(s["break_s"], 900.0)
        self.assertAlmostEqual(s["sessions"][0]["break_s"], 900.0)
        self.assertAlmostEqual(s["wall_s"] + s["added_s"], s["active_s"] + s["break_s"] + s["overhead_s"])

    def test_summary_document(self):
        md, doc = summary.generate(self.build().replay(), [])
        self.assertIn("corrected 2 times", md)
        self.assertIn("wall-clock + added = active + overhead + breaks", md)
        self.assertIn("| Corrected at | Session | Report # | From | To | Change |", md)
        self.assertIn("−15:00", md)
        self.assertIn("corrected 2 times", doc)

    def test_no_corrections_no_section(self):
        log = started().wait(600).add(REPORT_FINISHED)
        md, _ = summary.generate(log.replay(), [])
        self.assertNotIn("Corrected at", md)


if __name__ == "__main__":
    unittest.main()
