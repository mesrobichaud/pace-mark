"""Tests for pacetracker.summary (design doc §8, AC-8)."""
from __future__ import annotations

import unittest
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional

from pacetracker import engine, summary
from pacetracker.engine import Assignment
from pacetracker.timeutil import fmt_hms, ms_to_iso

T0 = 1_795_000_000  # fixed epoch seconds (whole seconds keep ISO round-trips exact)


class Events:
    """Builds an event log with a moving clock (seconds)."""

    def __init__(self, aid: str = "a1", t0: float = T0) -> None:
        self.aid, self.t, self.sid = aid, t0, 0
        self.events: List[Dict[str, Any]] = []

    def add(self, etype: str, after: float = 0, **payload: Any) -> "Events":
        self.t += after
        if etype == engine.SESSION_START:
            self.sid += 1
        self.events.append({
            "event_id": len(self.events) + 1, "assignment_id": self.aid, "session_id": self.sid,
            "timestamp": ms_to_iso(self.t * 1000), "event_type": etype, "payload": payload,
        })
        return self

    def assignment(self) -> Assignment:
        return Assignment.replay(self.events)


def created(aid: str = "a1", n: int = 6, target: int = 900, name: str = "BME 550 Lab 3",
            course: str = "BME 550") -> Events:
    return Events(aid).add(engine.ASSIGNMENT_CREATED, name=name, course=course, n_total=n, target_s=target)


def normal_assignment() -> Assignment:
    """Two sessions, two breaks, a target change and an N change, one excluded report."""
    e = created(n=6, target=900)
    e.add(engine.SESSION_START, 60)
    e.add(engine.REPORT_FINISHED, 840, label="S1001")                      # 14:00
    e.add(engine.BREAK_START, 300)
    e.add(engine.BREAK_END, 300, reason="meal", note="lunch")
    e.add(engine.REPORT_FINISHED, 660, label="S1002")                      # 16:00
    e.add(engine.PARAM_CHANGED, 10, target_s=1200)
    e.add(engine.REPORT_FINISHED, 1090, label="S1003")                     # 18:20 vs 20:00
    e.add(engine.SESSION_END, 120)
    e.add(engine.SESSION_START, 86400)
    e.add(engine.REPORT_FINISHED, 1300, label="S1004")                     # 21:40
    e.add(engine.BREAK_START, 200)
    e.add(engine.BREAK_END, 120, reason="interruption")
    e.add(engine.REPORT_FINISHED, 1000, label="S1005")                     # 20:00
    e.add(engine.REPORT_EXCLUDED, 5, report_index=5, excluded=True)
    e.add(engine.PARAM_CHANGED, 5, n_total=7)
    e.add(engine.REPORT_FINISHED, 1150, label="S1006")
    e.add(engine.ASSIGNMENT_COMPLETED, 30, set_n_to_graded=True)
    return e.assignment()


def history_reports() -> list:
    e = created(aid="old", n=3, target=600, name="Old lab")
    e.add(engine.SESSION_START, 0)
    for t in (500, 700, 650):
        e.add(engine.REPORT_FINISHED, t)
    e.add(engine.ASSIGNMENT_COMPLETED, 10)
    return e.assignment().reports


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: List[str] = []
        self.text: List[str] = []

    def handle_starttag(self, tag: str, attrs: Any) -> None:
        self.tags.append(tag)

    def handle_data(self, data: str) -> None:
        self.text.append(data)


def parse_html(doc: str) -> _TagCollector:
    p = _TagCollector()
    p.feed(doc)
    p.close()
    return p


def md_table_rows(md: str) -> List[List[str]]:
    """Split Markdown table lines on unescaped pipes; returns one list of row widths per table."""
    tables, cur = [], []
    for line in md.splitlines():
        if line.startswith("|"):
            cells, buf, i = [], "", 0
            while i < len(line):
                ch = line[i]
                if ch == "\\" and i + 1 < len(line):
                    buf += line[i:i + 2]
                    i += 2
                    continue
                if ch == "|":
                    cells.append(buf)
                    buf = ""
                else:
                    buf += ch
                i += 1
            cur.append(cells[1:])
        elif cur:
            tables.append(cur)
            cur = []
    if cur:
        tables.append(cur)
    return tables


