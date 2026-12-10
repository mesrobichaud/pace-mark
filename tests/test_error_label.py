"""A report labelled "error" is removed: not graded, and its time counts as a break."""
from __future__ import annotations

import json
import unittest

from pacemark.engine import (REPORT_FINISHED, REPORT_LABELED, REPORT_SET_ASIDE, REPORT_UNDONE, SESSION_START,
                             summary_stats)

from tests.helpers import Log
from tests.test_set_aside import check_conserved


def started(n_total: int = 10) -> Log:
    log = Log(n_total=n_total, target_s=900)
    log.add(SESSION_START)
    return log


class ErrorLabel(unittest.TestCase):
    def test_finishing_with_the_label_removes_the_report(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED)
        log.wait(7200).add(REPORT_FINISHED, label="Error")  # timer ran while away
        log.wait(60)
        a = log.replay()
        self.assertEqual([r.index for r in a.reports], [1])
        self.assertEqual(a.graded, 1)
        self.assertEqual(a.remaining, 9)
        self.assertEqual(a.cur.index, 2)  # the removed report's number is used again
        self.assertAlmostEqual(a.active_total(log.now), 660.0)
        self.assertAlmostEqual(a.break_total(log.now), 7200.0)
        self.assertEqual(a.balance_completed(), 300)
        check_conserved(self, a, log.now)

    def test_current_label_is_used_at_finish(self):
        log = started()
        log.wait(5000).add(REPORT_LABELED, report_index="current", label=" error ").add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports, [])
        self.assertEqual([r.index for r in a.discarded], [1])

    def test_relabelling_a_finished_report_removes_it(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED).wait(3000).add(REPORT_FINISHED).wait(500).add(REPORT_FINISHED)
        log.wait(100).add(REPORT_LABELED, report_index=2, label="ERROR")
        a = log.replay()
        self.assertEqual([r.index for r in a.reports], [1, 3])
        self.assertEqual(a.remaining, 8)
        self.assertEqual(a.cur.index, 4)
        check_conserved(self, a, log.now)
        log.wait(100).add(REPORT_FINISHED)
        self.assertEqual(log.replay().cur.index, 5)  # an older report's number is not taken back

    def test_number_counts_graded_and_set_aside_reports(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED)
        log.wait(300).add(REPORT_SET_ASIDE)
        log.wait(5000).add(REPORT_FINISHED, label="error")
        a = log.replay()
        self.assertEqual(a.cur.index, 3)
        log.wait(600).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual([r.index for r in a.reports], [1, 3])
        self.assertEqual([x.index for x in a.aside], [2])
        self.assertEqual(a.cur.index, a.graded + len(a.aside) + 1)
        check_conserved(self, a, log.now)

    def test_label_containing_error_is_kept(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED, label="error in rubric")
        self.assertEqual(log.replay().graded, 1)

    def test_undo_brings_back_the_removed_report_without_the_label(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED)
        log.wait(7200).add(REPORT_FINISHED, label="error")
        log.wait(30).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 2)
        self.assertEqual(a.cur.label, "")
        self.assertAlmostEqual(a.t_cur(log.now), 7230.0)
        self.assertEqual(a.discarded, [])
        self.assertEqual(a.graded, 1)
        check_conserved(self, a, log.now)

    def test_undo_skips_an_older_removed_report(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED).wait(700).add(REPORT_FINISHED)
        log.add(REPORT_LABELED, report_index=1, label="error")
        log.wait(30).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 2)
        self.assertAlmostEqual(a.t_cur(log.now), 730.0)
        self.assertEqual([r.index for r in a.discarded], [1])

    def test_snapshot_and_summary(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED).wait(4000).add(REPORT_FINISHED, label="error")
        a = log.replay()
        snap = a.snapshot(log.now)
        json.dumps(snap)
        self.assertEqual([r["report_index"] for r in snap["reports"]], [1])
        self.assertEqual([r["report_index"] for r in snap["discarded"]], [2])
        self.assertAlmostEqual(snap["closed"]["break_s"], 4000.0)
        self.assertAlmostEqual(snap["stats"]["session_break_s"], 4000.0)
        self.assertTrue(snap["current"]["merge_on_undo"])
        s = summary_stats(a)
        self.assertEqual(s["graded"], 1)
        self.assertEqual(s["discarded"], [{"report_index": 2, "active_s": 4000}])
        self.assertAlmostEqual(s["break_s"], 4000.0)


if __name__ == "__main__":
    unittest.main()
