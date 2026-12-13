"""Checkpoints (parts) within a report (#22)."""
from __future__ import annotations

import json
import unittest

from pacemark.engine import (
    ASSIGNMENT_CREATED, BREAK_END, BREAK_START, CHECKPOINT_REACHED, CHECKPOINT_UNDONE, PARAM_CHANGED,
    REPORT_EXCLUDED, REPORT_FINISHED, REPORT_PICKED_UP, REPORT_SET_ASIDE, REPORT_UNDONE, SESSION_START,
    Assignment, EventError, checkpoint_summary, checkpoint_times, parse_checkpoints, summary_stats,
)
from pacemark.summary import generate
from pacemark.timeutil import ms_to_iso

from tests.helpers import T0, Log

PLAN = [{"name": "Q1", "target_s": 180}, {"name": "Q2", "target_s": 300}, {"name": "Q3"}, {"name": "Rubric"}]


def started(plan=PLAN, n_total: int = 10, target_s: int = 900) -> Log:
    log = Log(n_total=n_total, target_s=target_s)
    log.events[0]["payload"]["checkpoints"] = plan
    log.add(SESSION_START)
    return log


class Plan(unittest.TestCase):
    def test_blank_times_share_what_is_left_of_the_target(self):
        cps = parse_checkpoints(PLAN)
        self.assertEqual(checkpoint_times(cps, 900), [180.0, 300.0, 210.0, 210.0])
        self.assertEqual(checkpoint_times(parse_checkpoints(["A", "B", "C"]), 900), [300.0] * 3)
        # Given times over the target leave nothing for the blank ones.
        self.assertEqual(checkpoint_times(parse_checkpoints([{"name": "A", "target_s": 1000}, "B"]), 900),
                         [1000.0, 0.0])

    def test_validation(self):
        self.assertEqual(parse_checkpoints(None), [])
        self.assertEqual(parse_checkpoints([]), [])
        for bad in (["Only one"], [{"name": ""}, "B"], [{"name": "A", "target_s": -1}, "B"],
                    [{"name": "A", "target_s": "soon"}, "B"], "Q1,Q2", ["x"] * 21):
            with self.assertRaises(EventError):
                parse_checkpoints(bad)

    def test_old_logs_have_no_checkpoints(self):
        log = Log()
        log.add(SESSION_START).wait(600).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.checkpoints, [])
        self.assertEqual(a.reports[0].checkpoint_rows(), [])
        self.assertEqual(summary_stats(a)["checkpoints"], {"reports": 0, "rows": []})
        log.add(CHECKPOINT_REACHED)
        with self.assertRaises(EventError):
            log.replay()


class Reaching(unittest.TestCase):
    def test_checkpoints_record_the_time_in_each_part(self):
        log = started()
        log.wait(150).add(CHECKPOINT_REACHED, report_index=1, checkpoint=1)
        log.wait(350).add(CHECKPOINT_REACHED, report_index=1, checkpoint=2)
        log.wait(1).add(CHECKPOINT_REACHED, report_index=1, checkpoint=3)  # skipped: about 0 s
        log.wait(200).add(REPORT_FINISHED)                                   # Finish ends the last part
        a = log.replay()
        rows = a.reports[0].checkpoint_rows()
        self.assertEqual([r["active_s"] for r in rows], [150, 350, 1, 200])
        self.assertEqual([r["expected_s"] for r in rows], [180, 300, 210, 210])
        self.assertEqual([r["reached_at_s"] for r in rows], [150, 500, 501, 701])
        self.assertEqual([r["expected_at_s"] for r in rows], [180, 480, 690, 900])
        self.assertEqual([r["ended_by"] for r in rows], ["next part"] * 3 + ["finish"])
        self.assertEqual(sum(r["active_s"] for r in rows), a.reports[0].active_s)
        # The next report starts again at the first part.
        self.assertEqual(a.cur.splits, [])
        self.assertEqual(a.cur.plan, parse_checkpoints(PLAN))

    def test_finishing_early_leaves_later_parts_not_reached(self):
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED).wait(200).add(REPORT_FINISHED)
        rows = log.replay().reports[0].checkpoint_rows()
        self.assertEqual([r["active_s"] for r in rows], [100, 200, 0, 0])
        self.assertEqual([r["ended_by"] for r in rows], ["next part", "finish", "not reached", "not reached"])

    def test_the_last_part_is_ended_by_finish_only(self):
        log = started(plan=["A", "B"])
        log.wait(100).add(CHECKPOINT_REACHED)
        log.replay()
        log.wait(100).add(CHECKPOINT_REACHED)
        with self.assertRaises(EventError):
            log.replay()

    def test_rejected_out_of_turn(self):
        cases = [
            lambda l: l.add(CHECKPOINT_REACHED, checkpoint=2),        # the current part is 1
            lambda l: l.add(CHECKPOINT_REACHED, report_index=2),      # not the current report
            lambda l: l.add(BREAK_START).wait(5).add(CHECKPOINT_REACHED),  # only while timing
        ]
        for case in cases:
            log = started()
            log.wait(100)
            case(log)
            with self.assertRaises(EventError):
                log.replay()

    def test_breaks_do_not_count_toward_a_part(self):
        log = started()
        log.wait(100).add(BREAK_START).wait(600).add(BREAK_END).wait(50).add(CHECKPOINT_REACHED)
        self.assertEqual(log.replay().cur.splits, [150.0])