class SummaryTestBase(unittest.TestCase):
    def check_doc(self, a: Assignment, history: Optional[list] = None):
        md, doc = summary.generate(a, history or [])
        self.assertIsInstance(md, str)
        self.assertIsInstance(doc, str)
        self.assertTrue(doc.startswith("<!DOCTYPE html>"))
        p = parse_html(doc)
        self.assertNotIn("script", p.tags)
        self.assertNotIn("link", p.tags)
        self.assertNotIn("img", p.tags)
        self.assertNotIn("http://", doc.replace('xmlns="http://www.w3.org/2000/svg"', ""))
        self.assertNotIn("https://", doc)
        for table in md_table_rows(md):
            widths = {len(r) for r in table}
            self.assertEqual(len(widths), 1, f"ragged markdown table: {table}")
        return md, doc


class TestNormalAssignment(SummaryTestBase):
    def setUp(self) -> None:
        self.a = normal_assignment()
        self.st = engine.summary_stats(self.a, [])
        self.md, self.html = self.check_doc(self.a)

    def test_sections_in_order(self) -> None:
        heads = ["## Workload", "## Time", "## Report duration statistics", "## Deviation statistics",
                 "## Breaks", "## Overhead", "## Sessions", "## Charts", "## Appendix: all reports"]
        pos = [self.md.index(h) for h in heads]
        self.assertEqual(pos, sorted(pos))
        hpos = [self.html.index(f"<h2>{h[3:]}</h2>") for h in heads]
        self.assertEqual(hpos, sorted(hpos))

    def test_header(self) -> None:
        self.assertIn("BME 550 Lab 3", self.md)
        self.assertIn(self.st["date_from"], self.md)
        self.assertIn(self.st["date_to"], self.md)
        self.assertNotEqual(self.st["date_from"], self.st["date_to"])
        self.assertIn("**Sessions:** 2", self.md)
        self.assertIn("Completed", self.md)
        self.assertIn("**Generated:**", self.md)

    def test_key_numbers_match_engine(self) -> None:
        st, md = self.st, self.md
        d = st["durations"]
        for key in ("mean", "median", "std", "min", "max", "q1", "q3", "iqr"):
            self.assertIn(fmt_hms(d[key]), md, key)
        self.assertIn(fmt_hms(st["wall_s"]), md)
        self.assertIn(fmt_hms(st["active_s"]), md)
        self.assertIn(fmt_hms(st["break_s"]), md)
        self.assertIn(fmt_hms(st["budget_s"]), md)
        self.assertIn(fmt_hms(st["first_half_mean_s"]), md)
        self.assertIn(fmt_hms(st["second_half_mean_s"]), md)
        self.assertIn(fmt_hms(st["half_change_s"], signed=True), md)
        dv = st["deviation"]
        self.assertIn(fmt_hms(dv["mean_dev_s"], signed=True), md)
        self.assertIn(fmt_hms(dv["mad_s"]), md)
        self.assertIn(summary._pct(dv["mean_dev_pct"], True), md)
        self.assertIn(f"{100 * dv['on_target_rate']:.1f} %", md)
        b = st["breaks"]
        self.assertEqual(b["count"], 2)
        self.assertIn(fmt_hms(b["total_s"]), md)
        self.assertIn(fmt_hms(b["longest_s"]), md)
        self.assertIn(f"{100 * b['ratio_to_wall']:.1f} %", md)
        for s in st["sessions"]:
            self.assertIn(fmt_hms(s["mean_report_s"]), md)
            self.assertIn(fmt_hms(s["wall_s"]), md)

    def test_balance_wording(self) -> None:
        bal = self.st["final_balance_s"]
        expected = ("+" + fmt_hms(abs(bal)) + " ahead") if bal >= 0 else ("−" + fmt_hms(abs(bal)) + " behind")
        self.assertIn(expected, self.md)
        self.assertIn(expected, self.html)

    def test_param_changes_listed(self) -> None:
        self.assertIn("| Target T | 15:00 | 20:00 |", self.md)
        self.assertIn("| Total reports N | 6 | 7 |", self.md)

    def test_breaks_and_appendix(self) -> None:
        self.assertIn("meal", self.md)
        self.assertIn("lunch", self.md)
        self.assertIn("interruption", self.md)
        for r in self.st["report_rows"]:
            self.assertIn(r["label"], self.md)
        self.assertIn("| yes |", self.md)  # excluded report 5

    def test_no_history(self) -> None:
        self.assertIn("No historical data", self.md)

    def test_charts(self) -> None:
        self.assertEqual(self.html.count("<svg"), 3)
        self.assertIn("url(#hatch)", self.html)        # excluded bar is hatched
        self.assertIn("Target 15:00 → 20:00", self.html)
        self.assertIn("Target 15:00", self.html)      # histogram marks both targets
        self.assertIn("@media print", self.html)
        self.assertNotIn("Not enough data", self.html)
        self.assertIn("in the HTML version", self.md)


