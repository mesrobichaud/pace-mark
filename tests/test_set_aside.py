"""Setting a report aside and picking it up later (#20)."""
from __future__ import annotations

import json
import unittest

from pacemark.engine import (
    ASSIGNMENT_COMPLETED, BREAK_END, BREAK_START, OVERHEAD_END, OVERHEAD_START, PARAM_CHANGED,
    REPORT_FINISHED, REPORT_LABELED, REPORT_PICKED_UP, REPORT_SET_ASIDE, REPORT_UNDONE, SESSION_END,
    SESSION_START, EventError, summary_stats,
)

from tests.helpers import Log


def started(n_total: int = 10) -> Log:
    log = Log(n_total=n_total, target_s=900)
    log.add(SESSION_START)
    return log


def by_index(a):
    return {r.index: r for r in a.reports}


class SetAside(unittest.TestCase):
    def test_set_aside_keeps_time_and_label_and_starts_next(self):
        log = started()
        log.wait(300).add(REPORT_LABELED, report_index="current", label="Essay B")
        log.wait(100).add(REPORT_SET_ASIDE)
        a = log.replay()
        self.assertEqual(a.cur.index, 2)
        self.assertAlmostEqual(a.t_cur(log.now), 0.0)
        self.assertEqual([(x.index, x.label, x.active_exact) for x in a.aside], [(1, "Essay B", 400.0)])
        self.assertEqual(a.graded, 0)
        self.assertEqual(a.remaining, 10)

    def test_pick_up_continues_the_timer_and_swaps(self):
        log = started()
        log.wait(400).add(REPORT_SET_ASIDE)          # #1 aside at 400 s
        log.wait(200).add(REPORT_PICKED_UP, report_index=1)  # #2 has 200 s, so it is set aside in its place
        log.wait(100)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertAlmostEqual(a.t_cur(log.now), 500.0)
        self.assertEqual([(x.index, x.active_exact) for x in a.aside], [(2, 200.0)])

    def test_reports_finish_out_of_order_with_their_own_times(self):
        log = started()
        log.wait(400).add(REPORT_SET_ASIDE)                      # #1: 400 so far
        log.wait(600).add(REPORT_FINISHED)                       # #2: 600
        log.wait(5).add(REPORT_PICKED_UP, report_index=1)        # #3 untouched: dropped, 5 s go to #1
        log.wait(300).add(REPORT_FINISHED)                       # #1: 400 + 5 + 300
        a = log.replay()
        r = by_index(a)
        self.assertEqual([x.index for x in a.reports], [2, 1])
        self.assertEqual(r[2].active_s, 600)
        self.assertEqual(r[1].active_s, 705)
        self.assertEqual(a.cur.index, 3)  # the dropped number is used again
        self.assertEqual(a.aside, [])

    def test_untouched_report_with_a_label_is_set_aside_not_dropped(self):
        log = started()
        log.wait(400).add(REPORT_SET_ASIDE)
        log.wait(2).add(REPORT_LABELED, report_index="current", label="Late")
        log.add(REPORT_PICKED_UP, report_index=1)
        a = log.replay()
        self.assertEqual([(x.index, x.label) for x in a.aside], [(2, "Late")])

    def test_numbering_skips_every_used_number(self):
        log = started()
        log.wait(100).add(REPORT_SET_ASIDE)  # #1 aside, #2 current
        log.wait(100).add(REPORT_SET_ASIDE)  # #2 aside, #3 current
        log.wait(100).add(REPORT_FINISHED)   # #3 done, #4 current
        a = log.replay()
        self.assertEqual(a.cur.index, 4)
        self.assertEqual([x.index for x in a.aside], [1, 2])

    def test_set_aside_needs_another_report_to_start(self):
        log = started(n_total=2)
        log.wait(100).add(REPORT_SET_ASIDE)  # #1 aside, #2 current: the last new one
        log.replay()
        log.wait(100).add(REPORT_SET_ASIDE)
        with self.assertRaises(EventError):
            log.replay()

    def test_finishing_the_last_new_report_picks_up_a_set_aside_one(self):
        log = started(n_total=2)
        log.wait(100).add(REPORT_SET_ASIDE)
        log.wait(500).add(REPORT_FINISHED)   # #2 done; nothing new left, so #1 continues
        log.wait(50)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertEqual(a.cur.origin, "auto")
        self.assertAlmostEqual(a.t_cur(log.now), 150.0)
        self.assertTrue(a.in_progress)
        log.add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.remaining, 0)
        self.assertFalse(a.in_progress)

    def test_only_while_timing(self):
        for setup in (lambda l: l.add(BREAK_START), lambda l: l.add(OVERHEAD_START), lambda l: l.add(SESSION_END)):
            log = started()
            log.wait(100)
            setup(log)
            log.wait(10).add(REPORT_SET_ASIDE)
            with self.assertRaises(EventError):
                log.replay()

    def test_pick_up_unknown_report_rejected(self):
        log = started()
        log.wait(100).add(REPORT_PICKED_UP, report_index=1)
        with self.assertRaises(EventError):
            log.replay()

    def test_breaks_and_overhead_stay_with_their_report(self):
        log = started()
        log.wait(100).add(BREAK_START).wait(60).add(BREAK_END)
        log.wait(100).add(REPORT_SET_ASIDE)
        log.wait(100).add(OVERHEAD_START).wait(30).add(OVERHEAD_END)
        log.wait(100).add(REPORT_PICKED_UP, report_index=1)
        a = log.replay()
        self.assertEqual(a.breaks[0].during_report_index, 1)
        self.assertEqual(a.overhead[0].during_report_index, 2)
        self.assertAlmostEqual(a.cur.break_s_within, 60.0)


