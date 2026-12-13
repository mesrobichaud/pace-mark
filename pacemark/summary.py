"""Assignment summary document (design doc §8) as Markdown and printable HTML.

Every figure comes from ``engine.summary_stats`` so the summary always matches the
engine (AC-8). This module only formats. It builds one list of content blocks and
renders it twice, so both formats have the same content in the same order. The
HTML version is a single self-contained file with inline CSS and inline SVG charts.
"""
from __future__ import annotations

import html as _html
import math
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import engine
from .engine import Assignment, Report
from .timeutil import fmt_hms

DASH = "—"
MINUS = "−"

# Block kinds: ("h2", title) ("p", text) ("kv", [(label, value)])
#              ("table", headers, rows, aligns) ("charts",)
# aligns is one char per column: "r" right-aligned number, "l" text, "t" timestamp.
Block = Tuple[Any, ...]


def generate(a: Assignment, history: List[Report],
             history_assignments: Optional[List[Assignment]] = None) -> Tuple[str, str]:
    """Return (markdown, html) for the assignment summary document."""
    st = engine.summary_stats(a, history, history_assignments)
    generated = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z").strip()
    header = _header(st, generated)
    blocks = _blocks(st)
    return _render_md(header, blocks), _render_html(st, header, blocks)


# --------------------------------------------------------------------------- formatting

def _dur(x: Optional[float]) -> str:
    return fmt_hms(x)


def _sdur(x: Optional[float]) -> str:
    return fmt_hms(x, signed=True)


def _pct(x: Optional[float], signed: bool = False) -> str:
    if x is None:
        return DASH
    s = f"{x:+.1f}" if signed else f"{x:.1f}"
    return s.replace("-", MINUS) + " %"


def _rate(x: Optional[float]) -> str:
    return DASH if x is None else _pct(100.0 * x)


def _num(x: Any) -> str:
    return DASH if x is None or x == "" else str(x)


def _reason(r: str) -> str:
    return r[:1].upper() + r[1:] if r else "(none)"


def _balance(x: Optional[float]) -> str:
    """Final balance as '+mm:ss ahead' or '−mm:ss behind' (§5.2)."""
    if x is None:
        return DASH
    return ("+" + fmt_hms(abs(x)) + " ahead") if x >= 0 else (MINUS + fmt_hms(abs(x)) + " behind")


def _dt(iso: str, fmt: str = "%Y-%m-%d %H:%M:%S") -> str:
    if not iso:
        return DASH
    try:
        return datetime.fromisoformat(iso).strftime(fmt)
    except ValueError:
        return iso


def _dt_pair(start: str, end: str) -> Tuple[str, str]:
    """Start as full date-time; end as time only when on the same day."""
    s = _dt(start)
    if end and start and _dt(start, "%Y-%m-%d") == _dt(end, "%Y-%m-%d"):
        return s, _dt(end, "%H:%M:%S")
    return s, _dt(end)


def _date_range(st: Dict[str, Any]) -> str:
    f, t = st["date_from"], st["date_to"]
    if not f and not t:
        return DASH
    if f == t or not t:
        return f
    return f"{f} – {t}"


# --------------------------------------------------------------------------- content

def _header(st: Dict[str, Any], generated: str) -> Dict[str, Any]:
    completed = st["completed_ts"]
    return {
        "title": st["name"] or "Untitled assignment",
        "kv": [
            ("Course", st["course"] or DASH),
            ("Dates", _date_range(st)),
            ("Sessions", _num(st["sessions_count"])),
            ("Status", ("Completed " + _dt(completed)) if completed else "In progress"),
            ("Assignment ID", st["assignment_id"] or DASH),
            ("Generated", generated),
        ],
    }


