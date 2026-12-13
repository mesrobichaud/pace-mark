"""Engine tests, including the design doc's acceptance criteria (§10)."""
from __future__ import annotations

import unittest

from pacemark.engine import (
    ASSIGNMENT_COMPLETED, BREAK_END, BREAK_START, GAP_CLASSIFIED, PARAM_CHANGED, REPORT_EXCLUDED,
    REPORT_FINISHED, REPORT_LABELED, REPORT_UNDONE, SESSION_END, SESSION_START, EventError,
    deviation_stats, duration_stats, summary_stats,
)

from tests.helpers import T0, Log


def three_reports() -> Log:
    """AC-1 setup: N=10, T=15:00, reports at 14:00, 16:00, 15:30."""
    log = Log(n_total=10, target_s=900)
    log.add(SESSION_START)
    for d in (840, 960, 930):
        log.wait(d).add(REPORT_FINISHED)
    return log


def check_invariant(tc: unittest.TestCase, a, now: float) -> None:
    """Every moment of a session is either active or break: wall = active + break."""
    tc.assertAlmostEqual(a.wall_total(now), a.active_total(now) + a.break_total(now), places=2)


class AcceptanceCriteria(unittest.TestCase):
    def test_ac1_basic_counts_balance_deviation(self):
        a = three_reports().replay()
        self.assertEqual(a.graded, 3)
        self.assertEqual(a.remaining, 7)
        self.assertEqual(a.balance_completed(), -30)
        self.assertAlmostEqual(deviation_stats(a.reports)["mean_dev_s"], 10.0)

    def test_ac2_break_excluded_from_report_and_logged(self):
        log = three_reports()
        log.wait(120).add(BREAK_START).wait(300).add(BREAK_END, reason="meal").wait(480).add(REPORT_FINISHED)
        a = log.replay()
        r4 = a.reports[3]
        self.assertEqual(r4.active_s, 600)
        self.assertEqual(r4.break_s_within, 300)
        b = a.breaks[0].to_dict()
        self.assertEqual(b["during_report_index"], 4)
        self.assertEqual(b["duration_s"], 300)
        self.assertEqual(b["reason"], "meal")
        check_invariant(self, a, log.now)

    def test_ac3_undo_merges_time_back(self):
        log = three_reports()
        log.wait(120).add(BREAK_START).wait(300).add(BREAK_END).wait(480).add(REPORT_FINISHED)
        log.add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.graded, 3)
        self.assertEqual(a.cur.index, 4)
        self.assertAlmostEqual(a.t_cur(log.now), 600.0)
        # and keeps running from 10:00
        self.assertAlmostEqual(a.t_cur(log.now + 5), 605.0)
        self.assertEqual(a.breaks[0].during_report_index, 4)

    def test_undo_unlimited_depth_and_label_restored(self):
        log = three_reports()
        log.wait(100).add(REPORT_FINISHED, label="S1234")
        for _ in range(4):
            log.add(REPORT_UNDONE)
        a = log.replay()
        self.assertEqual(a.graded, 0)
        self.assertAlmostEqual(a.t_cur(log.now), 840 + 960 + 930 + 100)
        with self.assertRaises(EventError):
            a.apply(_ev(log, REPORT_UNDONE))

    def test_ac4_gap_classified_active(self):
        log = three_reports()
        last = log.t
        log.wait(1200).add(GAP_CLASSIFIED, classification="active", gap_start=log.iso(last))
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 1200.0)
        self.assertEqual(len(a.breaks), 0)

    def test_ac4_gap_classified_break(self):
        log = three_reports()
        last = log.t
        log.wait(1200).add(GAP_CLASSIFIED, classification="break", gap_start=log.iso(last))
        a = log.replay()
        self.assertAlmostEqual(a.t_cur(log.now), 0.0)
        self.assertEqual(len(a.breaks), 1)
        self.assertAlmostEqual(a.breaks[0].duration(), 1200.0)
        self.assertEqual(a.breaks[0].during_report_index, 4)
        self.assertEqual(a.status, "running")
        log.wait(60).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.reports[-1].active_s, 60)
        check_invariant(self, a, log.now)

    def test_ac4_gap_classified_session_end(self):
        log = three_reports()
        last = log.t
        log.wait(1200).add(GAP_CLASSIFIED, classification="session_end", gap_start=log.iso(last))
        a = log.replay()
        self.assertEqual(a.status, "idle")
        self.assertAlmostEqual(a.wall_total(), 840 + 960 + 930)
        self.assertAlmostEqual(a.sessions[0].end_ts, T0 + last, places=2)

    def test_gap_while_on_break(self):
        log = three_reports()
        log.wait(10).add(BREAK_START)
        last = log.t
        log.wait(600).add(GAP_CLASSIFIED, classification="active", gap_start=log.iso(last))
        a = log.replay()
        self.assertEqual(a.status, "running")
        self.assertAlmostEqual(a.breaks[0].duration(), 0.0)
        self.assertAlmostEqual(a.t_cur(log.now), 610.0)
        check_invariant(self, a, log.now)

    def test_ac5_inter_session_gap_excluded(self):
        log = three_reports()
        log.wait(300).add(SESSION_END)            # report 4 has 300 s active
        log.wait(16 * 3600).add(SESSION_START)    # next day
        log.wait(200).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(len(a.sessions), 2)
        self.assertEqual(a.reports[3].active_s, 500)  # FR-5: carried over
        self.assertEqual(a.reports[3].session_id, 2)
        total = 840 + 960 + 930 + 300 + 200
        self.assertAlmostEqual(a.wall_total(log.now), total)
        self.assertAlmostEqual(a.active_total(log.now), total)
        self.assertAlmostEqual(a.break_total(log.now), 0.0)
        # session stats only cover reports finished in the current session
        self.assertEqual(deviation_stats(a.session_reports())["count"], 1)

    def test_old_excluded_event_is_ignored(self):
        # The exclude feature was removed. Old events logs still load, and the report counts in the statistics.
        log = three_reports()
        log.add(REPORT_EXCLUDED, report_index=2, excluded=True)
        a = log.replay()
        self.assertEqual(a.graded, 3)
        self.assertEqual(a.remaining, 7)
        st = deviation_stats(a.reports)
        self.assertEqual(st["count"], 3)
        self.assertAlmostEqual(st["mean_dev_s"], 10.0)
        self.assertEqual(a.pace()["basis"], "assignment")
        self.assertAlmostEqual(a.pace()["pace_s"], (840 + 960 + 930) / 3)
        self.assertNotIn("excluded", a.reports[1].to_dict())
        log.wait(100).add(REPORT_FINISHED)  # later events still apply
        self.assertEqual(log.replay().graded, 4)

    def test_ac7_target_change_keeps_earlier_targets(self):
        log = three_reports()
        log.add(PARAM_CHANGED, target_s=600)
        log.wait(700).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual([r.target_s for r in a.reports], [900, 900, 900, 600])
        self.assertEqual([r.deviation_s for r in a.reports], [-60, 60, 30, 100])
        self.assertEqual(a.balance_completed(), -130)
        self.assertEqual(a.budget_total(), 3 * 900 + 600 + 6 * 600)
        self.assertEqual(len(a.param_changes), 1)

    def test_ac10_elapsed_from_timestamps_not_ticks(self):
        log = three_reports()
        a = log.replay()
        # 30 minutes later with no events, as in a background tab. Values come from timestamps alone.
        later = log.now + 1800
        self.assertAlmostEqual(a.t_cur(later), 1800.0)
        self.assertAlmostEqual(a.wall_total(later), 840 + 960 + 930 + 1800)