class Undo(unittest.TestCase):
    def test_undo_checkpoint_gives_its_time_back_to_the_part_before(self):
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED).wait(40).add(CHECKPOINT_UNDONE).wait(60).add(CHECKPOINT_REACHED)
        a = log.replay()
        self.assertEqual(a.cur.splits, [200.0])
        self.assertAlmostEqual(a.t_cur(log.now), 200.0)

    def test_undo_finish_reopens_the_report_at_its_last_part(self):
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED).wait(200).add(CHECKPOINT_REACHED)
        log.wait(300).add(REPORT_FINISHED).wait(30).add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertEqual(a.cur.splits, [100.0, 300.0])
        self.assertAlmostEqual(a.t_cur(log.now), 630.0)
        log.wait(10).add(REPORT_FINISHED)
        rows = log.replay().reports[0].checkpoint_rows()
        self.assertEqual([r["active_s"] for r in rows], [100, 200, 340, 0])

    def test_a_checkpoint_after_the_finish_is_undone_first(self):
        log = started()
        log.wait(600).add(REPORT_FINISHED).wait(100).add(CHECKPOINT_REACHED)
        log.add(REPORT_UNDONE)
        with self.assertRaises(EventError):
            log.replay()
        log.events[-1]["event_type"] = CHECKPOINT_UNDONE
        log.add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertAlmostEqual(a.t_cur(log.now), 700.0)

    def test_nothing_to_undo(self):
        log = started()
        log.wait(100).add(CHECKPOINT_UNDONE)
        with self.assertRaises(EventError):
            log.replay()


class SetAside(unittest.TestCase):
    def test_a_set_aside_report_resumes_at_the_same_part(self):
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED).wait(50).add(REPORT_SET_ASIDE)
        log.wait(5).add(REPORT_PICKED_UP, report_index=1)  # #2 untouched: dropped
        a = log.replay()
        self.assertEqual(a.cur.index, 1)
        self.assertEqual(a.cur.splits, [100.0])
        log.wait(45).add(CHECKPOINT_REACHED)
        self.assertEqual(log.replay().cur.splits, [100.0, 200.0])

    def test_a_new_report_with_a_checkpoint_is_set_aside_not_dropped(self):
        log = started()
        log.wait(100).add(REPORT_SET_ASIDE)
        log.wait(3).add(CHECKPOINT_REACHED)
        log.wait(1).add(REPORT_PICKED_UP, report_index=1)
        a = log.replay()
        self.assertEqual([(x.index, x.splits) for x in a.aside], [(2, [3.0])])