def _blocks(st: Dict[str, Any]) -> List[Block]:
    b: List[Block] = []
    d, dv, hv, brk = st["durations"], st["deviation"], st["historical_deviation"], st["breaks"]
    oh = st["overhead"]

    # ---- 2. Workload
    b.append(("h2", "Workload"))
    b.append(("kv", [
        ("Total reports (N)", _num(st["n_total"])),
        ("Graded", _num(st["graded"])),
        ("Remaining", _num(st["remaining"])),
        ("Target per report (T)", _dur(st["target_s"])),
    ]))
    changes = ([(c["ts"], "Target T", _dur(c["old"]), _dur(c["new"])) for c in st["target_changes"]]
               + [(c["ts"], "Total reports N", _num(c["old"]), _num(c["new"])) for c in st["n_changes"]])
    changes.sort(key=lambda c: c[0])
    if changes:
        b.append(("table", ["Changed at", "Parameter", "From", "To"],
                  [[_dt(ts), p, o, n] for ts, p, o, n in changes], "tlrr"))
    else:
        b.append(("p", "No changes to N or T during this assignment."))

    # ---- 3. Time
    b.append(("h2", "Time"))
    gap = st["budget_minus_active_s"]
    b.append(("kv", [
        ("Wall-clock", _dur(st["wall_s"])),
        ("On task (active + overhead)", _dur(st["on_task_s"])),
        ("Active (report time)", _dur(st["active_s"])),
        ("Overhead", _dur(st["overhead_s"])),
        ("Breaks", _dur(st["break_s"])),
        ("Budget (N·T)", _dur(st["budget_s"])),
        ("Budget − active", _sdur(gap) + (" (under budget)" if gap >= 0 else " (over budget)")),
        ("Final balance", _balance(st["final_balance_s"])),
    ]))
    if st["target_changes"]:
        b.append(("p", "Budget uses each finished report's own target plus the remaining reports "
                       "at the current target."))
    if st["overhead_s"]:
        b.append(("p", "Budget, balance and all report statistics cover report time only; "
                       "overhead is counted in on-task time."))
    if st["adjustments"]:
        n = len(st["adjustments"])
        note = (f"The elapsed time of a report was corrected {n} time{'s' if n != 1 else ''}. "
                "Time removed from a report counts as break time.")
        if st["added_s"]:
            note += (f" Time added to a report ({_dur(st['added_s'])} in all) was not timed, so it is not in the "
                     "wall-clock time: wall-clock + added = active + overhead + breaks.")
        b.append(("p", note))
        b.append(("table", ["Corrected at", "Session", "Report #", "From", "To", "Change"],
                  [[_dt(x["ts"]), _num(x["session_id"]), _num(x["report_index"]), _dur(x["old_s"]),
                    _dur(x["new_s"]), _sdur(x["change_s"])] for x in st["adjustments"]], "trrrrr"))

    # ---- 4. Report durations
    b.append(("h2", "Report duration statistics"))
    b.append(("p", f"Over {d['count']} report(s)."))
    b.append(("kv", [
        ("Count", _num(d["count"])),
        ("Mean", _dur(d["mean"])),
        ("Median", _dur(d["median"])),
        ("Standard deviation", _dur(d["std"])),
        ("Minimum", _dur(d["min"])),
        ("Maximum", _dur(d["max"])),
        ("Q1 (25th percentile)", _dur(d["q1"])),
        ("Q3 (75th percentile)", _dur(d["q3"])),
        ("Interquartile range", _dur(d["iqr"])),
    ]))
    change = st["half_change_s"]
    if change is None:
        trend = "not enough reports"
    elif round(change) > 0:
        trend = "slower in second half: possible fatigue"
    elif round(change) < 0:
        trend = "faster in second half: speed-up"
    else:
        trend = "no change"
    b.append(("table", ["Fatigue / speed-up indicator", "Value"], [
        ["First-half mean", _dur(st["first_half_mean_s"])],
        ["Second-half mean", _dur(st["second_half_mean_s"])],
        ["Change (second − first)", _sdur(change) + f" ({trend})" if change is not None else trend],
    ], "lr"))
    if st["sessions"]:
        b.append(("table", ["Session", "Mean report time"],
                  [[f"Session {s['session_id']} ({s['date']})", _dur(s["mean_report_s"])]
                   for s in st["sessions"]], "lr"))

    # ---- 4b. Checkpoints, only for assignments timed with them
    cp = st["checkpoints"]
    if cp["rows"]:
        n = cp["reports"]
        b.append(("h2", "Checkpoints"))
        b.append(("p", f"Mean time in each checkpoint over {n} report{'s' if n != 1 else ''}, "
                       "against its expected time (its share of the target). A part not reached before Finish "
                       "counts as 00:00. Reached on time: the share of reports that reached the end of the part "
                       "by its expected time."))
        b.append(("table", ["Checkpoint", "Reports", "Mean time", "Expected", "Difference", "Share of report time",
                            "Share of target", "Reached on time"],
                  [[r["name"], _num(r["count"]), _dur(r["mean_s"]), _dur(r["expected_s"]), _sdur(r["diff_s"]),
                    _rate(r["share_of_time"]), _rate(r["share_of_target"]), _rate(r["on_time_rate"])]
                   for r in cp["rows"]], "lrrrrrrr"))

    # ---- 5. Deviation
    b.append(("h2", "Deviation statistics"))
    has_hist = bool(hv["count"])
    hcol = (lambda v: v) if has_hist else (lambda v: DASH)
    b.append(("table", ["Statistic", "This assignment", "Historical"], [
        ["Reports", _num(dv["count"]), hcol(_num(hv["count"]))],
        ["Mean signed deviation", _sdur(dv["mean_dev_s"]), hcol(_sdur(hv["mean_dev_s"]))],
        ["Mean absolute deviation", _dur(dv["mad_s"]), hcol(_dur(hv["mad_s"]))],
        ["Mean relative deviation", _pct(dv["mean_dev_pct"], True), hcol(_pct(hv["mean_dev_pct"], True))],
        ["On-target rate (t ≤ T)", _rate(dv["on_target_rate"]), hcol(_rate(hv["on_target_rate"]))],
    ], "lrr"))
    if has_hist:
        na = st["historical_assignments"]
        diff = st["diff_mean_dev_pct_vs_hist"]
        diff_s = DASH if diff is None else _pct(diff, True).replace(" %", " pp")
        b.append(("kv", [
            ("Difference in mean relative deviation (this − historical)", diff_s),
            ("Historical basis", f"{na} completed assignment{'s' if na != 1 else ''}, "
                                 f"{hv['count']} report{'s' if hv['count'] != 1 else ''}"),
        ]))
    else:
        b.append(("p", "No historical data: no other completed assignments to compare with."))

    # ---- 6. Breaks
    b.append(("h2", "Breaks"))
    b.append(("kv", [
        ("Count", _num(brk["count"])),
        ("Total", _dur(brk["total_s"])),
        ("Mean", _dur(brk["mean_s"])),
        ("Longest", _dur(brk["longest_s"])),
        ("Break / wall-clock", _rate(brk["ratio_to_wall"])),
    ]))
    if st["break_rows"]:
        rows = []
        for r in st["break_rows"]:
            s, e = _dt_pair(r["start_ts"], r["end_ts"])
            rows.append([_num(r["break_index"]), _num(r["session_id"]), s, e,
                         _dur(r["duration_s"]) if r["duration_s"] != "" else DASH,
                         _num(r["during_report_index"]), r["reason"] or DASH, r["note"] or DASH])
        b.append(("table", ["#", "Session", "Start", "End", "Duration", "During report #", "Reason", "Note"],
                  rows, "rrttrrll"))
    else:
        b.append(("p", "No breaks recorded."))
    removed = st.get("removed_break_rows") or []
    if removed:
        rows = []
        for r in removed:
            s, e = _dt_pair(r["start_ts"], r["end_ts"])
            if r["count_as"] == "report":
                counted = f"active time on report #{r['during_report_index']}"
            elif r["duration_s"] == 0:  # an open break, removed by ending the session when it started
                counted = "not counted; the session ended when the break started"
            else:
                counted = "not counted"
            rows.append([_num(r["break_index"]), _num(r["session_id"]), s, e,
                         _dur(r["duration_s"]) if r["duration_s"] != "" else DASH, counted])
        b.append(("p", "Removed breaks are not in the figures above. A break removed without marking time "
                       "is also left out of the session's wall time."))
        b.append(("table", ["Removed break #", "Session", "Start", "End", "Duration", "Time counted as"],
                  rows, "rrttrl"))

    # ---- 7. Overhead
    b.append(("h2", "Overhead"))
    if oh["count"]:
        hist = oh["historical"]
        kv = [
            ("Count", _num(oh["count"])),
            ("Total", _dur(oh["total_s"])),
            ("Mean", _dur(oh["mean_s"])),
            ("Longest", _dur(oh["longest_s"])),
            ("Overhead / on-task", _rate(oh["ratio_to_on_task"])),
        ]
        if hist["assignments"]:
            n = hist["assignments"]
            kv.append((f"Historical overhead / on-task ({n} assignment{'s' if n != 1 else ''} with overhead)",
                       _rate(hist["ratio"])))
        b.append(("kv", kv))
        b.append(("table", ["Reason", "Count", "Total"],
                  [[_reason(r["reason"]), _num(r["count"]), _dur(r["total_s"])] for r in oh["by_reason"]],
                  "lrr"))
        rows = []
        for r in st["overhead_rows"]:
            s, e = _dt_pair(r["start_ts"], r["end_ts"])
            k = r["during_report_index"]
            rows.append([_num(r["break_index"]), _num(r["session_id"]), s, e, _dur(r["duration_s"]),
                         f"after #{k - 1}" if k > st["n_total"] else _num(k), r["reason"] or DASH, r["note"] or DASH])
        b.append(("table", ["#", "Session", "Start", "End", "Duration", "During report #", "Reason", "Note"],
                  rows, "rrttrrll"))
    else:
        b.append(("p", "No overhead recorded."))

    # ---- 8. Sessions
    b.append(("h2", "Sessions"))
    if st["sessions"]:
        b.append(("table", ["Session", "Date", "Reports graded", "Mean report time", "Overhead", "Break time",
                            "Wall time"],
                  [[_num(s["session_id"]), s["date"], _num(s["reports"]), _dur(s["mean_report_s"]),
                    _dur(s["overhead_s"]), _dur(s["break_s"]), _dur(s["wall_s"]) if s["end_ts"] else "in progress"]
                   for s in st["sessions"]], "rlrrrrr"))
    else:
        b.append(("p", "No sessions recorded."))

    # ---- 9. Charts
    b.append(("h2", "Charts"))
    b.append(("charts",))

    # ---- 10. Appendix
    b.append(("h2", "Appendix: all reports"))
    if st["report_rows"]:
        rows = []
        for r in st["report_rows"]:
            s, e = _dt_pair(r["start_ts"], r["finish_ts"])
            rows.append([_num(r["report_index"]), r["label"], _num(r["session_id"]), s, e,
                         _dur(r["active_s"]), _dur(r["target_s"]), _sdur(r["deviation_s"]),
                         _pct(r["deviation_pct"], True)])
        b.append(("table", ["#", "Label", "Session", "Start", "Finish", "Active", "Target",
                            "Deviation", "Deviation %"], rows, "rlrttrrrr"))
    else:
        b.append(("p", "No reports finished yet."))
    return b