class TestOverhead(SummaryTestBase):
    def test_overhead_section_and_on_task(self) -> None:
        e = created(n=2, target=900)
        e.add(engine.SESSION_START, 0)
        e.add(engine.OVERHEAD_START, 60)
        e.add(engine.OVERHEAD_END, 480, reason="calibration", note="first five")
        e.add(engine.REPORT_FINISHED, 840)
        e.add(engine.REPORT_FINISHED, 900)
        e.add(engine.OVERHEAD_START, 5)
        e.add(engine.OVERHEAD_END, 720, reason="feedback")
        e.add(engine.ASSIGNMENT_COMPLETED, 1)
        a = e.assignment()
        old = created(aid="old", n=1, target=900, name="Old lab")
        old.add(engine.SESSION_START, 0).add(engine.OVERHEAD_START, 100).add(engine.OVERHEAD_END, 100)
        old.add(engine.REPORT_FINISHED, 800).add(engine.ASSIGNMENT_COMPLETED, 1)
        md, doc = self.check_doc(a)
        md, _ = summary.generate(a, [], [old.assignment()])
        st = engine.summary_stats(a, [], [old.assignment()])
        self.assertEqual(st["overhead_s"], 1200)
        self.assertIn(f"**On task (active + overhead):** {fmt_hms(st['on_task_s'])}", md)
        self.assertIn("**Overhead:** 20:00", md)
        self.assertIn("| Calibration | 1 | 08:00 |", md)
        self.assertIn("first five", md)
        self.assertIn("**Historical overhead / on-task (1 assignment with overhead):** 10.0 %", md)  # 100 of 1000 s
        plain = created(aid="plain", n=1, name="No overhead")
        plain.add(engine.SESSION_START, 0).add(engine.REPORT_FINISHED, 900).add(engine.ASSIGNMENT_COMPLETED, 1)
        md2, _ = summary.generate(a, [], [old.assignment(), plain.assignment()])  # no-overhead one is skipped
        self.assertIn("(1 assignment with overhead):** 10.0 %", md2)
        self.assertIn("| after #2 |", md)  # feedback written after the last report

    def test_no_overhead(self) -> None:
        md, _ = self.check_doc(normal_assignment())
        self.assertIn("No overhead recorded.", md)


class TestHistory(SummaryTestBase):
    def test_comparison(self) -> None:
        a = normal_assignment()
        hist = history_reports()
        st = engine.summary_stats(a, hist)
        md, _ = self.check_doc(a, hist)
        self.assertNotIn("No historical data", md)
        self.assertIn("1 completed assignment, 3 non-excluded reports", md)
        diff = summary._pct(st["diff_mean_dev_pct_vs_hist"], True).replace(" %", " pp")
        self.assertIn(diff, md)
        self.assertIn(summary._pct(st["historical_deviation"]["mean_dev_pct"], True), md)