class Rules(unittest.TestCase):
    def test_finish_disabled_on_break(self):  # FR-10
        log = three_reports().add(BREAK_START)
        a = log.replay()
        with self.assertRaises(EventError):
            a.apply(_ev(log, REPORT_FINISHED))

    def test_finish_requires_session(self):
        log = Log()
        with self.assertRaises(EventError):
            log.add(REPORT_FINISHED).replay()

    def test_cannot_finish_beyond_n(self):
        log = Log(n_total=1).add(SESSION_START).wait(10).add(REPORT_FINISHED)
        a = log.replay()
        self.assertEqual(a.remaining, 0)
        self.assertFalse(a.in_progress)
        with self.assertRaises(EventError):
            a.apply(_ev(log, REPORT_FINISHED))

    def test_n_cannot_drop_below_graded(self):
        log = three_reports()
        with self.assertRaises(EventError):
            log.add(PARAM_CHANGED, n_total=2).replay()

    def test_completed_is_read_only(self):  # FR-16
        log = three_reports().add(ASSIGNMENT_COMPLETED, set_n_to_graded=True)
        a = log.replay()
        self.assertEqual(a.status, "completed")
        self.assertEqual(a.n_total, 3)
        self.assertEqual(a.remaining, 0)
        self.assertIsNone(a.open_session)
        with self.assertRaises(EventError):
            a.apply(_ev(log, SESSION_START))

    def test_non_monotonic_timestamp_rejected(self):
        log = three_reports()
        a = log.replay()
        log.t -= 100
        with self.assertRaises(EventError):
            a.apply(_ev(log, BREAK_START))

    def test_labels(self):  # FR-7
        log = three_reports()
        log.add(REPORT_LABELED, report_index="current", label="S9")
        log.wait(5).add(REPORT_FINISHED)
        log.add(REPORT_LABELED, report_index=1, label="S1")
        a = log.replay()
        self.assertEqual(a.reports[0].display_label, "S1")
        self.assertEqual(a.reports[1].display_label, "2")
        self.assertEqual(a.reports[3].display_label, "S9")

    def test_balance_live_penalizes_only_overrun(self):
        a = three_reports().replay()
        start = a.cur.mark
        self.assertAlmostEqual(a.balance_live(start + 600), -30)
        self.assertAlmostEqual(a.balance_live(start + 1000), -130)

    def test_projection_fallbacks(self):
        log = Log(n_total=10, target_s=900).add(SESSION_START)
        a = log.replay()
        self.assertEqual(a.pace()["basis"], "target")
        hist = three_reports().replay().reports  # mean ratio (840+960+930)/3/900
        p = a.pace(hist)
        self.assertEqual(p["basis"], "historical")
        self.assertAlmostEqual(p["pace_s"], 910.0)
        a3 = three_reports().replay()
        self.assertEqual(a3.pace()["basis"], "assignment")
        self.assertAlmostEqual(a3.projected_remaining(a3.cur.mark + 100), 7 * 910 - 100)

    def test_snapshot_is_json_serialisable(self):
        import json
        log = three_reports().wait(10).add(BREAK_START, reason="personal")
        a = log.replay()
        snap = a.snapshot(log.now + 5, a.reports)
        json.dumps(snap)
        self.assertEqual(snap["status"], "break")
        self.assertIsNone(snap["current"]["mark_ms"])
        self.assertEqual(snap["open_break"]["during_report_index"], 4)