# --------------------------------------------------------------------------- markdown

_MD_SPECIAL = "\\|<>`*[]"


def _md(s: Any) -> str:
    """Escape text for a Markdown table cell or inline text: pipes, newlines, HTML, emphasis."""
    s = str(s).replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    return "".join("\\" + ch if ch in _MD_SPECIAL else ch for ch in s)


def _render_md(header: Dict[str, Any], blocks: List[Block]) -> str:
    out: List[str] = [f"# Grading summary: {_md(header['title'])}", ""]
    out += [f"- **{_md(k)}:** {_md(v)}" for k, v in header["kv"]]
    out.append("")
    for blk in blocks:
        kind = blk[0]
        if kind == "h2":
            out += [f"## {_md(blk[1])}", ""]
        elif kind == "p":
            out += [_md(blk[1]), ""]
        elif kind == "kv":
            out += [f"- **{_md(k)}:** {_md(v)}" for k, v in blk[1]]
            out.append("")
        elif kind == "table":
            _, headers, rows, aligns = blk
            out.append("| " + " | ".join(_md(h) for h in headers) + " |")
            out.append("|" + "|".join("---:" if al == "r" else "---" for al in aligns) + "|")
            for row in rows:
                out.append("| " + " | ".join(_md(c) for c in row) + " |")
            out.append("")
        elif kind == "charts":
            out += ["Charts (report durations, cumulative balance, duration histogram) are included "
                    "in the HTML version of this summary.", ""]
    return "\n".join(out).rstrip("\n") + "\n"