class TestEdgeCases(SummaryTestBase):
    def test_created_only(self) -> None:
        a = created().assignment()
        md, doc = self.check_doc(a)
        self.assertIn("In progress", md)
        self.assertIn("No sessions recorded.", md)
        self.assertIn("No breaks recorded.", md)
        self.assertIn("No reports finished yet.", md)
        self.assertIn("—", md)
        self.assertIn("Not enough data", doc)
        self.assertEqual(doc.count("<svg"), 0)

    def test_session_open_no_reports(self) -> None:
        a = created().add(engine.SESSION_START, 10).assignment()
        md, doc = self.check_doc(a)
        self.assertIn("in progress", md)  # wall time of the open session

    def test_on_break_in_progress(self) -> None:
        e = created().add(engine.SESSION_START, 10).add(engine.REPORT_FINISHED, 800)
        e.add(engine.BREAK_START, 100, reason="personal")
        md, doc = self.check_doc(e.assignment())
        self.assertIn("In progress", md)
        self.assertEqual(doc.count("<svg"), 3)

    def test_single_report(self) -> None:
        e = created(n=1).add(engine.SESSION_START, 10).add(engine.REPORT_FINISHED, 930)
        e.add(engine.ASSIGNMENT_COMPLETED, 5)
        a = e.assignment()
        md, doc = self.check_doc(a)
        self.assertEqual(doc.count("<svg"), 3)
        self.assertIn("−00:30 behind", md)
        self.assertIn("not enough reports", md)

    def test_all_excluded(self) -> None:
        e = created(n=2).add(engine.SESSION_START, 10)
        e.add(engine.REPORT_FINISHED, 700).add(engine.REPORT_FINISHED, 900)
        e.add(engine.REPORT_EXCLUDED, 1, report_index=1, excluded=True)
        e.add(engine.REPORT_EXCLUDED, 1, report_index=2, excluded=True)
        e.add(engine.ASSIGNMENT_COMPLETED, 5)
        md, doc = self.check_doc(e.assignment())
        self.assertIn("Over 0 non-excluded report(s).", md)
        self.assertIn("No non-excluded reports to plot.", doc)
        self.assertEqual(doc.count("<svg"), 2)

    def test_zero_duration_reports(self) -> None:
        e = created(n=2).add(engine.SESSION_START, 10)
        e.add(engine.REPORT_FINISHED, 0).add(engine.REPORT_FINISHED, 0)
        self.check_doc(e.assignment())

    def test_long_outlier(self) -> None:
        e = created(n=3).add(engine.SESSION_START, 10)
        for t in (60, 900, 5 * 3600):
            e.add(engine.REPORT_FINISHED, t)
        self.check_doc(e.assignment())


class TestEscaping(SummaryTestBase):
    EVIL = "<script>alert(1)</script>|x"

    def setUp(self) -> None:
        e = created(n=2, name='Lab <b>"1"</b> | & co', course="<i>C</i>")
        e.add(engine.SESSION_START, 10)
        e.add(engine.REPORT_FINISHED, 800, label=self.EVIL + "\nline2")
        e.add(engine.BREAK_START, 10, reason="<img src=x onerror=alert(2)>", note="a|b\nc")
        e.add(engine.BREAK_END, 60)
        e.add(engine.REPORT_FINISHED, 900, label=self.EVIL)
        e.add(engine.ASSIGNMENT_COMPLETED, 5)
        self.md, self.html = self.check_doc(e.assignment())

    def test_html_escaped(self) -> None:
        self.assertNotIn("<script>", self.html)
        self.assertNotIn("<img", self.html)
        self.assertNotIn("<b>", self.html)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;|x", self.html)
        self.assertIn("&lt;img src=x onerror=alert(2)&gt;", self.html)
        p = parse_html(self.html)
        self.assertNotIn("b", p.tags)
        self.assertNotIn("<i>C</i>", self.html)
        self.assertIn("&lt;i&gt;C&lt;/i&gt;", self.html)
        self.assertIn(self.EVIL, "".join(p.text))  # round-trips as text

    def test_markdown_escaped(self) -> None:
        self.assertNotIn("<script>", self.md)
        self.assertIn("\\<script\\>alert(1)\\</script\\>\\|x", self.md)
        self.assertIn("a\\|b c", self.md)      # pipe escaped, newline flattened
        for line in self.md.splitlines():
            self.assertFalse(line.startswith("line2"))


if __name__ == "__main__":
    unittest.main()