class Undo(unittest.TestCase):
    def test_plain_undo_still_merges(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED).wait(60).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertAlmostEqual(a.t_cur(log.now), 660.0)
        self.assertEqual(a.aside, [])

    def test_undo_after_manual_pick_up_sets_the_picked_report_aside_again(self):
        log = started()
        log.wait(400).add(REPORT_SET_ASIDE)                # #1: 400
        log.wait(600).add(REPORT_FINISHED)                 # #2: 600
        log.wait(5).add(REPORT_PICKED_UP, report_index=1)  # #1: 405
        log.wait(120).add(REPORT_UNDONE)                   # reopen #2; #1 keeps its 525
        a = log.replay()
        self.assertEqual(a.cur.index, 2)
        self.assertAlmostEqual(a.t_cur(log.now), 600.0)
        self.assertEqual([(x.index, x.active_exact) for x in a.aside], [(1, 525.0)])

    def test_undo_after_auto_pick_up_gives_the_time_since_back(self):
        log = started(n_total=2)
        log.wait(100).add(REPORT_SET_ASIDE)               # #1: 100
        log.wait(500).add(REPORT_FINISHED)                # #2 done at 500; #1 picked up automatically
        log.wait(30).add(REPORT_UNDONE)                   # that finish was premature
        a = log.replay()
        self.assertEqual(a.cur.index, 2)
        self.assertAlmostEqual(a.t_cur(log.now), 530.0)
        self.assertEqual([(x.index, x.active_exact) for x in a.aside], [(1, 100.0)])
        check_conserved(self, a, log.now)


def check_conserved(tc, a, now):
    """No time is lost or double-counted: wall = active + break + overhead."""
    tc.assertAlmostEqual(a.wall_total(now), a.active_total(now) + a.break_total(now) + a.overhead_total(now),
                         places=2)


class Totals(unittest.TestCase):
    def test_time_is_conserved_through_swaps(self):
        log = started()
        log.wait(400).add(REPORT_SET_ASIDE)
        log.wait(100).add(BREAK_START).wait(60).add(BREAK_END)
        log.wait(200).add(REPORT_PICKED_UP, report_index=1)
        log.wait(50).add(REPORT_FINISHED)
        log.wait(3).add(REPORT_PICKED_UP, report_index=2)
        log.wait(70)
        check_conserved(self, log.replay(), log.now)

    def test_balance_and_projection_count_set_aside_time(self):
        log = started()
        log.wait(1000).add(REPORT_SET_ASIDE)  # #1 already 100 s over
        a = log.replay()
        self.assertAlmostEqual(a.balance_live(log.now), -100.0)
        self.assertAlmostEqual(a.projected_remaining(log.now), 10 * 900 - 1000)

    def test_n_must_leave_room_for_set_aside_and_current(self):
        log = started()
        log.wait(100).add(REPORT_SET_ASIDE).wait(100).add(REPORT_FINISHED)
        log.add(PARAM_CHANGED, n_total=2)  # graded 1 + aside 1 + current 1 = 3
        with self.assertRaises(EventError):
            log.replay()
        log.events.pop()
        log.add(PARAM_CHANGED, n_total=3)
        self.assertEqual(log.replay().n_total, 3)

    def test_completing_with_reports_set_aside(self):
        log = started()
        log.wait(300).add(REPORT_SET_ASIDE).wait(600).add(REPORT_FINISHED)
        log.add(ASSIGNMENT_COMPLETED)
        a = log.replay()
        self.assertEqual(a.graded, 1)
        s = summary_stats(a)
        self.assertEqual(s["set_aside"], [{"report_index": 1, "label": "", "active_s": 300}])
        self.assertAlmostEqual(s["active_s"], 900.0)

    def test_snapshot_lists_set_aside_reports(self):
        log = started()
        log.wait(300).add(REPORT_LABELED, report_index="current", label="Essay B").add(REPORT_SET_ASIDE)
        snap = log.replay().snapshot(log.now)
        json.dumps(snap)
        self.assertEqual(snap["aside"][0]["index"], 1)
        self.assertEqual(snap["aside"][0]["label"], "Essay B")
        self.assertAlmostEqual(snap["closed"]["aside_active_s"], 300.0)
        self.assertEqual(snap["open_count"], 9)


if __name__ == "__main__":
    unittest.main()