# --------------------------------------------------------------------------- html

def _e(s: Any) -> str:
    return _html.escape(str(s), quote=True)


CSS = """
:root { color-scheme: light; --ink:#1d1d1b; --ink-2:#52514e; --ink-3:#7a7974; --rule:#e3e2de;
  --rule-2:#cfcdc7; --bg:#ffffff; --panel:#f7f7f5; --blue:#2a78d6; --red:#e34948; }
* { box-sizing: border-box; }
html { background: var(--bg); }
body { margin: 0; background: var(--bg); color: var(--ink);
  font: 14px/1.45 -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
  -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.page { max-width: 960px; margin: 0 auto; padding: 32px 24px 48px; }
header.doc { border-bottom: 2px solid var(--ink); padding-bottom: 16px; margin-bottom: 8px; }
.eyebrow { font-size: 12px; letter-spacing: .08em; text-transform: uppercase; color: var(--ink-2); margin: 0 0 4px; }
h1 { font-size: 26px; line-height: 1.2; margin: 0 0 12px; font-weight: 650; overflow-wrap: anywhere; }
.meta { display: flex; flex-wrap: wrap; gap: 6px 28px; margin: 0; }
.meta div { min-width: 0; }
.meta dt { font-size: 11px; text-transform: uppercase; letter-spacing: .06em; color: var(--ink-3); }
.meta dd { margin: 0; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin: 20px 0 8px; }
.tile { background: var(--panel); border: 1px solid var(--rule); border-radius: 8px; padding: 12px 14px; }
.tile .k { font-size: 12px; color: var(--ink-2); }
.tile .v { font-size: 22px; font-weight: 600; font-variant-numeric: tabular-nums; line-height: 1.25; }
.tile .s { font-size: 12px; color: var(--ink-2); }
section { margin-top: 28px; }
h2 { font-size: 17px; font-weight: 650; margin: 0 0 10px; padding-bottom: 4px; border-bottom: 1px solid var(--rule); }
p { margin: 8px 0; color: var(--ink-2); }
.tbl { overflow-x: auto; margin: 10px 0; }
table { border-collapse: collapse; font-variant-numeric: tabular-nums; break-inside: avoid; page-break-inside: avoid; }
table.data { width: 100%; }
th, td { padding: 5px 10px; text-align: left; vertical-align: top; border-bottom: 1px solid var(--rule); }
thead th { font-size: 12px; font-weight: 600; color: var(--ink-2); background: var(--panel);
  border-bottom: 1px solid var(--rule-2); white-space: nowrap; }
td.r, th.r { text-align: right; white-space: nowrap; }
td.l { overflow-wrap: anywhere; }
td.t, th.t { white-space: nowrap; }
table.data tbody tr:nth-child(even) td { background: #fbfbfa; }
table.data.narrow { width: auto; min-width: min(100%, 420px); }
table.kv { min-width: min(100%, 420px); }
table.kv th { font-weight: 400; color: var(--ink-2); padding-right: 28px; }
table.kv td { text-align: right; font-weight: 500; }
td.muted { color: var(--ink-3); }
.chart { margin: 14px 0 22px; break-inside: avoid; page-break-inside: avoid; }
.chart h3 { font-size: 14px; font-weight: 600; margin: 0 0 4px; }
.chart svg { width: 100%; height: auto; display: block; }
.chart .cap { font-size: 12px; color: var(--ink-2); margin: 4px 0 0; }
.legend { display: flex; flex-wrap: wrap; gap: 4px 16px; font-size: 12px; color: var(--ink-2); margin: 2px 0 4px; }
.legend span { display: inline-flex; align-items: center; gap: 6px; }
.sw { display: inline-block; width: 12px; height: 12px; border-radius: 2px; }
.sw.bar { background: var(--blue); }
.sw.line { width: 18px; height: 0; border-top: 2px dashed var(--ink); border-radius: 0; }
.sw.ahead { background: rgba(42,120,214,.22); }
.sw.behind { background: rgba(227,73,72,.22); }
.nodata { border: 1px dashed var(--rule-2); border-radius: 8px; padding: 28px; text-align: center; color: var(--ink-3); }
footer { margin-top: 36px; padding-top: 10px; border-top: 1px solid var(--rule); font-size: 12px; color: var(--ink-3); }
@media (max-width: 480px) { .page { padding: 20px 16px 32px; } h1 { font-size: 22px; } }
@media print {
  @page { size: A4; margin: 14mm 12mm; }
  body { font-size: 10.5pt; }
  .page { max-width: none; padding: 0; }
  section { margin-top: 18px; }
  h2 { break-after: avoid; page-break-after: avoid; }
  .tbl { overflow: visible; }
  thead { display: table-header-group; }
  tr, .tile, .chart { break-inside: avoid; page-break-inside: avoid; }
  table.data tbody tr:nth-child(even) td { background: #fafafa; }
}
"""