class Statistics(unittest.TestCase):
    def test_duration_stats(self):
        s = duration_stats([1.0, 2.0, 3.0, 4.0])
        self.assertEqual(s["median"], 2.5)
        self.assertAlmostEqual(s["iqr"], 1.5)
        self.assertEqual(duration_stats([])["count"], 0)
        self.assertEqual(duration_stats([5.0])["std"], 0.0)

    def test_summary_stats_two_sessions(self):
        log = three_reports()
        log.wait(60).add(BREAK_START).wait(120).add(BREAK_END, reason="interruption")
        log.wait(840).add(REPORT_FINISHED).add(SESSION_END)
        log.wait(50000).add(SESSION_START).wait(1000).add(REPORT_FINISHED)
        log.add(ASSIGNMENT_COMPLETED, set_n_to_graded=True)
        a = log.replay()
        s = summary_stats(a, [])
        self.assertEqual(s["sessions_count"], 2)
        self.assertEqual(s["breaks"]["count"], 1)
        self.assertAlmostEqual(s["breaks"]["total_s"], 120)
        self.assertEqual([x["reports"] for x in s["sessions"]], [4, 1])
        self.assertEqual(s["first_half_mean_s"], (840 + 960) / 2)
        self.assertEqual(s["second_half_mean_s"], (900 + 1000) / 2)
        self.assertEqual(s["cumulative_balance"][-1], a.balance_completed())
        self.assertAlmostEqual(s["wall_s"], s["active_s"] + s["break_s"])

    def test_ac9_historical_pools_reports(self):
        a1 = three_reports()
        a1.aid = "a1"
        for e in a1.events:
            e["assignment_id"] = "a1"
        a1 = a1.add(ASSIGNMENT_COMPLETED).replay()
        log2 = Log(aid="a2", target_s=600).add(SESSION_START).wait(660).add(REPORT_FINISHED)
        a2 = log2.add(ASSIGNMENT_COMPLETED).replay()
        pooled = a1.reports + a2.reports
        h = deviation_stats(pooled)
        self.assertEqual(h["count"], 4)
        expected_pct = ((-60 / 900) + (60 / 900) + (30 / 900) + (60 / 600)) / 4 * 100
        self.assertAlmostEqual(h["mean_dev_pct"], expected_pct)
        s = summary_stats(a2, pooled)  # own reports are filtered out of history
        self.assertEqual(s["historical_deviation"]["count"], 3)
        self.assertEqual(s["historical_assignments"], 1)


def _ev(log: Log, event_type: str, **payload):
    return {"event_id": len(log.events) + 1, "assignment_id": log.aid, "session_id": 0,
            "timestamp": log.iso(log.t), "event_type": event_type, "payload": payload}


if __name__ == "__main__":
    unittest.main()