class Editing(unittest.TestCase):
    def test_new_checkpoints_apply_to_reports_started_afterwards(self):
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED)
        log.add(PARAM_CHANGED, checkpoints=["A", "B"])
        a = log.replay()
        self.assertEqual(len(a.cur.plan), 4)  # it has reached a checkpoint: it keeps its own
        log.wait(100).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(len(a.reports[0].plan), 4)
        self.assertEqual([cp["name"] for cp in a.cur.plan], ["A", "B"])
        self.assertEqual(a.param_changes[-1].field, "checkpoints")

    def test_a_report_with_no_checkpoint_reached_takes_the_new_ones(self):
        log = Log()
        log.add(SESSION_START).wait(100).add(PARAM_CHANGED, checkpoints=["A", "B"])
        a = log.replay()
        self.assertEqual([cp["name"] for cp in a.cur.plan], ["A", "B"])
        log.wait(50).add(CHECKPOINT_REACHED)
        self.assertEqual(log.replay().cur.splits, [150.0])
        log.add(PARAM_CHANGED, checkpoints=[])
        a = log.replay()
        self.assertEqual(a.checkpoints, [])
        self.assertEqual(len(a.cur.plan), 2)

    def test_same_checkpoints_change_nothing(self):
        log = started()
        log.add(PARAM_CHANGED, checkpoints=PLAN)
        with self.assertRaises(EventError):
            log.replay()


class Data(unittest.TestCase):
    def test_summary_means_per_checkpoint(self):
        log = started(plan=["A", "B"], target_s=600)  # 300 s each
        log.wait(200).add(CHECKPOINT_REACHED).wait(300).add(REPORT_FINISHED)
        log.wait(400).add(CHECKPOINT_REACHED).wait(300).add(REPORT_FINISHED)
        log.wait(100).add(CHECKPOINT_REACHED).wait(100).add(REPORT_FINISHED)
        log.add(REPORT_EXCLUDED, report_index=3, excluded=True)
        s = checkpoint_summary(log.replay().reports)
        self.assertEqual(s["reports"], 2)
        a, b = s["rows"]
        self.assertEqual((a["name"], a["count"], a["mean_s"], a["expected_s"], a["diff_s"]), ("A", 2, 300, 300, 0))
        self.assertEqual((b["name"], b["mean_s"]), ("B", 300))
        self.assertAlmostEqual(a["share_of_time"], 0.5)
        self.assertAlmostEqual(a["share_of_target"], 0.5)
        self.assertAlmostEqual(a["on_time_rate"], 0.5)  # 200 ≤ 300, 400 > 300

    def test_summary_section_only_with_checkpoints(self):
        log = Log()
        log.add(SESSION_START).wait(600).add(REPORT_FINISHED)
        md, html = generate(log.replay(), [])
        self.assertNotIn("Checkpoints", md + html)
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED).wait(600).add(REPORT_FINISHED)
        md, html = generate(log.replay(), [])
        self.assertIn("## Checkpoints", md)
        self.assertIn("<h2>Checkpoints</h2>", html)

    def test_snapshot_carries_the_checkpoints(self):
        log = started()
        log.wait(100).add(CHECKPOINT_REACHED).wait(50).add(REPORT_SET_ASIDE).wait(30).add(REPORT_FINISHED)
        snap = log.replay().snapshot(log.now)
        json.dumps(snap)
        self.assertEqual(len(snap["checkpoints"]), 4)
        self.assertEqual(snap["current"]["splits"], [])
        self.assertEqual(snap["aside"][0]["splits"], [100.0])
        self.assertEqual(snap["aside"][0]["split_ts_ms"], [(T0 + 100) * 1000])
        self.assertEqual(len(snap["reports"][0]["plan"]), 4)

    def test_created_event_with_checkpoints(self):
        ev = {"event_id": 1, "assignment_id": "x", "session_id": 0, "timestamp": ms_to_iso(T0 * 1000),
              "event_type": ASSIGNMENT_CREATED,
              "payload": {"name": "Lab", "n_total": 3, "target_s": 600, "checkpoints": ["A", {"name": "B"}]}}
        a = Assignment.replay([ev])
        self.assertEqual(a.checkpoints, [{"name": "A", "target_s": None}, {"name": "B", "target_s": None}])


if __name__ == "__main__":
    unittest.main()