def _render_table(headers: Sequence[str], rows: Sequence[Sequence[Any]], aligns: str) -> str:
    # aligns: r = right (numbers), l = left (text, wraps), t = left, no wrap (timestamps)
    cls = [{"r": "r", "t": "t"}.get(al, "l") for al in aligns]
    h = "".join(f'<th class="{c}" scope="col">{_e(t)}</th>' for t, c in zip(headers, cls))
    body = []
    for row in rows:
        cells = []
        for v, c in zip(row, cls):
            muted = " muted" if v == DASH else ""
            cells.append(f'<td class="{c}{muted}">{_e(v)}</td>')
        body.append("<tr>" + "".join(cells) + "</tr>")
    narrow = " narrow" if len(headers) <= 2 else ""
    return (f'<div class="tbl"><table class="data{narrow}"><thead><tr>{h}</tr></thead>'
            f'<tbody>{"".join(body)}</tbody></table></div>')


def _render_kv(items: Sequence[Tuple[str, str]]) -> str:
    rows = "".join(f'<tr><th scope="row">{_e(k)}</th><td class="{"muted" if v == DASH else ""}">{_e(v)}</td></tr>'
                   for k, v in items)
    return f'<div class="tbl"><table class="kv"><tbody>{rows}</tbody></table></div>'


def _tiles(st: Dict[str, Any]) -> str:
    bal = st["final_balance_s"]
    d, dv = st["durations"], st["deviation"]
    tiles = [
        ("Final balance", ("+" if bal >= 0 else MINUS) + fmt_hms(abs(bal)), "ahead" if bal >= 0 else "behind"),
        ("Active time", _dur(st["active_s"]), "budget " + _dur(st["budget_s"])),
        ("Mean report time", _dur(d["mean"]), "target " + _dur(st["target_s"])),
        ("On-target rate", _rate(dv["on_target_rate"]), f"{dv['count']} reports"),
    ]
    return '<div class="tiles">' + "".join(
        f'<div class="tile"><div class="k">{_e(k)}</div><div class="v">{_e(v)}</div>'
        f'<div class="s">{_e(s)}</div></div>' for k, v, s in tiles) + "</div>"


def _render_html(st: Dict[str, Any], header: Dict[str, Any], blocks: List[Block]) -> str:
    parts: List[str] = []
    title = header["title"]
    parts.append(f'<header class="doc"><p class="eyebrow">Grading summary</p><h1>{_e(title)}</h1><dl class="meta">')
    for k, v in header["kv"]:
        parts.append(f"<div><dt>{_e(k)}</dt><dd>{_e(v)}</dd></div>")
    parts.append("</dl></header>")
    parts.append(_tiles(st))
    open_section = False
    for blk in blocks:
        kind = blk[0]
        if kind == "h2":
            if open_section:
                parts.append("</section>")
            parts.append(f"<section><h2>{_e(blk[1])}</h2>")
            open_section = True
        elif kind == "p":
            parts.append(f"<p>{_e(blk[1])}</p>")
        elif kind == "kv":
            parts.append(_render_kv(blk[1]))
        elif kind == "table":
            parts.append(_render_table(blk[1], blk[2], blk[3]))
        elif kind == "charts":
            parts.append(_chart_durations(st))
            parts.append(_chart_balance(st))
            parts.append(_chart_histogram(st))
    if open_section:
        parts.append("</section>")
    gen = dict(header["kv"]).get("Generated", "")
    parts.append(f"<footer>Generated {_e(gen)} by PaceMark from the assignment event log.</footer>")
    return ("<!DOCTYPE html>\n<html lang=\"en\">\n<head>\n<meta charset=\"utf-8\">\n"
            "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
            f"<title>Summary: {_e(title)}</title>\n<style>{CSS}</style>\n</head>\n<body>\n"
            f"<main class=\"page\">\n" + "\n".join(parts) + "\n</main>\n</body>\n</html>\n")


# --------------------------------------------------------------------------- charts (inline SVG)

W, H = 720, 280
ML, MR, MT, MB = 60, 18, 18, 40
PW, PH = W - ML - MR, H - MT - MB
INK, INK2, GRID, BLUE, RED = "#1d1d1b", "#52514e", "#e6e5e1", "#2a78d6", "#e34948"
_TIME_STEPS = (1, 2, 5, 10, 15, 30, 60, 120, 180, 300, 600, 900, 1200, 1800, 3600, 7200, 14400, 28800)


def _f(x: float) -> str:
    return f"{x:.1f}".rstrip("0").rstrip(".")


def _time_step(span: float, max_ticks: int = 6) -> int:
    for s in _TIME_STEPS:
        if span / s <= max_ticks:
            return s
    return int(math.ceil(span / max_ticks / 3600.0)) * 3600


def _count_step(span: float, max_ticks: int = 6) -> int:
    mag = 1
    while True:
        for m in (1, 2, 5):
            if span / (m * mag) <= max_ticks:
                return m * mag
        mag *= 10


def _index_step(n: int, max_labels: int = 12) -> int:
    return _count_step(max(1, n), max_labels)


def _no_data(title: str, msg: str = "Not enough data to draw this chart.") -> str:
    return f'<div class="chart"><h3>{_e(title)}</h3><div class="nodata">{_e(msg)}</div></div>'


def _svg_open(label: str) -> str:
    return (f'<svg viewBox="0 0 {W} {H}" role="img" aria-label="{_e(label)}" '
            f'xmlns="http://www.w3.org/2000/svg" font-family="-apple-system, Segoe UI, Roboto, Arial, sans-serif" '
            f'font-size="11">')


def _hgrid(ticks: List[Tuple[float, str]], y_of) -> str:
    out = []
    for v, lab in ticks:
        y = y_of(v)
        out.append(f'<line x1="{ML}" x2="{ML + PW}" y1="{_f(y)}" y2="{_f(y)}" stroke="{GRID}" stroke-width="1"/>')
        out.append(f'<text x="{ML - 8}" y="{_f(y + 3.5)}" text-anchor="end" fill="{INK2}">{_e(lab)}</text>')
    return "".join(out)


def _bar_path(x: float, y_top: float, w: float, y_base: float, r: float = 3.0) -> str:
    """Bar with rounded top corners, square at the baseline."""
    h = y_base - y_top
    r = max(0.0, min(r, w / 2.0, h))
    if r <= 0.01:
        return f"M{_f(x)},{_f(y_base)}V{_f(y_top)}H{_f(x + w)}V{_f(y_base)}Z"
    return (f"M{_f(x)},{_f(y_base)}V{_f(y_top + r)}Q{_f(x)},{_f(y_top)} {_f(x + r)},{_f(y_top)}"
            f"H{_f(x + w - r)}Q{_f(x + w)},{_f(y_top)} {_f(x + w)},{_f(y_top + r)}V{_f(y_base)}Z")


def _x_index_labels(n: int, x_center) -> str:
    step = _index_step(n)
    out = []
    for i in range(1, n + 1):
        if i == 1 or i % step == 0:
            out.append(f'<text x="{_f(x_center(i))}" y="{MT + PH + 16}" text-anchor="middle" fill="{INK2}">{i}</text>')
    out.append(f'<text x="{ML + PW / 2}" y="{H - 4}" text-anchor="middle" fill="{INK2}">Report #</text>')
    return "".join(out)


def _chart_durations(st: Dict[str, Any]) -> str:
    title = "Report duration by report"
    rows = st["report_rows"]
    if not rows:
        return _no_data(title)
    n = len(rows)
    vmax = max(max(r["active_s"] for r in rows), max(r["target_s"] for r in rows))
    step = _time_step(max(vmax * 1.08, 1))
    top = max(step, math.ceil(vmax * 1.08 / step) * step)
    base = MT + PH

    def y(v: float) -> float:
        return MT + PH * (1.0 - v / top)

    band = PW / n
    gap = min(2.0, band * 0.25)
    bw = band - gap
    ticks = [(v, fmt_hms(v)) for v in range(0, int(top) + 1, step)]
    out = [_svg_open("Bar chart of active time per report with the target line"), _hgrid(ticks, y)]
    for i, r in enumerate(rows):
        x = ML + i * band + gap / 2
        yt = y(r["active_s"])
        tip = (f"#{r['report_index']} {r['label']}: {fmt_hms(r['active_s'])} "
               f"(target {fmt_hms(r['target_s'])}, {fmt_hms(r['deviation_s'], signed=True)})")
        out.append(f'<g><title>{_e(tip)}</title>'
                   f'<rect x="{_f(ML + i * band)}" y="{MT}" width="{_f(band)}" height="{PH}" fill="transparent"/>'
                   f'<path d="{_bar_path(x, yt, bw, base)}" fill="{BLUE}"/></g>')
    # target step line (each report's own target)
    d = f"M{_f(ML)},{_f(y(rows[0]['target_s']))}"
    for i, r in enumerate(rows):
        if i and r["target_s"] != rows[i - 1]["target_s"]:
            d += f"V{_f(y(r['target_s']))}"
        d += f"H{_f(ML + (i + 1) * band)}"
    out.append(f'<path d="{d}" fill="none" stroke="#ffffff" stroke-width="4" stroke-linejoin="round" opacity="0.8"/>')
    out.append(f'<path d="{d}" fill="none" stroke="{INK}" stroke-width="2" stroke-dasharray="6 4"/>')
    out.append(f'<line x1="{ML}" x2="{ML + PW}" y1="{base}" y2="{base}" stroke="{INK2}" stroke-width="1"/>')
    out.append(_x_index_labels(n, lambda i: ML + (i - 0.5) * band))
    out.append("</svg>")
    tseq: List[int] = []
    for r in rows:
        if not tseq or tseq[-1] != r["target_s"]:
            tseq.append(r["target_s"])
    tlab = "Target " + " → ".join(fmt_hms(t) for t in tseq)
    legend = ('<div class="legend"><span><i class="sw bar"></i>Active time</span>'
              f'<span><i class="sw line"></i>{_e(tlab)}</span></div>')
    cap = "Hover a bar for its values; all values are listed in the appendix."
    return (f'<div class="chart"><h3>{_e(title)}</h3>{legend}{"".join(out)}'
            f'<p class="cap">{_e(cap)}</p></div>')


def _chart_balance(st: Dict[str, Any]) -> str:
    title = "Cumulative balance"
    cum = st["cumulative_balance"]
    if not cum:
        return _no_data(title)
    n = len(cum)
    pts = [(0, 0)] + [(i + 1, v) for i, v in enumerate(cum)]
    lo, hi = min(0, min(cum)), max(0, max(cum))
    if lo == hi:
        lo, hi = -60, 60
    pad = (hi - lo) * 0.08
    step = _time_step(hi - lo + 2 * pad)
    lo_t = math.floor((lo - (pad if lo < 0 else 0)) / step) * step
    hi_t = math.ceil((hi + (pad if hi > 0 else 0)) / step) * step
    lo_t, hi_t = min(lo_t, 0), max(hi_t, 0)
    if hi_t == lo_t:
        hi_t = lo_t + step

    def x(i: float) -> float:
        return ML + PW * i / n

    def y(v: float) -> float:
        return MT + PH * (hi_t - v) / (hi_t - lo_t)

    y0 = y(0)
    ticks = [(v, "0" if v == 0 else fmt_hms(v, signed=True)) for v in range(int(lo_t), int(hi_t) + 1, step)]
    line = " ".join(f"{_f(x(i))},{_f(y(v))}" for i, v in pts)
    area = line + f" {_f(x(n))},{_f(y0)} {_f(x(0))},{_f(y0)}"
    out = [_svg_open("Line chart of cumulative time balance after each report"),
           f'<defs><clipPath id="clip-pos"><rect x="{ML}" y="{MT}" width="{PW}" height="{_f(max(0, y0 - MT))}"/></clipPath>'
           f'<clipPath id="clip-neg"><rect x="{ML}" y="{_f(y0)}" width="{PW}" height="{_f(max(0, MT + PH - y0))}"/>'
           f'</clipPath></defs>',
           _hgrid([t for t in ticks if t[0] != 0], y),
           f'<polygon points="{area}" fill="{BLUE}" fill-opacity="0.2" clip-path="url(#clip-pos)"/>',
           f'<polygon points="{area}" fill="{RED}" fill-opacity="0.2" clip-path="url(#clip-neg)"/>',
           f'<line x1="{ML}" x2="{ML + PW}" y1="{_f(y0)}" y2="{_f(y0)}" stroke="{INK2}" stroke-width="1.25"/>',
           f'<text x="{ML - 8}" y="{_f(y0 + 3.5)}" text-anchor="end" fill="{INK2}">0</text>',
           f'<polyline points="{line}" fill="none" stroke="{INK}" stroke-width="2" stroke-linejoin="round" '
           f'stroke-linecap="round"/>']
    if hi_t > 0:
        out.append(f'<text x="{ML + 6}" y="{MT + 13}" fill="{INK2}" paint-order="stroke" stroke="#ffffff" stroke-width="3">Ahead of target</text>')
    if lo_t < 0:
        out.append(f'<text x="{ML + 6}" y="{MT + PH - 6}" fill="{INK2}" paint-order="stroke" stroke="#ffffff" stroke-width="3">Behind target</text>')
    show_markers = n <= 40
    for i, v in pts[1:]:
        tip = f"After report #{i}: {_balance(v)}"
        mk = (f'<circle cx="{_f(x(i))}" cy="{_f(y(v))}" r="3.5" fill="{INK}" stroke="#ffffff" stroke-width="1.5"/>'
              if show_markers else "")
        out.append(f'<g><title>{_e(tip)}</title>{mk}'
                   f'<circle cx="{_f(x(i))}" cy="{_f(y(v))}" r="9" fill="transparent"/></g>')
    step_i = _index_step(n)
    for i in range(0, n + 1):
        if i % step_i == 0 or (i == n and n % step_i > step_i / 2):
            out.append(f'<text x="{_f(x(i))}" y="{MT + PH + 16}" text-anchor="middle" fill="{INK2}">{i}</text>')
    out.append(f'<text x="{ML + PW / 2}" y="{H - 4}" text-anchor="middle" fill="{INK2}">Reports finished</text>')
    out.append("</svg>")
    legend = ('<div class="legend"><span><i class="sw ahead"></i>Ahead (time saved)</span>'
              '<span><i class="sw behind"></i>Behind (time lost)</span>'
              f'<span>Final: <strong>{_e(_balance(cum[-1]))}</strong></span></div>')
    cap = "Running sum of (target − active) over finished reports."
    return (f'<div class="chart"><h3>{_e(title)}</h3>{legend}{"".join(out)}'
            f'<p class="cap">{_e(cap)}</p></div>')


def _chart_histogram(st: Dict[str, Any]) -> str:
    title = "Distribution of report durations"
    rows = st["report_rows"]
    if not rows:
        return _no_data(title, "No reports to plot.")
    vals = [float(r["active_s"]) for r in rows]
    targets = sorted({int(r["target_s"]) for r in rows})
    lo, hi = min(vals + targets), max(vals + targets)
    span = hi - lo
    width = 60
    for w in (60, 120, 180, 300, 600, 900, 1800, 3600, 7200):
        width = w
        if span / w <= 24:
            break
    start = math.floor(lo / width) * width
    nb = max(1, int(math.floor(hi / width) * width + width - start) // width)
    counts = [0] * nb
    for v in vals:
        counts[min(nb - 1, max(0, int((v - start) // width)))] += 1
    cmax = max(counts)
    cstep = _count_step(cmax, 5)
    ctop = max(cstep, int(math.ceil(cmax * 1.1 / cstep)) * cstep)
    end = start + nb * width

    def x(v: float) -> float:
        return ML + PW * (v - start) / (end - start)

    def y(c: float) -> float:
        return MT + PH * (1.0 - c / ctop)

    base = MT + PH
    out = [_svg_open("Histogram of report durations with the target marked"),
           _hgrid([(c, str(c)) for c in range(0, ctop + 1, cstep)], y)]
    bandw = PW / nb
    gap = min(2.0, bandw * 0.2)
    for k, c in enumerate(counts):
        a, b = start + k * width, start + (k + 1) * width
        tip = f"{fmt_hms(a)}–{fmt_hms(b)}: {c} report{'s' if c != 1 else ''}"
        bar = (f'<path d="{_bar_path(x(a) + gap / 2, y(c), bandw - gap, base)}" fill="{BLUE}"/>' if c else "")
        out.append(f'<g><title>{_e(tip)}</title><rect x="{_f(x(a))}" y="{MT}" width="{_f(bandw)}" '
                   f'height="{PH}" fill="transparent"/>{bar}</g>')
    out.append(f'<line x1="{ML}" x2="{ML + PW}" y1="{base}" y2="{base}" stroke="{INK2}" stroke-width="1"/>')
    for j, t in enumerate(targets):
        tx = x(t)
        out.append(f'<line x1="{_f(tx)}" x2="{_f(tx)}" y1="{MT}" y2="{base}" stroke="#ffffff" stroke-width="4" opacity="0.8"/>')
        out.append(f'<line x1="{_f(tx)}" x2="{_f(tx)}" y1="{MT}" y2="{base}" stroke="{INK}" stroke-width="2" '
                   f'stroke-dasharray="6 4"/>')
        # Spread out the labels. When there are several targets, the lowest one's label goes on its left.
        anchor = "end" if (len(targets) > 1 and j == 0) else "start"
        if anchor == "start" and tx > ML + PW - 90:
            anchor = "end"
        elif anchor == "end" and tx < ML + 90:
            anchor = "start"
        dx = -5 if anchor == "end" else 5
        out.append(f'<text x="{_f(tx + dx)}" y="{MT + 12 + 14 * j}" text-anchor="{anchor}" fill="{INK}" '
                   f'font-weight="600" paint-order="stroke" stroke="#ffffff" stroke-width="3">'
                   f'Target {_e(fmt_hms(t))}</text>')
    lstep = max(1, int(math.ceil((nb + 1) / 10.0)))
    for k in range(0, nb + 1, lstep):
        v = start + k * width
        out.append(f'<text x="{_f(x(v))}" y="{MT + PH + 16}" text-anchor="middle" fill="{INK2}">{_e(fmt_hms(v))}</text>')
    out.append(f'<text x="{ML + PW / 2}" y="{H - 4}" text-anchor="middle" fill="{INK2}">'
               f'Active time per report ({_e(fmt_hms(width))} bins)</text>')
    out.append(f'<text transform="translate(14 {MT + PH / 2}) rotate(-90)" text-anchor="middle" '
               f'fill="{INK2}">Reports</text>')
    out.append("</svg>")
    cap = f"{len(vals)} report{'s' if len(vals) != 1 else ''}; bins include their lower edge."
    return f'<div class="chart"><h3>{_e(title)}</h3>{"".join(out)}<p class="cap">{_e(cap)}</p></div>'
