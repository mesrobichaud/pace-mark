/* PaceMark: browser UI.
 *
 * The server computes every derived value, and every POST returns the full state. Between events,
 * the page works out live values from the snapshot's *_ms anchors and the wall clock, never by
 * counting ticks (NFR-1). The page queues events in localStorage first and POSTs them in order
 * (FR-17, NFR-3). It applies queued events to its own copy of the state straight away, so Finish
 * and Pause respond at once even while the server is unreachable (NFR-5).
 */
'use strict';

(() => {
  // ------------------------------------------------------------------ constants and helpers
  const LS_QUEUE = 'gpt.queue';
  const LS_ALIVE = 'gpt.alive';
  const LS_STATE = 'gpt.state';
  const LS_LABEL = 'gpt.labelDraft';
  const LS_BREAK = 'gpt.breakDraft';
  const LS_OVERHEAD = 'gpt.overheadDraft';
  const LS_BREAK_CHECK = 'gpt.breakCheck';
  const LS_THEME = 'pm.theme'; // also read by the inline script in index.html <head>
  // Timer ring of blocks in a 120-unit viewBox: block centres sit on r = 52, each 6.5 units deep.
  const RING_R = 52;
  const RING_DEPTH = 6.5;
  // Seconds per block: the smallest step that keeps the ring at 100 blocks or fewer
  // (a 15:00 target gives 75 blocks of 12 s).
  const BLOCK_STEPS = [6, 12, 18, 24, 36, 72, 144, 288];
  const MAX_BLOCKS = 100;
  const MINUS = '−';
  const SLEEP_JUMP_MS = 5 * 60 * 1000;
  const HEARTBEAT_MS = 5000;
  const RETRY_MS = 3000;
  const POLL_MS = 20000;
  const IDLE_POLL_MS = 5000;
  const FINISH_GUARD_MS = 350;

  const $ = (id) => document.getElementById(id);

  function lsGet(key, fallback) {
    try {
      const v = localStorage.getItem(key);
      return v == null ? fallback : JSON.parse(v);
    } catch (e) {
      return fallback;
    }
  }
  function lsSet(key, value) {
    try {
      localStorage.setItem(key, JSON.stringify(value));
      return true;
    } catch (e) {
      return false;
    }
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => (
      { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  const p2 = (n) => String(n).padStart(2, '0');

  /** Format seconds as mm:ss or h:mm:ss, ignoring the sign. Use `floor` for running clocks. */
  function hms(sec, floor) {
    let s = Math.abs(Number(sec) || 0);
    s = floor ? Math.floor(s + 1e-6) : Math.round(s);
    const h = Math.floor(s / 3600);
    const m = Math.floor((s % 3600) / 60);
    const x = s % 60;
    return h ? `${h}:${p2(m)}:${p2(x)}` : `${p2(m)}:${p2(x)}`;
  }
  function hmsSigned(sec, floor) {
    const body = hms(sec, floor);
    if (body === '00:00') return body;
    return (sec < 0 ? MINUS : '+') + body;
  }
  function pctSigned(p) {
    const v = Math.abs(p) < 0.05 ? 0 : p;
    return (v > 0 ? '+' : v < 0 ? MINUS : '') + Math.abs(v).toFixed(1) + '\u00a0%'; // a non-breaking space, so "28.4" and "%" never wrap onto separate lines
  }
  function clock(ms) {
    return new Date(ms).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }
  function clockWithDay(ms) {
    const d = new Date(ms);
    const today = new Date(now());
    const t = clock(ms);
    if (d.toDateString() === today.toDateString()) return t;
    return d.toLocaleDateString([], { weekday: 'short' }) + ' ' + t;
  }
  function dateOf(iso) {
    const ms = Date.parse(iso);
    return Number.isFinite(ms) ? new Date(ms).toLocaleDateString([], { year: 'numeric', month: 'short', day: 'numeric' }) : '';
  }
  /** Format epoch ms as ISO 8601 with the local offset and no "Z", which Python 3.8 fromisoformat accepts. */
  function isoLocal(ms) {
    const d = new Date(Math.floor(ms));
    const off = -d.getTimezoneOffset();
    const ao = Math.abs(off);
    return `${d.getFullYear()}-${p2(d.getMonth() + 1)}-${p2(d.getDate())}T${p2(d.getHours())}:` +
      `${p2(d.getMinutes())}:${p2(d.getSeconds())}.${String(d.getMilliseconds()).padStart(3, '0')}` +
      `${off >= 0 ? '+' : '-'}${p2(Math.floor(ao / 60))}:${p2(ao % 60)}`;
  }
  /** Parse "15", "15:00" or "1:05:00" into seconds, or NaN. */
  function parseDuration(text) {
    const t = String(text || '').trim();
    if (!/^\d{1,4}(:\d{1,2}){0,2}$/.test(t)) return NaN;
    const parts = t.split(':').map(Number);
    if (parts.length === 1) return parts[0] * 60;
    if (parts.slice(1).some((v) => v >= 60)) return NaN;
    if (parts.length === 2) return parts[0] * 60 + parts[1];
    return parts[0] * 3600 + parts[1] * 60 + parts[2];
  }
  function iround(x) {
    return x >= 0 ? Math.floor(x + 0.5) : -Math.floor(-x + 0.5);
  }
  function uuid() {
    try {
      if (window.crypto && crypto.randomUUID) return crypto.randomUUID();
    } catch (e) { /* fall through */ }
    const b = new Uint8Array(16);
    try {
      crypto.getRandomValues(b);
    } catch (e) {
      for (let i = 0; i < 16; i++) b[i] = (Math.random() * 256) | 0;
    }
    b[6] = (b[6] & 0x0f) | 0x40;
    b[8] = (b[8] & 0x3f) | 0x80;
    const h = Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('');
    return `${h.slice(0, 8)}-${h.slice(8, 12)}-${h.slice(12, 16)}-${h.slice(16, 20)}-${h.slice(20)}`;
  }
  const clone = (o) => (typeof structuredClone === 'function' ? structuredClone(o) : JSON.parse(JSON.stringify(o)));
  const fileUrl = (id, table, download) =>
    `/api/file?assignment_id=${encodeURIComponent(id)}&table=${table}${download ? '&download=1' : ''}`;
  const cap = (s) => (s ? s.charAt(0).toUpperCase() + s.slice(1) : '');

  // ------------------------------------------------------------------ checkpoints: parts of a report (#22), as in the engine
  const MAX_CHECKPOINTS = 20;
  /** Expected seconds per checkpoint: its own time, or an even share of what the given times leave of the target. */
  function cpTimes(plan, T) {
    if (!plan || !plan.length) return [];
    let given = 0;
    let blank = 0;
    for (const cp of plan) {
      if (cp.target_s == null) blank += 1;
      else given += cp.target_s;
    }
    const share = blank ? Math.max(0, T - given) / blank : 0;
    return plan.map((cp) => (cp.target_s == null ? share : cp.target_s));
  }
  /** Where each checkpoint should end on the report's clock: running sums of cpTimes. */
  function cpEnds(plan, T) {
    let s = 0;
    return cpTimes(plan, T).map((x) => (s += x));
  }
  const hasParts = (c) => !!c && (c.plan || []).length >= 2;
  // As the store's has_checkpoints: it then writes the checkpoints CSV.
  const hasCheckpointData = (a) => (a.checkpoints || []).length > 0 || a.reports.some((r) => (r.plan || []).length > 0);
  const copyPlan = (plan) => (plan || []).map((cp) => (typeof cp === 'string' ? { name: cp, target_s: null }
    : { name: cp.name, target_s: cp.target_s == null ? null : cp.target_s }));
  /** "1:20 ahead", "0:40 behind" or "on time", for a checkpoint reached `d` seconds after its expected end. */
  function aheadText(d) {
    const r = Math.round(d);
    return r < 0 ? `${hms(-r)} ahead` : r > 0 ? `${hms(r)} behind` : 'on time';
  }
  /** Read the checkpoints field: one part per line, "name" or "name mm:ss". Returns { list } or { error }. */
  function parseCheckpoints(text, T) {
    const list = [];
    for (const raw of String(text || '').split('\n')) {
      const line = raw.trim();
      if (!line) continue;
      const m = line.match(/^(.*\S)\s+(\d{1,4}(?::\d{1,2}){1,2})$/);
      const t = m ? parseDuration(m[2]) : NaN;
      list.push(Number.isFinite(t) ? { name: m[1].slice(0, 60).trim(), target_s: t }
        : { name: line.slice(0, 60).trim(), target_s: null });
    }
    if (list.length === 1) return { error: 'Give at least two checkpoints, or none.' };
    if (list.length > MAX_CHECKPOINTS) return { error: `At most ${MAX_CHECKPOINTS} checkpoints.` };
    const given = list.reduce((s, cp) => s + (cp.target_s || 0), 0);
    if (T > 0 && given > T) return { error: `Checkpoint times add up to ${hms(given)}, more than the target ${hms(T)}.` };
    return { list };
  }
  const checkpointsText = (plan) => (plan || []).map((cp) => (cp.target_s == null ? cp.name : `${cp.name} ${hms(cp.target_s)}`)).join('\n');

  // ------------------------------------------------------------------ clock, corrected for server skew
  let offset = 0; // server clock minus local clock, ms
  const now = () => Date.now() + offset;

  // ------------------------------------------------------------------ app state
  let server = null;     // last full state from the server
  let view = null;       // server.active with queued events applied optimistically
  let queue = lsGet(LS_QUEUE, []);
  if (!Array.isArray(queue)) queue = [];
  let screen = 'tracker';
  let online = true;
  let stateSeq = 0;
  let flushing = false;
  let retryTimer = null;
  let gapPending = null;
  let lastTick = Date.now();
  let lastBeat = 0;
  let lastFinishAt = 0;
  let lastPartAt = 0;
  let editingIdx = null;
  let cue = { key: null, armed: false };

  const settings = () => (server && server.settings) || {};
  const setting = (k, dflt) => (settings()[k] == null ? dflt : settings()[k]);

  function saveQueue() {
    lsSet(LS_QUEUE, queue);
  }

  // ------------------------------------------------------------------ live values (§5)
  function liveOf(a, t) {
    const c = a.current;
    const tcur = c.active_s_at_mark + (c.mark_ms != null ? Math.max(0, (t - c.mark_ms) / 1000) : 0);
    // The open session's wall time leaves out breaks removed without marking time.
    const openWall = a.open_session
      ? Math.max(0, (t - a.open_session.start_ms) / 1000 - (a.open_session.removed_s || 0)) : 0;
    const wall = a.closed.wall_s + openWall;
    const breakCur = a.open_break ? Math.max(0, (t - a.open_break.start_ms) / 1000) : 0;
    const brk = a.closed.break_s + breakCur;
    const ohCur = a.open_overhead ? Math.max(0, (t - a.open_overhead.start_ms) / 1000) : 0;
    const ovh = a.closed.overhead_s + ohCur;
    // When r = 0, time after the last report belongs to no report and is not counted. The summary does the same.
    const asideActive = (a.closed.aside_active_s || 0);
    const active = a.closed.active_finished_s + asideActive + (a.in_progress ? tcur : 0);
    const onTask = active + ovh;
    const over = Math.max(0, tcur - a.target_s);
    const balance = a.balance_completed_s + (a.balance_aside_s || 0) - (a.in_progress ? over : 0);
    const remaining = Math.max(0, a.remaining);
    const projLeft = Math.max(0, remaining * a.pace_s - asideActive - (a.in_progress ? tcur : 0));
    const sessWall = a.open_session ? openWall : a.stats.session_wall_closed_s;
    const sessBreak = a.stats.session_break_s + breakCur;
    const sessOverhead = a.stats.session_overhead_s + ohCur;
    return {
      tcur, wall, brk, breakCur, ohCur, ovh, active, onTask, over, balance, projLeft,
      eta: t + projLeft * 1000, sessWall, sessBreak, sessOverhead,
    };
  }

  // ------------------------------------------------------------------ optimistic updates
  function recomputeRemaining(a) {
    a.remaining = a.n_total - a.graded;
    a.open_count = a.n_total - a.graded - (a.aside || []).length;
  }
  const UNTOUCHED_S = 10; // as in the engine: a new report this short, with no label or breaks, is dropped on pick up
  const newCurrent = (index, t, merge, plan) => ({
    index, label: '', started: true, active_s_at_mark: 0, mark_ms: t,
    origin: 'new', picked_active_s: 0, merge_on_undo: merge, untouched_ok: true,
    plan: copyPlan(plan), splits: [], split_ts_ms: [],
  });
  // The report undo reopens: the most recently finished one, removed or not (as the engine's _last_finished).
  function lastFinished(a) {
    const fin = (r) => Date.parse(r.finish_ts);
    const last = a.reports[a.reports.length - 1];
    const gone = (a.discarded || []).reduce((m, r) => (!m || fin(r) > fin(m) ? r : m), null);
    return gone && (!last || fin(gone) > fin(last)) ? gone : last || null;
  }
  /** The current report reached a checkpoint at or after the last finish, so undo takes the checkpoint back first. */
  function lastIsCheckpoint(a) {
    const ts = a.current.split_ts_ms || [];
    if (!ts.length) return false;
    const fin = lastFinished(a);
    return !fin || Math.round(ts[ts.length - 1]) >= Date.parse(fin.finish_ts);
  }
  // As the engine's _next_index: removed ("error") reports don't use up a number.
  function nextIndex(a) {
    const used = a.reports.map((r) => r.report_index);
    return Math.max(0, ...used, ...a.aside.map((x) => x.index)) + 1;
  }
  // A finished report labelled "error" is removed, as in the engine: not graded, and its time counts as a break.
  const isErrorLabel = (label) => String(label || '').trim().toLowerCase() === 'error';
  function moveBreakTime(a, r, sign) {
    a.closed.break_s += sign * r.active_s;
    if (a.stats && r.session_id === a.stats.session_id) a.stats.session_break_s += sign * r.active_s;
  }
  function discardReport(a, r) {
    a.reports.splice(a.reports.indexOf(r), 1);
    (a.discarded = a.discarded || []).push(r);
    a.graded -= 1;
    a.closed.active_finished_s -= r.active_s;
    a.balance_completed_s -= r.target_s - r.active_s;
    moveBreakTime(a, r, 1);
    recomputeRemaining(a);
  }
  // Set-aside list bookkeeping, mirroring the engine's _park and _pick.
  function parkCurrent(a, active) {
    const c = a.current;
    a.aside.push({ index: c.index, label: c.label || '', active_s: active, break_s_within: 0,
      plan: c.plan || [], splits: c.splits || [], split_ts_ms: c.split_ts_ms || [] });
    a.aside.sort((x, y) => x.index - y.index);
    a.closed.aside_active_s = (a.closed.aside_active_s || 0) + active;
    a.balance_aside_s = (a.balance_aside_s || 0) - Math.max(0, active - a.target_s);
  }
  function pickAside(a, entry, t, origin) {
    a.aside = a.aside.filter((x) => x !== entry);
    a.closed.aside_active_s -= entry.active_s;
    a.balance_aside_s += Math.max(0, entry.active_s - a.target_s);
    a.current = {
      index: entry.index, label: entry.label, started: true, active_s_at_mark: entry.active_s, mark_ms: t,
      origin, picked_active_s: entry.active_s, merge_on_undo: false, untouched_ok: true,
      plan: entry.plan || [], splits: entry.splits || [], split_ts_ms: entry.split_ts_ms || [],
    };
  }

  function applyOptimistic(a, ev) {
    if (!a || a.id !== ev.assignment_id || a.status === 'completed') return;
    const t = ev.ts_ms;
    const p = ev.payload || {};
    const tcurAt = () => {
      const c = a.current;
      return c.active_s_at_mark + (c.mark_ms != null ? Math.max(0, (t - c.mark_ms) / 1000) : 0);
    };
    const closeBreak = () => {
      const ob = a.open_break;
      const d = Math.max(0, (t - ob.start_ms) / 1000);
      a.closed.break_s += d;
      a.stats.session_break_s += d;
      const row = a.breaks[a.breaks.length - 1];
      if (row) {
        row.end_ts = isoLocal(t);
        row.duration_s = iround(d);
        if (p.reason) row.reason = p.reason;
        if (p.note) row.note = p.note;
      }
      a.open_break = null;
    };
    const closeOverhead = () => {
      const oo = a.open_overhead;
      const d = Math.max(0, (t - oo.start_ms) / 1000);
      a.closed.overhead_s += d;
      a.stats.session_overhead_s += d;
      const row = a.overhead[a.overhead.length - 1];
      if (row) {
        row.end_ts = isoLocal(t);
        row.duration_s = iround(d);
        if (p.reason) row.reason = p.reason;
        if (p.note) row.note = p.note;
      }
      a.open_overhead = null;
    };
    const endSession = (end) => {
      if (a.status === 'running') a.current.active_s_at_mark = tcurAt();
      if (a.status === 'break') closeBreak();
      if (a.status === 'overhead') closeOverhead();
      const at = end == null ? t : end;
      const w = Math.max(0, (at - a.open_session.start_ms) / 1000 - (a.open_session.removed_s || 0));
      a.closed.wall_s += w;
      a.stats.session_wall_closed_s = w;
      const row = a.sessions.find((s) => s.id === a.open_session.id);
      if (row) {
        row.end_ts = isoLocal(at);
        row.wall_s = iround(w);
      }
      a.open_session = null;
      a.current.mark_ms = null;
      a.status = 'idle';
    };

    if (!a.aside) a.aside = [];
    switch (ev.event_type) {
      case 'SESSION_START':
        if (a.status !== 'idle') return;
        a.status = 'running';
        a.open_session = { id: a.sessions.length + 1, start_ms: t };
        a.sessions.push({ id: a.sessions.length + 1, start_ts: isoLocal(t), end_ts: '', wall_s: null });
        a.stats.session_id = a.open_session.id;
        a.stats.session_break_s = 0;
        a.stats.session_overhead_s = 0;
        a.stats.session = { count: 0, mean_dev_s: null, mad_s: null, mean_dev_pct: null, on_target_rate: null };
        a.current.started = true;
        a.current.mark_ms = t;
        break;
      case 'SESSION_END':
        if (!a.open_session) return;
        endSession();
        break;
      case 'BREAK_START': {
        if (a.status !== 'running') return;
        a.current.active_s_at_mark = tcurAt();
        a.current.mark_ms = null;
        a.status = 'break';
        a.current.untouched_ok = false;
        const idx = a.breaks.length + (a.removed_breaks || []).length + 1; // a removed break keeps its number
        a.open_break = { index: idx, start_ms: t, reason: '', note: '', during_report_index: a.current.index };
        a.closed.break_count += 1;
        a.breaks.push({ break_index: idx, session_id: a.open_session ? a.open_session.id : 0, start_ts: isoLocal(t),
          end_ts: '', duration_s: '', during_report_index: a.current.index, reason: '', note: '', kind: 'break',
          can_mark: !!a.in_progress });
        break;
      }
      case 'BREAK_REMOVED': {
        // As the engine's _break_removed. "none" takes the time out of the session's wall time;
        // "report" counts it as active time on the report the break interrupted.
        const i = a.breaks.findIndex((x) => x.break_index === p.break_index);
        if (i < 0) return;
        const row = a.breaks[i];
        if (row.end_ts === '' || row.end_ts == null) {
          // The open break: end the session when it started. The break has no length, so nothing to close.
          if (p.count_as !== 'none' || a.status !== 'break' || !a.open_break || !a.open_session) return;
          const start = a.open_break.start_ms;
          a.open_break = null;
          a.status = 'idle';
          endSession(start);
        } else {
          const d = Number(row.duration_s) || 0;
          const sameSession = a.stats && row.session_id === a.stats.session_id;
          if (p.count_as === 'none') {
            if (a.open_session && a.open_session.id === row.session_id) {
              a.open_session.removed_s = (a.open_session.removed_s || 0) + d;
            } else {
              const s = a.sessions.find((x) => x.id === row.session_id);
              if (s && s.wall_s != null) s.wall_s -= d;
              a.closed.wall_s -= d;
              if (sameSession) a.stats.session_wall_closed_s -= d;
            }
          } else if (p.count_as === 'report' && row.can_mark) {
            const k = row.during_report_index;
            const entry = a.aside.find((x) => x.index === k);
            const r = a.reports.find((x) => x.report_index === k);
            if (a.current.index === k && a.in_progress) {
              a.current.active_s_at_mark += d;
            } else if (entry) {
              a.balance_aside_s += Math.max(0, entry.active_s - a.target_s) - Math.max(0, entry.active_s + d - a.target_s);
              entry.active_s += d;
              a.closed.aside_active_s += d;
            } else if (r) {
              r.active_s += d;
              r.deviation_s = r.active_s - r.target_s;
              r.deviation_pct = Math.round((10000 * r.deviation_s) / r.target_s) / 100;
              a.closed.active_finished_s += d;
              a.balance_completed_s -= d;
            } else return;
          } else return;
          a.closed.break_s -= d;
          if (sameSession) a.stats.session_break_s -= d;
        }
        a.breaks.splice(i, 1);
        a.closed.break_count -= 1;
        (a.removed_breaks = a.removed_breaks || []).push(Object.assign({}, row, { count_as: p.count_as }));
        break;
      }
      case 'OVERHEAD_START': {
        if (a.status !== 'running') return;
        a.current.active_s_at_mark = tcurAt();
        a.current.mark_ms = null;
        a.status = 'overhead';
        a.current.untouched_ok = false;
        const idx = a.overhead.length + 1;
        a.open_overhead = { index: idx, start_ms: t, reason: '', note: '', during_report_index: a.current.index };
        a.closed.overhead_count += 1;
        a.overhead.push({ break_index: idx, session_id: a.open_session ? a.open_session.id : 0, start_ts: isoLocal(t),
          end_ts: '', duration_s: '', during_report_index: a.current.index, reason: '', note: '', kind: 'overhead' });
        break;
      }
      case 'OVERHEAD_END':
        if (a.status !== 'overhead' || !a.open_overhead) return;
        closeOverhead();
        a.current.mark_ms = t;
        a.status = 'running';
        break;
      case 'BREAK_END':
        if (a.status !== 'break' || !a.open_break) return;
        closeBreak();
        a.current.mark_ms = t;
        a.status = 'running';
        break;
      case 'REPORT_FINISHED': {
        if (a.status !== 'running' || a.remaining <= 0) return;
        const c = a.current;
        const act = iround(tcurAt());
        const label = String(p.label || c.label || '').trim();
        a.reports.push({
          assignment_id: a.id, session_id: a.open_session ? a.open_session.id : 0, report_index: c.index,
          label: label || String(c.index), start_ts: '', finish_ts: isoLocal(t), active_s: act, break_s_within: 0,
          target_s: a.target_s, deviation_s: act - a.target_s,
          deviation_pct: Math.round((10000 * (act - a.target_s)) / a.target_s) / 100,
          plan: c.plan || [], splits: c.splits || [], split_ts_ms: c.split_ts_ms || [],
        });
        a.graded += 1;
        a.closed.active_finished_s += act;
        a.balance_completed_s += a.target_s - act;
        if (isErrorLabel(label)) discardReport(a, a.reports[a.reports.length - 1]);
        if (a.n_total - a.graded - a.aside.length >= 1) a.current = newCurrent(nextIndex(a), t, true, a.checkpoints);
        else if (a.aside.length) pickAside(a, a.aside[0], t, 'auto'); // no new report left
        else a.current = newCurrent(c.index + 1, t, true, a.checkpoints);
        recomputeRemaining(a);
        break;
      }
      case 'REPORT_UNDONE': {
        // Reopen the most recently finished report, including one removed by the "error" label.
        const last = lastFinished(a);
        if (!last) return;
        if (lastIsCheckpoint(a)) return; // the engine wants CHECKPOINT_UNDONE first
        const wasGone = (a.discarded || []).includes(last);
        const c = a.current;
        const cps = { plan: last.plan || [], splits: (last.splits || []).slice(), split_ts_ms: (last.split_ts_ms || []).slice() };
        const lastLabel = wasGone || last.label === String(last.report_index) ? '' : last.label;
        const running = c.mark_ms != null;
        if (c.merge_on_undo) {
          a.current = {
            index: last.report_index, label: lastLabel || c.label, started: true,
            active_s_at_mark: last.active_s + tcurAt(), mark_ms: running ? t : null,
            origin: 'new', picked_active_s: 0, merge_on_undo: true, untouched_ok: false, ...cps,
          };
        } else {
          // The current report goes (back) to the set-aside list; after an automatic pick up, the time since
          // then still belongs to the undone report.
          let tc = tcurAt();
          let extra = 0;
          if (c.origin === 'auto') {
            extra = tc - c.picked_active_s;
            tc = c.picked_active_s;
          }
          parkCurrent(a, tc);
          a.current = {
            index: last.report_index, label: lastLabel, started: true, active_s_at_mark: last.active_s + extra,
            mark_ms: running ? t : null, origin: 'new', picked_active_s: 0, merge_on_undo: true, untouched_ok: false,
            ...cps,
          };
        }
        if (wasGone) {
          a.discarded.splice(a.discarded.indexOf(last), 1);
          moveBreakTime(a, last, -1);
        } else {
          a.reports.pop();
          a.graded -= 1;
          a.closed.active_finished_s -= last.active_s;
          a.balance_completed_s -= last.target_s - last.active_s;
        }
        recomputeRemaining(a);
        break;
      }
      case 'REPORT_SET_ASIDE': {
        if (a.status !== 'running' || a.n_total - a.graded - a.aside.length < 2) return;
        parkCurrent(a, tcurAt());
        a.current = newCurrent(nextIndex(a), t, false, a.checkpoints);
        recomputeRemaining(a);
        break;
      }
      case 'CHECKPOINT_REACHED': {
        const c = a.current;
        const n = (c.plan || []).length;
        const k = (c.splits || []).length + 1;
        if (a.status !== 'running' || !a.in_progress || n < 2 || k >= n) return;
        if (p.report_index != null && p.report_index !== c.index) return;
        if (p.checkpoint != null && p.checkpoint !== k) return;
        c.splits = (c.splits || []).concat([tcurAt()]);
        c.split_ts_ms = (c.split_ts_ms || []).concat([Math.floor(t)]);
        break;
      }
      case 'CHECKPOINT_UNDONE': {
        const c = a.current;
        if (!(c.splits || []).length) return;
        c.splits = c.splits.slice(0, -1);
        c.split_ts_ms = (c.split_ts_ms || []).slice(0, -1);
        break;
      }
      case 'REPORT_PICKED_UP': {
        if (a.status !== 'running') return;
        const entry = a.aside.find((x) => x.index === p.report_index);
        if (!entry) return;
        const c = a.current;
        const tc = tcurAt();
        const untouched = c.origin === 'new' && !c.label && tc < UNTOUCHED_S && c.untouched_ok && !(c.splits || []).length;
        if (!untouched) parkCurrent(a, tc);
        pickAside(a, entry, t, 'picked');
        if (untouched) {
          a.current.active_s_at_mark += tc;
          a.current.picked_active_s += tc;
        }
        recomputeRemaining(a);
        break;
      }
      case 'REPORT_TIME_ADJUSTED': {
        // As the engine: removed time counts as break time; added time is kept apart, as it is not in the wall-clock time.
        if ((a.status !== 'running' && a.status !== 'break') || !a.in_progress || p.report_index !== a.current.index) return;
        const v = Number(p.elapsed_s);
        if (!Number.isInteger(v) || v < 0) return;
        const c = a.current;
        const old = tcurAt();
        if (old > v) {
          a.closed.break_s += old - v;
          a.stats.session_break_s += old - v;
        } else {
          a.closed.added_s = (a.closed.added_s || 0) + (v - old);
        }
        c.active_s_at_mark = v;
        if (c.mark_ms != null) c.mark_ms = t;
        c.picked_active_s = Math.min(c.picked_active_s, v);
        c.untouched_ok = false;
        (a.adjustments = a.adjustments || []).push({
          ts: isoLocal(t), report_index: c.index, session_id: a.open_session ? a.open_session.id : 0,
          old_s: iround(old), new_s: v, change_s: v - iround(old),
        });
        break;
      }
      case 'REPORT_EXCLUDED': // The exclude feature was removed; the event is kept so old events logs still load.
        break;
      case 'REPORT_LABELED': {
        const label = String(p.label || '').trim();
        if (p.report_index === 'current' || p.report_index == null) {
          a.current.label = label;
        } else {
          const r = a.reports.find((x) => x.report_index === p.report_index);
          if (r) r.label = label || String(r.report_index);
          if (r && isErrorLabel(label)) discardReport(a, r);
        }
        break;
      }
      case 'PARAM_CHANGED':
        for (const k of ['n_total', 'target_s', 'name', 'course']) if (k in p) a[k] = p[k];
        if ('checkpoints' in p) {
          // Reports that have reached a checkpoint keep the checkpoints they were timed with.
          a.checkpoints = copyPlan(p.checkpoints);
          for (const x of [a.current].concat(a.aside)) if (!(x.splits || []).length) x.plan = copyPlan(a.checkpoints);
        }
        recomputeRemaining(a);
        break;
      case 'ASSIGNMENT_COMPLETED':
        if (a.open_session) endSession();
        if (p.set_n_to_graded && a.graded >= 1) a.n_total = a.graded;
        recomputeRemaining(a);
        a.status = 'completed';
        a.completed_ts = isoLocal(t);
        break;
      default:
        return; // GAP_CLASSIFIED and the rest wait for the server
    }
    a.in_progress = a.remaining > 0 && a.current.started;
    a.last_event = { event_id: null, event_type: ev.event_type, timestamp: isoLocal(t), ts_ms: t };
  }

  /** Fill fields that a snapshot cached by an older version lacks. */
  function normalize(a) {
    if (!a) return a;
    if (!a.overhead) a.overhead = [];
    if (!a.removed_breaks) a.removed_breaks = [];
    if (a.open_overhead === undefined) a.open_overhead = null;
    if (a.closed.overhead_s == null) a.closed.overhead_s = 0;
    if (a.closed.overhead_count == null) a.closed.overhead_count = 0;
    if (a.stats.session_overhead_s == null) a.stats.session_overhead_s = 0;
    if (!a.checkpoints) a.checkpoints = [];
    for (const x of [a.current].concat(a.aside || [], a.reports, a.discarded || [])) {
      if (!x.plan) x.plan = [];
      if (!x.splits) x.splits = [];
      if (!x.split_ts_ms) x.split_ts_ms = [];
    }
    return a;
  }

  function recomputeView() {
    view = server && server.active ? normalize(clone(server.active)) : null;
    for (const ev of queue) applyOptimistic(view, ev);
    if (!view && screen === 'tracker') screen = 'list';
    render();
  }

  // ------------------------------------------------------------------ server communication
  function acceptState(body, t0, t1) {
    if (!body || !body.settings) return;
    if (typeof body.server_time_ms === 'number') offset = body.server_time_ms - (t0 + t1) / 2;
    server = body;
    stateSeq += 1;
    lsSet(LS_STATE, { state: body, offset });
    recomputeView();
  }

  /** POST JSON and accept the returned state. With `defer`, the caller calls r.accept() instead. */
  async function apiPost(path, body, defer) {
    const t0 = Date.now();
    const res = await fetch(path, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}),
    });
    const json = await res.json().catch(() => ({}));
    const t1 = Date.now();
    setOnline(true);
    const accept = () => { if (res.ok) acceptState(json, t0, t1); };
    if (!defer) accept();
    return { ok: res.ok, status: res.status, body: json, accept };
  }

  /** POST for calls that aren't events. Shows errors in a toast and returns the result or null. */
  async function apiCall(path, body, okMsg) {
    try {
      const r = await apiPost(path, body);
      if (!r.ok) {
        toast(r.body.error || `Request failed (${r.status})`, 'error');
        return null;
      }
      if (okMsg) toast(okMsg);
      return r;
    } catch (e) {
      setOnline(false);
      toast('Server not reachable', 'error');
      scheduleRetry();
      return null;
    }
  }

  async function refreshState() {
    const seq = stateSeq;
    const t0 = Date.now();
    try {
      const res = await fetch('/api/state', { cache: 'no-store' });
      const body = await res.json();
      setOnline(true);
      if (res.ok && seq === stateSeq && !flushing) acceptState(body, t0, Date.now());
      return true;
    } catch (e) {
      setOnline(false);
      scheduleRetry();
      return false;
    }
  }

  function scheduleRetry() {
    if (retryTimer) return;
    retryTimer = setTimeout(() => {
      retryTimer = null;
      if (queue.length) flush();
      else refreshState();
    }, RETRY_MS);
  }

  async function flush() {
    if (flushing) return;
    flushing = true;
    try {
      while (queue.length) {
        const ev = queue[0];
        let r;
        try {
          r = await apiPost('/api/event', ev, true);
        } catch (e) {
          setOnline(false);
          scheduleRetry();
          return;
        }
        // Dequeue before accepting the state, so the acknowledged event is not replayed optimistically on top of it.
        if (queue[0] === ev) queue.shift();
        saveQueue();
        r.accept();
        if (!r.ok) {
          toast(r.body.error || `Event rejected (${r.status})`, 'error');
          if (r.status >= 500) {
            flushing = false;
            await refreshState();
            flushing = true;
          } else {
            recomputeView();
          }
        }
      }
    } finally {
      flushing = false;
      renderBanner();
    }
  }

  /** Queue an event at `ts` (epoch ms), or now. A past `ts` must not be before the last event. */
  function sendEvent(type, payload, ts) {
    if (!view) return null;
    const ev = { assignment_id: view.id, event_type: type, payload: payload || {}, ts_ms: ts == null ? now() : ts, uid: uuid() };
    queue.push(ev);
    saveQueue();
    applyOptimistic(view, ev);
    render();
    flush();
    return ev;
  }

  function setOnline(flag) {
    if (online === flag) return;
    online = flag;
    renderBanner();
  }

  function renderBanner() {
    const b = $('offline-banner');
    if (online) {
      b.hidden = true;
      return;
    }
    const n = queue.length;
    b.innerHTML = n
      ? `Server not reachable: ${n} event${n === 1 ? '' : 's'} queued locally. Start <code>python3 grader.py</code> again; retrying every few seconds.`
      : 'Server not reachable. Start <code>python3 grader.py</code> again; retrying every few seconds.';
    b.hidden = false;
  }

  // ------------------------------------------------------------------ toasts
  function toast(msg, kind, ms) {
    const el = document.createElement('div');
    el.className = 'toast' + (kind === 'error' ? ' toast-error' : '');
    el.setAttribute('role', kind === 'error' ? 'alert' : 'status');
    el.textContent = msg;
    const box = $('toasts');
    box.appendChild(el);
    while (box.children.length > 4) box.firstChild.remove();
    setTimeout(() => el.remove(), ms || (kind === 'error' ? 6000 : 2600));
  }

  // ------------------------------------------------------------------ actions
  const canFinish = (a) => !!a && a.status === 'running' && a.remaining > 0;

  function doStart() {
    if (view && view.status === 'idle') sendEvent('SESSION_START');
  }
  function doFinish() {
    const a = view;
    if (!canFinish(a)) {
      if (a && a.status === 'break') toast('Finish is disabled during a break. Resume first (Space).');
      if (a && a.status === 'overhead') toast('Finish is disabled during overhead. End it first (O).');
      return;
    }
    const t = Date.now();
    if (t - lastFinishAt < FINISH_GUARD_MS) return; // guard against an accidental double press
    lastFinishAt = t;
    const input = $('label-input');
    const label = input.value.trim();
    const idx = a.current.index;
    // an unsaved draft still applies, including a saved label that was cleared but not confirmed
    if (!label && a.current.label) sendEvent('REPORT_LABELED', { report_index: 'current', label: '' });
    sendEvent('REPORT_FINISHED', label ? { label } : {});
    input.value = '';
    lsSet(LS_LABEL, null);
    const r = view.reports[view.reports.length - 1];
    if (isErrorLabel(label)) {
      toast(`Removed #${idx}: labelled "error", so it is not graded and its time counts as a break. Undo brings it back.`, null, 5000);
      return;
    }
    toast(`Finished #${idx}` + (r && r.report_index === idx ? ` in ${hms(r.active_s)}` : '')
      + (view.current.origin === 'auto' ? `. No new reports left: continuing set-aside #${view.current.index}.` : ''), null, 3000);
  }
  function doPauseToggle() {
    const a = view;
    if (!a) return;
    if (a.status === 'overhead') {
      toast('End overhead before taking a break (O).');
      return;
    }
    if (a.status === 'running') {
      lsSet(LS_BREAK, null);
      sendEvent('BREAK_START');
    } else if (a.status === 'break') {
      endBreak();
    }
  }
  /** End the break at `ts` (epoch ms), or now, with the reason and note picked in the break panel. */
  function endBreak(ts) {
    const d = breakDraft();
    const payload = {};
    if (d.reason) payload.reason = d.reason;
    const note = draftNote(d);
    if (note) payload.note = note;
    sendEvent('BREAK_END', payload, ts);
    lsSet(LS_BREAK, null);
  }
  function doOverheadToggle() {
    const a = view;
    if (!a) return;
    if (a.status === 'running') {
      lsSet(LS_OVERHEAD, null);
      sendEvent('OVERHEAD_START');
    } else if (a.status === 'overhead') {
      const d = overheadDraft();
      const payload = {};
      if (d.reason) payload.reason = d.reason;
      const note = draftNote(d);
      if (note) payload.note = note;
      sendEvent('OVERHEAD_END', payload);
      lsSet(LS_OVERHEAD, null);
    } else if (a.status === 'break') {
      toast('Resume from the break before starting overhead (Space).');
    }
  }
  // Keep a typed but unsaved label with the report it belongs to before switching away from it.
  function saveLabelDraft() {
    const input = $('label-input');
    const label = input.value.trim();
    if (label && label !== view.current.label) sendEvent('REPORT_LABELED', { report_index: 'current', label });
    input.value = '';
    lsSet(LS_LABEL, null);
  }
  function doSetAside() {
    const a = view;
    if (!a || a.status !== 'running') {
      toast('Set aside is available while timing.');
      return;
    }
    if (a.open_count < 2) {
      toast('No other report left to start. Finish this one or pick up a set-aside report.');
      return;
    }
    const idx = a.current.index;
    saveLabelDraft();
    sendEvent('REPORT_SET_ASIDE');
    toast(`Set aside #${idx}. Now on #${view.current.index}.`);
  }
  function doPickUp(idx) {
    const a = view;
    if (!a || a.status !== 'running') {
      toast('Pick up is available while timing. Resume or start a session first.');
      return;
    }
    const prev = a.current.index;
    saveLabelDraft();
    sendEvent('REPORT_PICKED_UP', { report_index: idx });
    const parked = view.aside.some((x) => x.index === prev);
    toast(`Picked up #${idx}` + (parked ? `. #${prev} is set aside.` : '.'));
  }

  // A report with checkpoints moves to its next part with C or Next part; Finish ends the last part.
  const canNextPart = (a) => canFinish(a) && hasParts(a.current) && a.current.splits.length < a.current.plan.length - 1;
  function doNextPart() {
    const a = view;
    if (!a || !hasParts(a.current) || a.status === 'completed') return;
    if (!canFinish(a)) {
      if (a.status === 'break') toast('Next part is disabled during a break. Resume first (Space).');
      if (a.status === 'overhead') toast('Next part is disabled during overhead. End it first (O).');
      return;
    }
    const c = a.current;
    const k = c.splits.length + 1;
    if (k >= c.plan.length) {
      toast(`${c.plan[k - 1].name} is the last part. Finish (Enter) records it.`);
      return;
    }
    const t = Date.now();
    if (t - lastPartAt < FINISH_GUARD_MS) return; // guard against an accidental double press
    lastPartAt = t;
    sendEvent('CHECKPOINT_REACHED', { report_index: c.index, checkpoint: k });
    const cur = view.current;
    if (cur.splits.length !== k) return;
    const end = cpEnds(cur.plan, view.target_s)[k - 1];
    toast(`${cur.plan[k - 1].name} done, ${aheadText(cur.splits[k - 1] - end)}. Now ${cur.plan[k].name}.`);
  }

  function doUndo() {
    const a = view;
    if (!a || a.status === 'completed') return;
    if (lastIsCheckpoint(a)) {
      const name = a.current.plan[a.current.splits.length - 1].name;
      sendEvent('CHECKPOINT_UNDONE');
      toast(`Undid the end of ${name}. Back on ${name}.`);
      return;
    }
    if (!(a.reports.length || (a.discarded || []).length)) return;
    sendEvent('REPORT_UNDONE');
    toast(`Undid report #${view.current.index}`);
  }
  function doEndSession() {
    if (view && view.open_session) {
      sendEvent('SESSION_END');
      toast('Session ended. Timing resumes with Start session.');
    }
  }

  // ------------------------------------------------------------------ correcting the current report's elapsed time
  // Clicking the timer swaps it for a text field. Enter saves a REPORT_TIME_ADJUSTED event; Esc or leaving the field
  // cancels. The timer keeps running while the field is open.
  let timeEdit = null; // { index, text } while the field is open
  const canEditTime = (a) => !!a && (a.status === 'running' || a.status === 'break') && !!a.in_progress;
  const mss = (sec) => {
    const s = Math.max(0, Math.floor(sec + 1e-6));
    return `${Math.floor(s / 60)}:${p2(s % 60)}`;
  };

  // Past "mm:ss" the field uses a smaller size, as the timer does, so the text stays inside the ring.
  function fitTimeEdit() {
    const inp = $('cur-timer-edit');
    inp.classList.toggle('edit-long', inp.value.length > 5);
  }

  function openTimeEdit(fromMini) {
    const a = view;
    if (!canEditTime(a) || screen !== 'tracker') return;
    const inp = $('cur-timer-edit');
    if (!timeEdit) {
      timeEdit = { index: a.current.index, text: mss(liveOf(a, now()).tcur) };
      inp.value = timeEdit.text;
      inp.removeAttribute('aria-invalid');
      fitTimeEdit();
    }
    renderTracker();
    if (fromMini === true) {
      // The field is on the card; bring the card into view first.
      $('cur-ring').scrollIntoView({ block: 'center' });
      inp.focus({ preventScroll: true });
    } else {
      inp.focus();
    }
    inp.select();
  }
  function closeTimeEdit() {
    if (!timeEdit) return;
    timeEdit = null;
    const inp = $('cur-timer-edit');
    if (document.activeElement === inp) inp.blur();
    if (view && screen === 'tracker') renderTracker();
  }
  function saveTimeEdit() {
    const ed = timeEdit;
    if (!ed) return;
    const inp = $('cur-timer-edit');
    const text = inp.value.trim();
    const secs = text === ed.text ? null : parseDuration(text); // null: unchanged
    if (secs !== null && !Number.isFinite(secs)) {
      inp.setAttribute('aria-invalid', 'true');
      toast('Enter the elapsed time as m:ss, for example 7:30.', 'error');
      return;
    }
    const a = view;
    closeTimeEdit();
    if (secs === null) return;
    if (!canEditTime(a) || a.current.index !== ed.index) {
      toast('The elapsed time can be corrected only while a report is timed or paused.');
      return;
    }
    const before = liveOf(a, now()).tcur;
    sendEvent('REPORT_TIME_ADJUSTED', { report_index: ed.index, elapsed_s: secs });
    const d = secs - before;
    toast(`Report #${ed.index} set to ${hms(secs)}`
      + (d <= -1 ? `: ${hms(-d)} removed, counted as break time.` : d >= 1 ? `: ${hms(d)} added.` : '.'), null, 4000);
  }

  // ------------------------------------------------------------------ break and overhead drafts, with the reason picked while open
  const SEG = {
    break: { ls: LS_BREAK, open: 'open_break' },
    overhead: { ls: LS_OVERHEAD, open: 'open_overhead' },
  };
  function segKey(kind) {
    const o = view && view[SEG[kind].open];
    return o ? `${view.id}:${o.index}` : '';
  }
  function segDraft(kind) {
    const d = lsGet(SEG[kind].ls, null);
    if (d && d.key === segKey(kind)) return d;
    const o = view && view[SEG[kind].open];
    return { key: segKey(kind), reason: (o && o.reason) || '', note: (o && o.note) || '', text: null };
  }
  function setSegDraft(kind, patch) {
    lsSet(SEG[kind].ls, Object.assign(segDraft(kind), patch, { key: segKey(kind) }));
  }
  const breakDraft = () => segDraft('break');
  const overheadDraft = () => segDraft('overhead');
  // `note` is the saved note and `text` is unsaved typing; ending the segment applies the typing too
  const draftNote = (d) => (d.text != null ? d.text.trim() : d.note);

  // ------------------------------------------------------------------ text fields with a save (✓) / edit (✎) button
  // Typing is a draft until saved with ✓ or Enter. A saved field locks and shows ✎ to edit it again;
  // Esc just leaves the field, keeping the draft. The report label is saved as a REPORT_LABELED event for the current
  // report; notes are saved into the segment draft and sent when the break or overhead ends.
  function labelDraft() {
    const ld = lsGet(LS_LABEL, null);
    return ld && view && ld.id === view.id && ld.index === view.current.index ? ld.text : null;
  }
  const FIELDS = {
    label: {
      input: 'label-input', btn: 'label-btn', what: 'label',
      saved: () => (view && view.current.label) || '',
      draft: labelDraft,
      setDraft: (text) => lsSet(LS_LABEL, text == null || !view ? null : { id: view.id, index: view.current.index, text }),
      save: (val) => sendEvent('REPORT_LABELED', { report_index: 'current', label: val }),
    },
    break: {
      input: 'break-note', btn: 'break-note-btn', what: 'break note',
      saved: () => breakDraft().note,
      draft: () => breakDraft().text,
      setDraft: (text) => setSegDraft('break', { text }),
      save: (val) => setSegDraft('break', { note: val }),
    },
    overhead: {
      input: 'overhead-note', btn: 'overhead-note-btn', what: 'overhead note',
      saved: () => overheadDraft().note,
      draft: () => overheadDraft().text,
      setDraft: (text) => setSegDraft('overhead', { text }),
      save: (val) => setSegDraft('overhead', { note: val }),
    },
  };
  const FIELD_OF = { 'label-input': 'label', 'break-note': 'break', 'overhead-note': 'overhead' };
  const editing = {}; // field key -> unlocked by ✎ while it holds a saved value

  function renderField(key) {
    const f = FIELDS[key];
    const inp = $(f.input);
    const btn = $(f.btn);
    const saved = f.saved();
    if (document.activeElement !== inp) {
      editing[key] = false;
      const d = f.draft();
      const want = d != null ? d : saved;
      if (inp.value !== want) inp.value = want;
    }
    const dirty = inp.value.trim() !== saved;
    const locked = !!saved && !dirty && !editing[key];
    inp.readOnly = locked;
    inp.classList.toggle('is-saved', locked);
    const mode = locked ? 'edit' : dirty || (editing[key] && saved) ? 'save' : '';
    btn.hidden = !mode;
    if (btn.dataset.mode !== mode) {
      btn.dataset.mode = mode;
      btn.innerHTML = mode === 'edit' ? PENCIL : mode === 'save' ? CHECK : '';
      btn.setAttribute('aria-label', mode === 'edit' ? `Edit ${f.what}` : `Save ${f.what}`);
      btn.title = mode === 'edit' ? `Edit ${f.what}` : `Save ${f.what} (Enter)`;
    }
  }
  function saveField(key) {
    const f = FIELDS[key];
    const inp = $(f.input);
    const val = inp.value.trim();
    editing[key] = false;
    f.setDraft(null);
    inp.value = val;
    if (val !== f.saved()) f.save(val);
    inp.blur();
    renderField(key);
  }
  function editField(key) {
    const inp = $(FIELDS[key].input);
    editing[key] = true;
    inp.focus();
    renderField(key);
    const n = inp.value.length;
    inp.setSelectionRange(n, n);
  }

  // ------------------------------------------------------------------ gap recovery (FR-18)
  function writeHeartbeat() {
    if (gapPending || !view || view.status === 'completed') return;
    lsSet(LS_ALIVE, { assignment_id: view.id, ms: now() });
    lastBeat = Date.now();
  }

  function checkGapOnLoad() {
    const a = view;
    if (!a || !a.open_session || !a.last_event) return;
    const lim = Number(setting('gap_prompt_s', 60)) * 1000;
    const t = now();
    const hb = lsGet(LS_ALIVE, null);
    if (hb && hb.assignment_id === a.id && t - hb.ms <= lim) return; // just a reload
    if (t - a.last_event.ts_ms <= lim) return;
    showGap({ startMs: a.last_event.ts_ms, startIso: a.last_event.timestamp, kind: 'closed' });
  }

  /**
   * Ask how to count a gap. `info`: {startMs, startIso, kind: 'closed' | 'sleep' | 'idle', endMs?}.
   * With `endMs` (an idle gap ends when input resumed), the answer is recorded at that time, so the
   * time between coming back and answering stays report time.
   */
  function showGap(info) {
    const a = view;
    if (!a || gapPending) return;
    gapPending = info;
    idleAway = null; // one prompt per gap: this one covers any idle time too
    const dlg = $('dlg-gap');
    const dur = hms(((info.endMs != null ? info.endMs : now()) - info.startMs) / 1000, true);
    const at = clockWithDay(info.startMs);
    const k = a.current.index;
    const st = a.status;
    const lead = info.kind === 'sleep'
      ? `The computer appears to have slept, or the page was suspended, for <strong>${dur}</strong> (since ${at}).`
      : info.kind === 'idle'
        ? `Away for <strong>${dur}</strong> since ${at}: no keyboard or mouse input until ${clockWithDay(info.endMs)}.`
        : `The tracker was closed for <strong>${dur}</strong> (since the last event at ${at}).`;
    const where = st === 'break' ? 'You were on a break.'
      : st === 'overhead' ? 'You were doing overhead work.' : `Report #${k} was being timed.`;
    $('gap-text').innerHTML = `${lead} ${where} How should this gap be counted?`;
    const stopped = ['session_end', 'I stopped', `End the session at ${at}; the gap is not counted`];
    let opts;
    if (st === 'break' && a.open_break) {
      // A long gap during a break: the break may have been left open by mistake, for example overnight.
      const since = clockWithDay(a.open_break.start_ms);
      const long = hms((now() - a.open_break.start_ms) / 1000, true);
      $('gap-text').innerHTML = `${lead} You've been on a break since ${esc(since)} (<strong>${long}</strong>). `
        + 'Keep it as a break, or end the session when the break started?';
      opts = [
        ['break', 'Keep it as a break', 'Keep counting it as break time'],
        ['remove-break', `End the session at ${since}`, 'Remove the break; its time is not counted'],
        ['active', 'I was grading again', `End the break at ${at}; count the rest as active time on report #${k}`],
        ['overhead', 'I was doing overhead work', `End the break at ${at}; record the rest as overhead`],
      ];
      // "I stopped" differs from ending at the break's start only when the break was already running before the gap.
      if (info.startMs - a.open_break.start_ms >= 1000) {
        opts.push(['session_end', 'I stopped', `End the session at ${at}; keep the break until then`]);
      }
    } else if (st === 'overhead') {
      opts = [
        ['overhead', 'Still on overhead', 'Keep counting it as overhead'],
        ['active', 'I was grading a report', `End overhead at ${at}; count the rest as active time on report #${k}`],
        ['break', 'I was away', `End overhead at ${at}; record a break; overhead resumes now`],
        stopped,
      ];
    } else {
      opts = [
        ['active', 'I was grading', `Count it as active time on report #${k}`],
        ['overhead', 'Overhead work', 'Record it as overhead; report time stays frozen'],
        ['break', 'I was away', 'Record it as a break; report time stays frozen'],
        stopped,
      ];
    }
    $('gap-options').innerHTML = opts.map(([cls, title, sub], i) =>
      `<button type="button" class="btn${i === 0 ? ' btn-primary' : ''}" data-gap="${cls}">${esc(title)}<small>${esc(sub)}</small></button>`).join('');
    if (!dlg.open) dlg.showModal();
  }

  function resolveGap(cls) {
    const info = gapPending;
    if (!info) return;
    gapPending = null;
    $('dlg-gap').close();
    if (cls === 'remove-break') {
      const ob = view && view.status === 'break' && view.open_break;
      if (ob) {
        sendEvent('BREAK_REMOVED', { break_index: ob.index, count_as: 'none' });
        lsSet(LS_BREAK, null);
        toast(`Session ended at ${clockWithDay(ob.start_ms)}. The break is removed and not counted.`, null, 4000);
      }
    } else if (view && view.open_session) {
      // A break that goes on was just answered for, so the break check waits a full interval again.
      if (view.status === 'break') snoozeBreakCheck();
      sendEvent('GAP_CLASSIFIED', { classification: cls, gap_start: info.startIso }, info.endMs);
    }
    writeHeartbeat();
  }

  // ------------------------------------------------------------------ time away from the computer (issue #6)
  // The server reads how long the computer has had no keyboard or mouse input, in any app. While a report
  // is timed, the page checks it every few seconds. Once it passes the set minutes, the time away is taken to
  // start at the last input; nothing changes on screen. When input resumes, the gap dialog asks how to count it.
  // setInterval keeps running while the tab is in the background (browsers slow it to about once a minute
  // there), which is the point: marking usually happens in another app.
  let idleSupported = false; // the server can read idle time (not in the demo, nor on Linux)
  let idleKnown = false;     // the server has answered at least once
  let idleAway = null;       // {startMs} once input has stopped for longer than the threshold
  let idleBusy = false;
  let swallowKeyUp = false;

  async function readIdle() {
    try {
      const res = await fetch('/api/idle', { cache: 'no-store' });
      const body = await res.json().catch(() => ({}));
      idleKnown = true;
      // Once supported, one failed reading doesn't turn the check off; it is skipped instead.
      idleSupported = res.ok && (!!body.supported || idleSupported);
      return res.ok && typeof body.idle_s === 'number' ? body.idle_s : null;
    } catch (e) {
      return null; // server not reachable: keep the last answer about support
    }
  }
  const idleLimitMs = () => Math.max(0, Number(setting('idle_prompt_min', 10)) || 0) * 60000;
  // Only while a report is timed: not on a break, during overhead, with no session, or with a gap dialog open.
  const idleWatching = () => idleSupported && idleLimitMs() > 0 && !gapPending && !!view && view.status === 'running'
    && !!view.in_progress && !!view.open_session;

  async function pollIdle() {
    if (!idleKnown) {
      if (!idleBusy) {
        idleBusy = true;
        await readIdle(); // the server was not reachable at start-up
        idleBusy = false;
      }
      return;
    }
    if (!idleWatching()) {
      idleAway = null;
      return;
    }
    if (idleBusy || Date.now() - lastTick > SLEEP_JUMP_MS) return; // after a sleep, tick() asks about it
    idleBusy = true;
    const idle = await readIdle();
    idleBusy = false;
    if (idle == null || !idleWatching()) return;
    const t = now();
    const le = view.last_event;
    const leMs = le ? le.ts_ms : 0;
    if (!idleAway) {
      // An event also means someone was here, so time away starts at the later of the two.
      const from = Math.max(t - idle * 1000, leMs);
      if (t - from >= idleLimitMs()) idleAway = { startMs: from };
      return;
    }
    if (leMs > idleAway.startMs + 5) {
      idleAway = null; // an event was recorded meanwhile, for example from another tab
      return;
    }
    const lastInput = t - idle * 1000;
    if (lastInput > idleAway.startMs + 1000) showIdleGap(lastInput);
  }

  function showIdleGap(backMs) {
    const startMs = idleAway.startMs;
    const le = view.last_event;
    const atEvent = !!le && startMs <= le.ts_ms;
    showGap({
      startMs: atEvent ? le.ts_ms : startMs,
      startIso: atEvent ? le.timestamp : isoLocal(startMs),
      endMs: Math.max(backMs, atEvent ? le.ts_ms : startMs),
      kind: 'idle',
    });
  }

  // Input in this page while away also means "back". Ask first, and don't let that key or click act
  // (Enter would finish the report before the gap is recorded).
  function onInputWhileAway(e) {
    if (!idleAway || !idleWatching()) return;
    if (e.type === 'keydown') {
      e.preventDefault();
      e.stopPropagation();
      swallowKeyUp = true; // Space would otherwise "click" the dialog's first button on keyup
    }
    showIdleGap(now());
  }
  function onKeyUpWhileAway(e) {
    if (!swallowKeyUp) return;
    swallowKeyUp = false;
    e.preventDefault();
    e.stopPropagation();
  }

  // ------------------------------------------------------------------ "Still on break?" check (issue #6)
  // Once a break passes the set minutes, a banner in the break panel asks whether it is still going on.
  // It never blocks the page. Its state is kept per break: {key, from, shownMs}. `from` is when the
  // current interval began (the break start, or the last "Still on break"); `shownMs` is when it appeared.
  function breakCheckState() {
    const key = segKey('break');
    if (!key) return null;
    const s = lsGet(LS_BREAK_CHECK, null);
    return s && s.key === key ? s : { key, from: view.open_break.start_ms, shownMs: null };
  }
  function snoozeBreakCheck() {
    const key = segKey('break');
    if (key) lsSet(LS_BREAK_CHECK, { key, from: now(), shownMs: null });
  }
  function updateBreakCheck() {
    const box = $('break-check');
    const a = view;
    const mins = Math.max(0, Number(setting('break_check_min', 5)) || 0);
    let shown = false;
    if (a && a.status === 'break' && a.open_break && mins > 0) {
      const s = breakCheckState();
      if (s.shownMs == null && !gapPending && now() >= s.from + mins * 60000) {
        s.shownMs = now();
        lsSet(LS_BREAK_CHECK, s);
        if (setting('break_check_tone', false)) softTone();
      }
      if (s.shownMs != null) {
        shown = true;
        setVal('break-check-text', `Still on break? This appeared at ${clockWithDay(s.shownMs)}.`);
        $('break-check-appeared').title = `End the break at ${clockWithDay(s.shownMs)}; the time since then counts as report time`;
      }
    }
    if (box.hidden === shown) box.hidden = !shown;
  }
  function resolveBreakCheck(choice) {
    const a = view;
    if (!a || a.status !== 'break' || !a.open_break) return;
    const s = breakCheckState();
    if (choice === 'still') {
      snoozeBreakCheck();
      updateBreakCheck();
    } else if (choice === 'now') {
      endBreak();
    } else if (choice === 'appeared' && s.shownMs != null) {
      // The break can't end before the last recorded event (a label saved during the break, say).
      const at = Math.min(now(), Math.max(s.shownMs, a.last_event ? a.last_event.ts_ms : 0));
      endBreak(at);
      toast(`Break ended at ${clock(at)}. The time since then counts for report #${view.current.index}.`, null, 4000);
    }
  }

  // ------------------------------------------------------------------ audio cue and wake lock
  let audioCtx = null;
  // Browsers allow sound only after a user gesture; call this from one. `force` skips the setting check.
  function ensureAudio(force) {
    if (force !== true && !setting('audio_cue', false) && !setting('break_check_tone', false)) return;
    try {
      if (!audioCtx) audioCtx = new (window.AudioContext || window.webkitAudioContext)();
      if (audioCtx.state === 'suspended') audioCtx.resume().catch(() => {});
    } catch (e) { /* no audio */ }
  }
  /** One sine note: frequency (Hz), peak gain, length (s), start delay (s). */
  function playNote(freq, peak, len, delay) {
    const t = audioCtx.currentTime + (delay || 0);
    const o = audioCtx.createOscillator();
    const g = audioCtx.createGain();
    o.type = 'sine';
    o.frequency.value = freq;
    g.gain.setValueAtTime(0.0001, t);
    g.gain.exponentialRampToValueAtTime(peak, t + 0.015);
    g.gain.exponentialRampToValueAtTime(0.0001, t + len);
    o.connect(g).connect(audioCtx.destination);
    o.start(t);
    o.stop(t + len + 0.05);
  }
  function beep() {
    if (!audioCtx) return;
    try {
      playNote(880, 0.25, 0.35);
    } catch (e) { /* ignore */ }
  }
  // Quieter and lower than the target beep: two falling notes for the "Still on break?" check.
  function softTone() {
    if (!audioCtx) return;
    try {
      playNote(660, 0.1, 0.5);
      playNote(523, 0.1, 0.7, 0.25);
    } catch (e) { /* ignore */ }
  }
  function checkCue(a, tcur) {
    const key = `${a.id}:${a.current.index}`;
    if (cue.key !== key) cue = { key, armed: tcur < a.target_s };
    if (cue.armed && tcur >= a.target_s && a.status === 'running' && a.in_progress) {
      cue.armed = false;
      if (setting('audio_cue', false)) beep();
    }
  }

  let wakeLock = null;
  let wakeBusy = false;
  async function updateWakeLock() {
    const want = !!setting('wake_lock', true) && !!view && !!view.open_session && document.visibilityState === 'visible';
    try {
      if (want && !wakeLock && !wakeBusy && navigator.wakeLock) {
        wakeBusy = true;
        wakeLock = await navigator.wakeLock.request('screen');
        wakeLock.addEventListener('release', () => { wakeLock = null; });
      } else if (!want && wakeLock) {
        const wl = wakeLock;
        wakeLock = null;
        await wl.release();
      }
    } catch (e) {
      /* NFR-6 is optional, so do nothing */
    } finally {
      wakeBusy = false;
    }
  }

  // ------------------------------------------------------------------ rendering
  function show(id, flag) {
    $(id).hidden = !flag;
  }

  function render() {
    renderBanner();
    $('loading').hidden = !!server;
    if (!server) {
      show('screen-list', false);
      show('screen-tracker', false);
      return;
    }
    const onList = screen === 'list' || !view;
    show('screen-list', onList);
    show('screen-tracker', !onList);
    if (onList) renderList();
    else renderTracker();
    updateWakeLock();
    renderLive();
  }

  // ---- assignment list
  function renderList() {
    const s = server;
    $('list-subtitle').textContent = `Version ${s.version}`;
    $('data-dir').textContent = `Data folder: ${s.data_dir}`;
    show('btn-back-tracker', !!view);
    if (view) $('btn-back-tracker').textContent = view.status === 'completed' ? `Back to ${view.name}` : 'Back to tracker';

    const errs = Object.entries(s.load_errors || {});
    const le = $('load-errors');
    le.hidden = !errs.length;
    le.innerHTML = errs.length
      ? `<strong>Some assignments could not be loaded:</strong><ul>${errs.map(([id, e]) => `<li><code>${esc(id)}</code>: ${esc(e)}</li>`).join('')}</ul>`
      : '';

    const rows = (s.assignments || []).slice().reverse();
    const open = rows.filter((r) => r.status !== 'completed');
    const done = rows.filter((r) => r.status === 'completed');
    const activeId = s.settings.active_assignment_id;
    const statusPill = {
      running: ['In session', 'pill-running'], break: ['On break', 'pill-break'],
      overhead: ['Overhead', 'pill-overhead'], idle: ['Not timing', ''],
    };
    const ovhMeta = (r) => (r.overhead_s ? ` · overhead ${hms(r.overhead_s)}` : '');

    $('list-open').innerHTML = open.length ? open.map((r) => {
      const [txt, cls] = statusPill[r.status] || [r.status, ''];
      const isActive = r.assignment_id === activeId;
      return `<div class="assign-row">
        <div class="a-main">
          <div class="a-name">${esc(r.name)} <span class="pill ${cls}">${esc(txt)}</span></div>
          <div class="a-meta">${r.course ? esc(r.course) + ' · ' : ''}${r.n_graded} / ${r.n_total} graded · target ${hms(r.target_s)} · active ${hms(r.active_s)}${ovhMeta(r)} · created ${esc(dateOf(r.created_ts))}</div>
        </div>
        <div class="a-links">
          <button type="button" class="btn ${isActive ? '' : 'btn-primary'}" data-activate="${esc(r.assignment_id)}">${isActive ? 'Open' : 'Resume'}</button>
        </div>
      </div>`;
    }).join('') : '<p class="empty">No assignments in progress. Create one above.</p>';

    const sumErr = s.summary_errors || {};
    $('list-done').innerHTML = done.length ? done.map((r) => {
      const id = r.assignment_id;
      const dev = r.mean_deviation_s == null ? 'no deviation data'
        : `mean deviation ${hmsSigned(r.mean_deviation_s)} (${pctSigned(r.mean_deviation_pct)})`;
      return `<div class="assign-row">
        <div class="a-main">
          <div class="a-name">${esc(r.name)}</div>
          <div class="a-meta">${r.course ? esc(r.course) + ' · ' : ''}${r.n_graded} graded · active ${hms(r.active_s)}${ovhMeta(r)} · ${dev} · completed ${esc(dateOf(r.completed_ts))}</div>
          ${sumErr[id] ? `<div class="a-meta neg">Summary failed: ${esc(sumErr[id])}</div>` : ''}
        </div>
        <div class="a-links">
          <a class="btn btn-small" href="${fileUrl(id, 'summary_html')}" target="_blank" rel="noopener">Summary</a>
          <a class="btn btn-small" href="${fileUrl(id, 'summary_md', true)}">MD</a>
          <a class="btn btn-small" href="${fileUrl(id, 'events', true)}">Events</a>
          <a class="btn btn-small" href="${fileUrl(id, 'reports', true)}">Reports</a>
          <a class="btn btn-small" href="${fileUrl(id, 'breaks', true)}">Breaks</a>
          ${r.has_checkpoints ? `<a class="btn btn-small" href="${fileUrl(id, 'checkpoints', true)}">Checkpoints</a>` : ''}
          <button type="button" class="btn btn-small" data-regen="${esc(id)}">Regenerate summary</button>
        </div>
      </div>`;
    }).join('') : '<p class="empty">No completed assignments yet.</p>';
  }

  // ---- tracker structure, which changes only when the state changes
  function renderTracker() {
    const a = view;
    const st = a.status;
    const completed = st === 'completed';
    $('t-name').textContent = a.name;
    $('t-meta').textContent = [a.course, `Target ${hms(a.target_s)}`, `N = ${a.n_total}`].filter(Boolean).join(' · ');

    const se = (server.summary_errors || {})[a.id];
    $('summary-error').hidden = !se;
    $('summary-error').textContent = se ? `Summary could not be generated: ${se}` : '';

    show('done-banner', !completed && a.remaining <= 0);
    show('actions-running', st === 'running' || st === 'break' || st === 'overhead');
    show('actions-idle', st === 'idle');
    show('label-row', !completed); // kept on break and overhead too, so the buttons below it stay put
    show('break-panel', st === 'break');
    show('overhead-panel', st === 'overhead');
    show('btn-overhead', st === 'running');
    show('btn-aside', st === 'running');
    const asideBtn = $('btn-aside');
    asideBtn.disabled = (a.open_count || 0) < 2;
    asideBtn.title = asideBtn.disabled ? 'No other report left to start' : 'Keep this report\'s time and start the next one';
    renderAside(a);
    show('completed-panel', completed);
    // The elapsed-time field closes when the report it was opened for is no longer timed or paused.
    const editable = canEditTime(a);
    if (timeEdit && (!editable || a.current.index !== timeEdit.index)) {
      timeEdit = null;
      if (document.activeElement === $('cur-timer-edit')) $('cur-timer-edit').blur();
    }
    show('cur-timer', !completed && !timeEdit);
    show('cur-timer-edit', !!timeEdit);
    show('cur-of', !timeEdit);
    show('cur-timer-hint', !!timeEdit);
    for (const id of ['cur-timer', 'mini-timer']) {
      const el = $(id);
      el.classList.toggle('is-editable', editable);
      el.title = editable ? 'Click to correct the elapsed time' : '';
    }
    const curTimer = $('cur-timer');
    if (editable) {
      curTimer.tabIndex = 0;
      curTimer.setAttribute('role', 'button');
    } else {
      curTimer.removeAttribute('tabindex');
      curTimer.removeAttribute('role');
    }
    show('cur-sub', !completed);
    $('cur-ring').hidden = completed;

    $('btn-finish').disabled = !canFinish(a);
    $('btn-finish').title = st === 'break' ? 'Disabled during a break'
      : st === 'overhead' ? 'Disabled during overhead' : a.remaining <= 0 ? 'All reports graded' : 'Enter';
    const parts = !completed && a.remaining > 0 && hasParts(a.current);
    show('btn-next-part', parts);
    $('actions-running').classList.toggle('has-parts', parts);
    show('legend-parts', parts);
    if (parts) {
      const next = $('btn-next-part');
      next.disabled = !canNextPart(a);
      const lastPart = a.current.splits.length >= a.current.plan.length - 1;
      next.title = st === 'break' ? 'Disabled during a break'
        : st === 'overhead' ? 'Disabled during overhead' : lastPart ? 'Last part: Finish records it' : 'C';
    }
    const pause = $('btn-pause');
    pause.textContent = st === 'break' ? 'Resume' : st === 'overhead' ? 'End Overhead' : 'Pause';
    pause.classList.toggle('is-resume', st === 'break');
    pause.classList.toggle('is-end-overhead', st === 'overhead');
    pause.disabled = !(st === 'running' || st === 'break' || st === 'overhead');
    pause.title = st === 'overhead' ? 'O' : 'Space / B';
    $('btn-start').disabled = st !== 'idle';
    const undoPart = !completed && lastIsCheckpoint(a);
    $('btn-undo').disabled = completed || !(undoPart || a.reports.length || (a.discarded || []).length);
    $('btn-undo').textContent = undoPart ? 'Undo last part' : 'Undo last finish';
    $('btn-end').disabled = !a.open_session;
    $('btn-complete').disabled = completed;

    if (st === 'break') {
      const d = breakDraft();
      document.querySelectorAll('#break-reasons .chip').forEach((b) => {
        b.setAttribute('aria-pressed', String(b.dataset.reason === d.reason));
      });
      renderField('break');
    }
    if (st === 'overhead') {
      const d = overheadDraft();
      document.querySelectorAll('#overhead-reasons .chip').forEach((b) => {
        b.setAttribute('aria-pressed', String(b.dataset.reason === d.reason));
      });
      renderField('overhead');
    }
    if (st === 'idle') {
      $('btn-start').textContent = 'Start Session';
    }

    renderField('label'); // an unsaved label draft is kept across reloads

    if (completed) renderCompleted(a);
    updateMini();
    renderMarks(a);
    if ($('dlg-trend').open) renderTrend(a);
    renderReports(a);
    renderBreaks(a);
    renderExportMenu(a);
  }

  function renderCompleted(a) {
    const id = a.id;
    const dev = a.stats.assignment;
    $('completed-panel').innerHTML = `
      <div class="current-sub"><strong>${a.graded}</strong> of ${a.n_total} reports graded ·
        active <strong>${hms(a.closed.active_finished_s)}</strong> ·
        ${a.closed.overhead_s ? `overhead <strong>${hms(a.closed.overhead_s)}</strong> ·
        on task <strong>${hms(a.closed.active_finished_s + a.closed.overhead_s)}</strong> ·` : ''}
        final balance <strong class="${a.balance_completed_s >= 0 ? 'pos' : 'neg'}">${hmsSigned(a.balance_completed_s)}</strong>
        ${dev.count ? ` · mean deviation <strong>${hmsSigned(dev.mean_dev_s)}</strong> (${pctSigned(dev.mean_dev_pct)})` : ''}</div>
      <div class="row-wrap">
        <a class="btn btn-primary" href="${fileUrl(id, 'summary_html')}" target="_blank" rel="noopener">Open summary</a>
        <a class="btn" href="${fileUrl(id, 'summary_md', true)}">Download summary (MD)</a>
        <a class="btn" href="${fileUrl(id, 'events', true)}">Events CSV</a>
        <a class="btn" href="${fileUrl(id, 'reports', true)}">Reports CSV</a>
        <a class="btn" href="${fileUrl(id, 'breaks', true)}">Breaks CSV</a>
        ${hasCheckpointData(a) ? `<a class="btn" href="${fileUrl(id, 'checkpoints', true)}">Checkpoints CSV</a>` : ''}
        <button type="button" class="btn" data-regen="${esc(id)}">Regenerate summary</button>
        <button type="button" class="btn" data-action="to-list">Assignments</button>
      </div>`;
  }

  const CHECK = '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 8.5l3.5 3.5L13 4.5"/></svg>';
  const PENCIL = '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"><path d="M11.5 2.5l2 2L5 13H3v-2z"/><path d="M10 4l2 2"/></svg>';
  const TRASH = '<svg width="14" height="14" viewBox="0 0 16 16" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="M2.5 4.5h11"/><path d="M6 4.5V3h4v1.5"/><path d="M4 4.5l.7 8.5h6.6l.7-8.5"/><path d="M6.8 7v4M9.2 7v4"/></svg>';

  function renderReports(a) {
    const body = $('reports-body');
    // keep an in-progress inline label edit across re-renders
    const editInput = body.querySelector('input[data-edit]');
    const editVal = editInput ? editInput.value : null;
    const hadFocus = editInput && document.activeElement === editInput;
    const ro = a.status === 'completed';
    const rows = a.reports.slice(-5).reverse();
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="5" class="empty">No finished reports yet</td></tr>';
      return;
    }
    const scale = devScale(rows);
    body.innerHTML = rows.map((r) => {
      const hasLabel = r.label && r.label !== String(r.report_index);
      const devCls = r.deviation_s > 0 ? 'neg' : r.deviation_s < 0 ? 'pos' : '';
      const labelCell = editingIdx === r.report_index
        ? `<input type="text" data-edit="${r.report_index}" maxlength="120" value="${esc(hasLabel ? r.label : '')}" aria-label="Label for report ${r.report_index}">`
        : `${hasLabel ? esc(r.label) : '<span class="muted">—</span>'}`;
      return `<tr>
        <td>${r.report_index}</td>
        <td class="lbl" title="${esc(hasLabel ? r.label : '')}">${labelCell}</td>
        <td class="num">${hms(r.active_s)}</td>
        <td class="num ${devCls}">${hmsSigned(r.deviation_s)}${devBar(r, scale)}</td>
        <td class="act">${ro ? '' : `
          <button type="button" class="icon-btn" data-label-edit="${r.report_index}" aria-label="Edit label of report ${r.report_index}" title="Edit label">${PENCIL}</button>`}
        </td>
      </tr>`;
    }).join('');
    const inp = body.querySelector('input[data-edit]');
    if (inp) {
      if (editVal != null) inp.value = editVal;
      if (hadFocus || editVal == null) {
        inp.focus();
        if (editVal == null) inp.select();
      }
    }
  }

  // A small bar centred on the target: left and green when under, right and red when over. It is full at 30 % of
  // the target. When more than one shown row would be full, the bars are scaled by the largest deviation instead,
  // so only that row is full and the others stay in proportion.
  function devFrac(r) {
    return Math.abs(r.deviation_s) / (0.3 * (r.target_s || 1));
  }
  function devScale(rows) {
    const fracs = rows.map(devFrac);
    return fracs.filter((f) => f >= 1).length > 1 ? Math.max(...fracs) : 1;
  }
  function devBar(r, scale) {
    const w = Math.min(50, (devFrac(r) / scale) * 50);
    const cls = r.deviation_s > 0 ? 'neg' : 'pos';
    return `<span class="devbar" aria-hidden="true"><i class="${cls}" style="width:${w.toFixed(1)}%"></i></span>`;
  }

  // The per-report blocks under the current card, and the Session average sparkline.
  const SEGBAR_MAX = 150; // past this the blocks are too thin to tell apart; the Graded meter shows instead
  function renderMarks(a) {
    const n = a.n_total;
    const wrap = $('segbar-wrap');
    const useBar = n > 0 && n <= SEGBAR_MAX;
    wrap.hidden = !useBar;
    $('s-graded-meter-wrap').hidden = useBar;
    if (useBar) {
      // Finished, set-aside and current reports in report order, then the ones not started. Report numbers can
      // run past N (a report labelled "error" leaves its number unused), so blocks are placed by order, not number.
      const live = a.status !== 'completed' && a.remaining > 0;
      const aside = a.aside || [];
      let over = 0;
      const marks = a.reports.map((r) => {
        if (r.deviation_s > 0) { over++; return [r.report_index, 'seg-over']; }
        return [r.report_index, 'seg-done'];
      });
      for (const x of aside) marks.push([x.index, 'seg-aside']);
      if (live) marks.push([a.current.index, 'seg-cur']);
      marks.sort((x, y) => x[0] - y[0]);
      let html = marks.slice(0, n).map(([, cls]) => `<i class="${cls}"></i>`).join('');
      html += '<i></i>'.repeat(Math.max(0, n - marks.length));
      const bar = $('segbar');
      if (bar.dataset.html !== html) {
        bar.dataset.html = html;
        bar.innerHTML = html;
      }
      bar.classList.toggle('dense', n > 60);
      const parts = [`${a.graded} of ${n} graded`];
      if (over) parts.push(`${over} over target`);
      if (aside.length) parts.push(`${aside.length} set aside`);
      bar.setAttribute('aria-label', parts.join(', '));
      setVal('segbar-n', parts.slice(1).join(' · '));
    }

    // last 12 reports of this session, scaled so the target sits at 80 % of the height
    const T = a.target_s;
    const recent = a.reports.filter((r) => r.session_id === a.stats.session_id).slice(-12);
    const spark = $('s-avg-spark');
    spark.hidden = recent.length < 2 || !T;
    if (!spark.hidden) {
      const top = Math.max(T * 1.25, ...recent.map((r) => r.active_s));
      spark.style.setProperty('--target', `${((100 * T) / top).toFixed(1)}%`);
      spark.innerHTML = recent.map((r) => `<i class="${r.active_s > T ? 'over' : ''}" style="height:${((100 * r.active_s) / top).toFixed(1)}%"></i>`).join('');
    }
  }

  // ---- report-time trend over the whole assignment, in the popup of the Session average tile (issue #27)
  const TREND_ROLL = 5; // the rolling mean covers this many reports
  const TIME_STEPS = [1, 2, 5, 10, 15, 30, 60, 120, 180, 300, 600, 900, 1200, 1800, 3600, 7200];
  function timeStep(span, maxTicks) {
    return TIME_STEPS.find((s) => span / s <= maxTicks) || Math.ceil(span / maxTicks / 3600) * 3600;
  }

  // One bar per finished report, in the order finished, with each report's target, a rolling mean and the
  // session boundaries. The SVG stretches to the popup's width, so its axis labels are HTML, not SVG text.
  function renderTrend(a) {
    const body = $('trend-body');
    const rs = a.reports;
    const n = rs.length;
    if (!n) {
      body.innerHTML = '<p class="muted">No reports finished yet.</p>';
      return;
    }
    const vmax = Math.max(1, ...rs.map((r) => Math.max(r.active_s, r.target_s)));
    const step = timeStep(vmax * 1.08, 4);
    const top = Math.max(step, Math.ceil((vmax * 1.08) / step) * step);
    const y = (v) => Math.round(10000 * (1 - v / top)) / 100; // 0 at the top, 100 at the baseline
    const W = Math.max(n, 10) * 10; // 10 units per report; a few reports don't stretch into wide bars
    const ticks = [];
    for (let v = 0; v <= top; v += step) ticks.push(v);

    // sessions in the order their reports were finished
    const segs = [];
    rs.forEach((r, i) => {
      const s = segs[segs.length - 1];
      if (s && s.id === r.session_id) s.end = i + 1;
      else segs.push({ id: r.session_id, start: i, end: i + 1 });
    });

    let svg = ticks.slice(1).map((v) => `<line class="grid" x1="0" x2="${W}" y1="${y(v)}" y2="${y(v)}"/>`).join('');
    svg += segs.slice(1).map((s) => `<line class="sess" x1="${s.start * 10}" x2="${s.start * 10}" y1="0" y2="100"/>`).join('');
    svg += rs.map((r, i) => {
      const lbl = r.label && r.label !== String(r.report_index) ? ` ${r.label}` : '';
      const tip = `#${r.report_index}${lbl}: ${hms(r.active_s)} (target ${hms(r.target_s)}, session ${r.session_id})`;
      const yt = y(r.active_s);
      return `<g><title>${esc(tip)}</title><rect class="hit" x="${i * 10}" y="0" width="10" height="100"/>`
        + `<rect class="bar${r.active_s > r.target_s ? ' over' : ''}" x="${i * 10 + 1}" y="${yt}" width="8" height="${Math.round(100 * (100 - yt)) / 100}"/></g>`;
    }).join('');
    // each report's own target, as a step line
    let d = `M0,${y(rs[0].target_s)}`;
    rs.forEach((r, i) => {
      if (i && r.target_s !== rs[i - 1].target_s) d += `V${y(r.target_s)}`;
      d += `H${(i + 1) * 10}`;
    });
    svg += `<path class="target" d="${d}"/>`;
    if (n > 1) {
      const pts = rs.map((r, i) => {
        const win = rs.slice(Math.max(0, i - TREND_ROLL + 1), i + 1);
        return `${i * 10 + 5},${y(win.reduce((s, x) => s + x.active_s, 0) / win.length)}`;
      });
      svg += `<polyline class="roll" points="${pts.join(' ')}"/>`;
    }
    svg += `<line class="base" x1="0" x2="${W}" y1="100" y2="100"/>`;

    const yLabels = ticks.map((v) => `<span style="top:${y(v)}%">${hms(v)}</span>`).join('');
    const xLabels = segs.map((s) => {
      const share = ((s.end - s.start) * 10) / W;
      const text = share >= 0.2 ? `Session ${s.id}` : share >= 0.06 ? `S${s.id}` : '';
      return text ? `<span style="left:${((100 * s.start * 10) / W).toFixed(2)}%">${text}</span>` : '';
    }).join('');

    // mean per session, then for the whole assignment
    const per = new Map();
    for (const r of rs) {
      const p = per.get(r.session_id) || { n: 0, sum: 0 };
      p.n += 1;
      p.sum += r.active_s;
      per.set(r.session_id, p);
    }
    const started = new Map((a.sessions || []).map((s) => [s.id, dateOf(s.start_ts)]));
    const row = (name, cnt, mean, cls) => `<tr${cls ? ` class="${cls}"` : ''}><td>${name}</td><td class="num">${cnt}</td><td class="num">${hms(mean)}</td></tr>`;
    const rows = [...per].map(([id, p]) => {
      const note = [started.get(id), id === a.stats.session_id ? 'this session' : ''].filter(Boolean).join(' · ');
      return row(`Session ${id}${note ? ` <span class="muted">${esc(note)}</span>` : ''}`, p.n, p.sum / p.n, '');
    }).join('') + row('Whole assignment', n, rs.reduce((s, r) => s + r.active_s, 0) / n, 'trend-total');

    body.innerHTML = `
      <p class="muted small">All ${n} finished report${n === 1 ? '' : 's'} of the assignment, in the order finished.</p>
      <div class="trend-legend" aria-hidden="true">
        <span><i class="sw sw-bar"></i>Report</span><span><i class="sw sw-over"></i>Over target</span>
        <span><i class="sw sw-target"></i>Target</span>${n > 1 ? `<span><i class="sw sw-roll"></i>Mean of last ${TREND_ROLL}</span>` : ''}
        ${segs.length > 1 ? '<span><i class="sw sw-sess"></i>New session</span>' : ''}
      </div>
      <div class="trend-plot">
        <div class="trend-y" aria-hidden="true">${yLabels}</div>
        <svg class="trend-svg" viewBox="0 0 ${W} 100" preserveAspectRatio="none" role="img"
          aria-label="Time of each finished report, with the target${n > 1 ? ` and the mean of the last ${TREND_ROLL} reports` : ''}">${svg}</svg>
        <div class="trend-x" aria-hidden="true">${xLabels}</div>
      </div>
      <table class="table trend-means">
        <thead><tr><th></th><th class="num">Reports</th><th class="num">Mean</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  }

  function renderAside(a) {
    const list = a.aside || [];
    $('aside-list').hidden = !list.length || a.status === 'completed';
    const can = a.status === 'running';
    const html = list.map((x) => `<li class="aside-item">
        <span class="aside-n num">#${x.index}</span>
        <span class="aside-l">${x.label ? esc(x.label) : '<span class="muted">—</span>'}</span>
        <span class="aside-t num">${hms(x.active_s)}</span>
        <button type="button" class="btn btn-small" data-pickup="${x.index}"${can ? '' : ' disabled title="Available while timing"'}>Pick up</button>
      </li>`).join('');
    const ul = $('aside-items');
    if (ul.dataset.html !== html) {
      ul.dataset.html = html;
      ul.innerHTML = html;
    }
  }

  const BREAKS_SHOWN = 5; // rows shown until "Show all" is pressed
  let breaksAll = false;
  function renderBreaks(a) {
    const all = a.breaks.map((b) => Object.assign({ kind: 'break' }, b)).concat(a.overhead)
      .sort((x, y) => Date.parse(x.start_ts) - Date.parse(y.start_ts));
    const rows = (breaksAll ? all : all.slice(-BREAKS_SHOWN)).reverse();
    const more = $('btn-breaks-all');
    more.hidden = all.length <= BREAKS_SHOWN;
    more.textContent = breaksAll ? 'Show recent' : `Show all (${all.length})`;
    more.setAttribute('aria-expanded', String(breaksAll));
    const body = $('breaks-body');
    if (!rows.length) {
      body.innerHTML = '<tr><td colspan="6" class="empty">No breaks or overhead yet</td></tr>';
      return;
    }
    const ro = a.status === 'completed';
    body.innerHTML = rows.map((b) => {
      const open = b.end_ts === '' || b.end_ts == null;
      const reason = [cap(b.reason), b.note].filter(Boolean).join(': ');
      const start = Date.parse(b.start_ts);
      const k = b.during_report_index;
      const report = k > a.n_total ? `after #${k - 1}` : `#${k}`;
      const ovh = b.kind === 'overhead';
      // A closed break can be removed; the open one ends with Resume, and overhead is not removable.
      const removable = !ro && !ovh && !open;
      return `<tr>
        <td><span class="kind kind-${ovh ? 'overhead' : 'break'}">${ovh ? 'Overhead' : 'Break'}</span></td>
        <td>${report}</td>
        <td>${Number.isFinite(start) ? esc(clockWithDay(start)) : ''}</td>
        <td class="num"${open ? ` id="open-${ovh ? 'overhead' : 'break'}-dur"` : ''}>${open ? '' : hms(b.duration_s)}</td>
        <td>${open ? '<span class="muted">ongoing</span>' : (esc(reason) || '<span class="muted">—</span>')}</td>
        <td class="act">${removable ? `<button type="button" class="icon-btn" data-break-remove="${b.break_index}" aria-label="Remove break ${b.break_index}" title="Remove break">${TRASH}</button>` : ''}</td>
      </tr>`;
    }).join('');
  }

  // ---- remove a break recorded in error (issue #26)
  let removingBreak = null; // break_index the remove dialog is open for
  function openRemoveBreak(idx) {
    const a = view;
    const b = a && a.status !== 'completed' && a.breaks.find((x) => x.break_index === idx);
    if (!b || b.end_ts === '' || b.end_ts == null) return;
    removingBreak = idx;
    const start = Date.parse(b.start_ts);
    const end = Date.parse(b.end_ts);
    const from = Number.isFinite(start) ? clockWithDay(start) : '';
    const to = Number.isFinite(end) ? clockWithDay(end) : '';
    const k = b.during_report_index;
    $('remove-break-text').innerHTML = `Break #${b.break_index} started at ${esc(from)} and lasted `
      + `<strong>${hms(b.duration_s)}</strong>. How should this time count?`;
    const opts = [['none', 'Not marking time',
      `Take it out of the session, as if the session had ended at ${from} and started again at ${to}`]];
    if (b.can_mark) opts.push(['report', `Marking time on report #${k}`, `Count it as active time on report #${k}`]);
    $('remove-break-options').innerHTML = opts.map(([how, title, sub]) =>
      `<button type="button" class="btn" data-remove-as="${how}">${esc(title)}<small>${esc(sub)}</small></button>`).join('');
    $('dlg-remove-break').showModal();
  }
  function removeBreak(how) {
    const idx = removingBreak;
    removingBreak = null;
    $('dlg-remove-break').close();
    const b = view && view.breaks.find((x) => x.break_index === idx);
    if (!b) return;
    const k = b.during_report_index;
    sendEvent('BREAK_REMOVED', { break_index: idx, count_as: how });
    toast(how === 'report' ? `Removed break #${idx}. Its time counts on report #${k}.`
      : `Removed break #${idx}. Its time is not counted.`);
  }

  function renderExportMenu(a) {
    const id = a.id;
    const done = a.status === 'completed';
    $('export-menu').innerHTML = `
      <a href="${fileUrl(id, 'events', true)}">Events CSV</a>
      <a href="${fileUrl(id, 'reports', true)}">Reports CSV</a>
      <a href="${fileUrl(id, 'breaks', true)}">Breaks CSV</a>
      ${hasCheckpointData(a) ? `<a href="${fileUrl(id, 'checkpoints', true)}">Checkpoints CSV</a>` : ''}
      <a href="/api/file?table=assignments&amp;download=1">Assignments CSV (all)</a>
      ${done ? `<hr><a href="${fileUrl(id, 'summary_html')}" target="_blank" rel="noopener">Open summary</a>
      <a href="${fileUrl(id, 'summary_md', true)}">Summary (MD)</a>` : ''}
      <hr><button type="button" data-action="reveal-assignment">Open data folder</button>`;
  }

  // ---- live values (every tick)
  function devCell(id, s, historical) {
    const v = $(id);
    const n = $(id + '-n');
    v.classList.remove('pos', 'neg');
    if (!s || !s.count) {
      v.textContent = '—';
      n.textContent = 'no reports yet';
      v.title = '';
      return;
    }
    v.textContent = historical
      ? `${pctSigned(s.mean_dev_pct)} (${hmsSigned(s.mean_dev_s)})`
      : `${hmsSigned(s.mean_dev_s)} (${pctSigned(s.mean_dev_pct)})`;
    if (Math.round(s.mean_dev_s) > 0) v.classList.add('neg');
    else if (Math.round(s.mean_dev_s) < 0) v.classList.add('pos');
    const extra = `MAD ${hms(s.mad_s)} · ${Math.round(s.on_target_rate * 100)} % on target · n = ${s.count}`;
    n.textContent = extra;
    v.title = `Mean signed deviation ${hmsSigned(s.mean_dev_s)}; mean relative ${pctSigned(s.mean_dev_pct)}; ` +
      `mean absolute deviation ${hms(s.mad_s)}; on-target rate ${Math.round(s.on_target_rate * 100)} % over ${s.count} report${s.count === 1 ? '' : 's'}`;
  }

  let ringCount = 0; // blocks currently drawn
  let ringKey = ''; // block states last drawn, to skip unchanged ticks

  /** Draw `count` empty blocks around the ring; block 0 starts at the top. */
  function buildRing(count) {
    const pitch = (2 * Math.PI * RING_R) / count;
    const w = Math.min(pitch * 0.55, 3.5);
    const x = (60 - w / 2).toFixed(2);
    const y = (60 - RING_R - RING_DEPTH / 2).toFixed(2);
    let html = '';
    for (let i = 0; i < count; i++) {
      const deg = (((i + 0.5) * 360) / count).toFixed(2);
      html += `<rect class="blk" x="${x}" y="${y}" width="${w.toFixed(2)}" height="${RING_DEPTH}" rx="0.8" transform="rotate(${deg} 60 60)"/>`;
    }
    $('cur-blocks').innerHTML = html;
    ringCount = count;
    ringKey = '';
  }

  /**
   * Light one block per `per` seconds of the current report's time. Once the time passes the
   * over threshold, red blocks replace lit ones from the first, one per `per` seconds over,
   * until the whole ring is red.
   */
  function renderRing(tcur, T, warnAt, overAt, hide) {
    const step = BLOCK_STEPS.find((s) => T / s <= MAX_BLOCKS) || BLOCK_STEPS[BLOCK_STEPS.length - 1];
    const count = T > 0 ? Math.max(1, Math.round(T / step)) : 1;
    if (count !== ringCount) buildRing(count);
    const per = T > 0 ? T / count : 1;
    const perText = `${per % 1 ? 'about ' : ''}${Math.round(per)} s`;
    const ring = $('cur-ring');
    const tip = `Each block is ${perText} of the ${hms(T)} target`;
    if (ring.title !== tip) ring.title = tip;

    const lit = hide ? 0 : Math.min(count, Math.floor(tcur / per));
    const filling = !hide && lit < count ? lit : -1;
    const overS = hide ? 0 : Math.max(0, tcur - overAt);
    const red = Math.min(count, Math.floor(overS / per));
    const redNow = overS > 0 && red < count ? red : -1;
    const key = `${lit}|${filling}|${red}|${redNow}`;
    if (key !== ringKey) {
      ringKey = key;
      const blocks = $('cur-blocks').children;
      for (let i = 0; i < blocks.length; i++) {
        const cls = i < red ? 'blk red' : i === redNow ? 'blk red-now'
          : i < lit ? 'blk on' : i === filling ? 'blk now' : 'blk';
        if (blocks[i].getAttribute('class') !== cls) blocks[i].setAttribute('class', cls);
      }
    }

    const wm = $('cur-warn-mark'); // tick outside the ring at the warning threshold
    const warnDeg = `rotate(${((360 * Math.min(1, warnAt / (T || 1)))).toFixed(2)} 60 60)`;
    if (wm.getAttribute('transform') !== warnDeg) wm.setAttribute('transform', warnDeg);
    wm.style.display = warnAt >= T || hide ? 'none' : '';
  }

  let cpKey = ''; // checkpoint ticks last drawn
  /**
   * A tick across the ring where each part but the last should end. A reached part's tick turns green
   * when it was reached by then (ahead) and red when later (behind); a tick the timer has passed
   * before its part was reached turns red too.
   */
  function renderCpMarks(a, tcur, T, hide) {
    const c = a.current;
    const marks = [];
    if (!hide && T > 0 && hasParts(c)) {
      const ends = cpEnds(c.plan, T);
      for (let k = 0; k < c.plan.length - 1; k++) {
        if (ends[k] >= T) break;
        const reached = k < c.splits.length;
        const cls = reached ? (c.splits[k] <= ends[k] ? 'ahead' : 'behind')
          : tcur > ends[k] ? 'behind' : k === c.splits.length ? 'next' : '';
        marks.push([((360 * ends[k]) / T).toFixed(2), cls]);
      }
    }
    const key = marks.map((m) => m.join(':')).join('|');
    if (key === cpKey) return;
    cpKey = key;
    $('cur-cp-marks').innerHTML = marks.map(([deg, cls]) => `<g transform="rotate(${deg} 60 60)">
      <line class="cp-gap" x1="60" y1="2.5" x2="60" y2="13.5"/><line class="cp-mark ${cls}" x1="60" y1="2.5" x2="60" y2="13.5"/></g>`).join('');
  }

  /** The sub-line while timing a report with checkpoints: "Report #9 · Q2 of 4 · 1:10 left for Q2 · Q1 0:20 ahead". */
  function partLine(a, name, tcur) {
    const c = a.current;
    const n = c.plan.length;
    const k = Math.min(c.splits.length, n - 1);
    const ends = cpEnds(c.plan, a.target_s);
    const cp = c.plan[k].name;
    // "Q2 of 4" when the name already ends in its number, "Rubric (4 of 4)" otherwise
    const bits = [name, new RegExp(`(^|\\D)${k + 1}$`).test(cp) ? `${cp} of ${n}` : `${cp} (${k + 1} of ${n})`];
    const left = ends[k] - tcur;
    bits.push(left >= 0 ? `${hms(left, true)} left for ${cp}` : `${hms(-left, true)} over for ${cp}`);
    if (k > 0) bits.push(`${c.plan[k - 1].name} ${aheadText(c.splits[k - 1] - ends[k - 1])}`);
    return bits.join(' · ');
  }

  function setVal(id, text, cls) {
    const el = $(id);
    if (el.textContent !== text) el.textContent = text;
    el.classList.remove('pos', 'neg');
    if (cls) el.classList.add(cls);
  }

  function renderLive() {
    if (!server || !view || screen === 'list') {
      document.title = 'PaceMark';
      return;
    }
    const a = view;
    const t = now();
    const L = liveOf(a, t);
    const T = a.target_s;
    const st = a.status;
    const warnAt = Number(setting('warn_ratio', 0.8)) * T;
    const overAt = Number(setting('over_ratio', 1)) * T;
    const allDone = a.remaining <= 0;

    // --- current block
    let state;
    if (st === 'completed') state = 'completed';
    else if (st === 'break') state = 'break';
    else if (st === 'overhead') state = 'overhead';
    else if (allDone) state = 'done';
    else if (st === 'idle') state = 'idle';
    else if (L.tcur >= overAt) state = 'over';
    else if (L.tcur >= warnAt) state = 'warning';
    else state = 'neutral';
    const cur = $('current');
    if (cur.dataset.state !== state) cur.dataset.state = state;
    // while on pace, the accent fades from neutral toward the warning colour (see style.css)
    const pace = `${state === 'neutral' && warnAt > 0 ? Math.min(100, Math.round((100 * L.tcur) / warnAt)) : 0}%`;
    if (cur.style.getPropertyValue('--pace') !== pace) cur.style.setProperty('--pace', pace);

    // A saved label names the report; without one, its number does.
    const name = a.current.label || `Report #${a.current.index}`;
    const title = state === 'completed' ? 'Assignment completed'
      : allDone ? 'All reports graded'
        : name;
    setVal('cur-title', title);
    const badge = {
      completed: `Completed ${dateOf(a.completed_ts)}`, break: 'On break', overhead: 'Overhead',
      done: 'Nothing to grade', idle: 'Not timing',
      over: 'Over target', warning: 'Approaching target', neutral: 'On pace',
    }[state];
    setVal('cur-badge', badge);
    const timerText = hms(L.tcur, true);
    setVal('cur-timer', timerText);
    setVal('mini-timer', timerText);
    setVal('mini-of', allDone ? '' : `/ ${hms(T)}`);
    const parts = !allDone && st !== 'completed' && hasParts(a.current);
    setVal('mini-title', parts ? `${title} · ${a.current.plan[Math.min(a.current.splits.length, a.current.plan.length - 1)].name}` : title);
    const mini = $('minibar');
    if (mini.dataset.state !== state) mini.dataset.state = state;
    if (mini.style.getPropertyValue('--pace') !== pace) mini.style.setProperty('--pace', pace);
    updateMini();
    $('cur-timer').classList.toggle('timer-long', timerText.length > 5);
    setVal('cur-of', allDone ? '' : `of ${hms(T)}`);
    renderRing(L.tcur, T, warnAt, overAt, allDone);
    renderCpMarks(a, L.tcur, T, allDone || st === 'completed');

    let sub = '';
    if (state === 'completed') sub = '';
    else if (state === 'break') sub = `${name} paused at ${hms(L.tcur, true)} · Finish is disabled until you resume`;
    else if (state === 'overhead') {
      sub = allDone ? 'All reports graded · overhead is recorded separately'
        : `${name} on hold at ${hms(L.tcur, true)} · Finish is disabled until you end overhead`;
    }
    else if (state === 'done') sub = 'No report in progress';
    else if (state === 'idle') {
      sub = a.current.active_s_at_mark > 0
        ? `Session ended. ${name} continues from ${hms(L.tcur, true)} on Start session.`
        : `Start a session to begin timing report #${a.current.index}.`;
    } else if (parts) sub = partLine(a, name, L.tcur);
    else if (L.tcur >= T) sub = `${hmsSigned(L.tcur - T, true)} over target ${hms(T)}`;
    else sub = `${hms(T - L.tcur, true)} left of ${hms(T)} target`;
    setVal('cur-sub', sub);
    if (st === 'break') setVal('break-timer', hms(L.breakCur, true));
    if (st === 'overhead') setVal('overhead-timer', hms(L.ohCur, true));

    // --- headline numbers
    setVal('s-graded', `${a.graded} / ${a.n_total}`);
    $('s-graded-meter').style.width = (a.n_total > 0 ? Math.min(100, (100 * a.graded) / a.n_total) : 0).toFixed(1) + '%';
    setVal('s-remaining', String(Math.max(0, a.remaining)));
    const bal = Math.round(L.balance);
    setVal('s-balance', hmsSigned(L.balance), bal > 0 ? 'pos' : bal < 0 ? 'neg' : '');
    setVal('s-balance-n', bal > 0 ? 'ahead of target' : bal < 0 ? 'behind target' : 'on target');

    // Mean active time of this session's finished reports. It covers the session only,
    // because the mean for the whole assignment already appears as the pace under Projected left.
    const sessReports = a.reports.filter((r) => r.session_id === a.stats.session_id);
    setVal('s-avg', sessReports.length ? hms(sessReports.reduce((s, r) => s + r.active_s, 0) / sessReports.length) : '--:--');
    setVal('s-avg-n', sessReports.length
      ? `${sessReports.length} report${sessReports.length === 1 ? '' : 's'}`
      : 'no reports finished this session');

    setVal('s-proj', allDone ? '—' : hms(L.projLeft));
    let basis;
    if (allDone) basis = 'all reports graded';
    else if (a.pace_basis === 'assignment') basis = `at ${hms(a.pace_s)} per report`;
    else if (a.pace_basis === 'historical') basis = `history-based pace ${hms(a.pace_s)} (fewer than 3 reports)`;
    else basis = 'based on target (fewer than 3 reports)';
    setVal('s-proj-n', basis);
    $('s-proj-n').title = basis;
    setVal('s-eta', allDone || st === 'completed' ? '—' : clockWithDay(L.eta));

    // --- deviation and elapsed, from the server's statistics
    devCell('d-session', a.stats.session, false);
    devCell('d-assign', a.stats.assignment, false);
    devCell('d-hist', a.stats.historical, true);

    setVal('e-wall', hms(L.wall, true));
    setVal('e-ontask', hms(L.onTask, true));
    setVal('e-active', hms(L.active, true));
    // Time added by correcting a report's elapsed time is not in the wall-clock time, so say how much there is.
    const added = a.closed.added_s || 0;
    setVal('e-active-n', added >= 1 ? `report time only · ${hms(added)} added by correction` : 'report time only');
    setVal('e-overhead', hms(L.ovh, true));
    const oc = a.closed.overhead_count;
    const share = L.onTask >= 1 && L.ovh > 0 ? ` · ${Math.round((100 * L.ovh) / L.onTask)} % of on task` : '';
    setVal('e-overhead-n', `${oc} segment${oc === 1 ? '' : 's'}${share}`);
    setVal('e-breaks', hms(L.brk, true));
    $('e-st-active').style.flexGrow = Math.max(0, L.active);
    $('e-st-overhead').style.flexGrow = Math.max(0, L.ovh);
    $('e-st-break').style.flexGrow = Math.max(0, L.brk);
    const bc = a.closed.break_count;
    setVal('e-breaks-n', `${bc} break${bc === 1 ? '' : 's'}`);
    if (a.sessions.length) {
      const sid = a.stats.session_id;
      const nrep = a.reports.filter((r) => r.session_id === sid).length;
      setVal('e-session', hms(L.sessWall, true));
      setVal('e-session-n', `#${sid}${a.open_session ? '' : ' (ended)'} · ${nrep} report${nrep === 1 ? '' : 's'} · breaks ${hms(L.sessBreak, true)}` +
        (L.sessOverhead > 0 ? ` · overhead ${hms(L.sessOverhead, true)}` : ''));
    } else {
      setVal('e-session', '—');
      setVal('e-session-n', 'no session yet');
    }

    const ob = $('open-break-dur');
    if (ob) ob.textContent = hms(L.breakCur, true);
    const oo = $('open-overhead-dur');
    if (oo) oo.textContent = hms(L.ohCur, true);

    // --- tab title
    document.title = st === 'completed' ? `${a.name}: completed`
      : st === 'break' ? `Break ${hms(L.breakCur, true)} · ${a.name}`
        : st === 'overhead' ? `Overhead ${hms(L.ohCur, true)} · ${a.name}`
        : st === 'running' && !allDone ? `${hms(L.tcur, true)} · #${a.current.index} · ${a.name}`
          : a.name;

    if (st === 'running') checkCue(a, L.tcur);
  }

  // ------------------------------------------------------------------ tick: refresh the display, detect sleep, write the heartbeat
  function tick() {
    const wall = Date.now();
    const jump = wall - lastTick;
    lastTick = wall;
    if (jump > SLEEP_JUMP_MS && view && view.open_session && !gapPending) {
      // If input had already stopped before the sleep, the time away started then. showGap() clears
      // idleAway, so the idle check doesn't ask about the same gap again.
      const prev = idleAway && idleAway.startMs < now() - jump ? idleAway.startMs : now() - jump;
      const le = view.last_event;
      const usePrev = !le || prev > le.ts_ms;
      showGap({
        startMs: usePrev ? prev : le.ts_ms,
        startIso: usePrev ? isoLocal(prev) : le.timestamp,
        kind: 'sleep',
      });
    }
    if (wall - lastBeat >= HEARTBEAT_MS) writeHeartbeat();
    updateBreakCheck();
    renderLive();
  }

  // ------------------------------------------------------------------ modals
  function openComplete() {
    const a = view;
    if (!a || a.status === 'completed') return;
    const body = $('complete-body');
    const acts = $('complete-actions');
    const nAside = (a.aside || []).length;
    const sess = (a.open_session ? '<p class="muted">The current session will be ended.</p>' : '')
      + (nAside ? `<p><strong>${nAside} report${nAside === 1 ? ' is' : 's are'} still set aside</strong> and will not count as graded.</p>` : '');
    if (a.remaining > 0) {
      body.innerHTML = `<p><strong>${a.remaining} of ${a.n_total}</strong> reports have not been graded.</p>
        <p>Set N to the number graded (${a.graded}) so the summary reflects the work actually done, or keep N = ${a.n_total}.
        The assignment becomes read-only.</p>${sess}`;
      acts.innerHTML = `<button type="button" class="btn" data-close>Cancel</button>
        <button type="button" class="btn" data-complete="keep">Complete with N unchanged</button>
        <button type="button" class="btn btn-primary" data-complete="set"${a.graded >= 1 ? '' : ' disabled title="No reports graded"'}>Set N = ${a.graded} and complete</button>`;
    } else {
      body.innerHTML = `<p>All ${a.n_total} reports are graded. Completing writes the final CSVs and the summary; the assignment becomes read-only.</p>${sess}`;
      acts.innerHTML = `<button type="button" class="btn" data-close>Cancel</button>
        <button type="button" class="btn btn-primary" data-complete="keep">Complete assignment</button>`;
    }
    $('dlg-complete').showModal();
    const primary = acts.querySelector('.btn-primary:not([disabled])');
    if (primary) primary.focus();
  }

  // The trend popup opens as a modal on click, Enter or Space. Hovering the tile with a mouse shows the same
  // popup as a preview next to the tile: not modal, so the page and the keyboard shortcuts keep working,
  // and it closes when the pointer leaves the tile and the preview.
  let trendHoverTimer = 0;
  let trendLeaveTimer = 0;
  const trendPeeking = () => $('dlg-trend').open && !$('dlg-trend').matches(':modal');

  function openTrend(modal) {
    const d = $('dlg-trend');
    clearTimeout(trendHoverTimer);
    clearTimeout(trendLeaveTimer);
    if (!view || (!modal && dialogOpen())) return;
    if (d.open) {
      if (!modal || !trendPeeking()) return;
      d.close(); // a click on the tile turns the preview into the modal popup
    }
    renderTrend(view);
    d.classList.toggle('peek', !modal);
    if (modal) {
      d.style.top = '';
      d.style.left = '';
      d.showModal();
      return;
    }
    d.show();
    // below the tile if it fits, else above it, kept within the visible screen
    const r = $('s-avg-tile').getBoundingClientRect();
    const vw = document.documentElement.clientWidth;
    const vh = window.innerHeight;
    let top = r.bottom + 8;
    if (top + d.offsetHeight > vh - 8) top = r.top - 8 - d.offsetHeight;
    d.style.top = `${Math.max(8, Math.min(top, vh - 8 - d.offsetHeight))}px`;
    d.style.left = `${Math.max(8, Math.min(r.left, vw - 8 - d.offsetWidth))}px`;
  }

  function closeTrendPeek() {
    clearTimeout(trendHoverTimer);
    if (trendPeeking()) $('dlg-trend').close();
  }

  // ------------------------------------------------------------------ appearance, stored per browser (issue #7)
  function themeChoice() {
    const t = lsGet(LS_THEME, 'system');
    return t === 'light' || t === 'dark' ? t : 'system';
  }
  function applyTheme(t) {
    const root = document.documentElement;
    if (t === 'light' || t === 'dark') root.dataset.theme = t;
    else delete root.dataset.theme;
  }

  function openSettings() {
    if (!view) return;
    const a = view;
    const f = $('form-settings');
    const s = settings();
    $('settings-assignment').hidden = a.status === 'completed';
    f.name.value = a.name;
    f.course.value = a.course || '';
    f.n_total.value = a.n_total;
    f.n_total.min = Math.max(1, a.graded);
    f.target.value = hms(a.target_s);
    f.checkpoints.value = checkpointsText(a.checkpoints);
    f.warn_ratio.value = s.warn_ratio;
    f.over_ratio.value = s.over_ratio;
    f.gap_prompt_s.value = s.gap_prompt_s;
    f.audio_cue.checked = !!s.audio_cue;
    f.wake_lock.checked = !!s.wake_lock;
    f.idle_prompt_min.value = setting('idle_prompt_min', 10);
    f.break_check_min.value = setting('break_check_min', 5);
    f.break_check_tone.checked = !!setting('break_check_tone', false);
    showIdleSetting();
    readIdle().then(showIdleSetting); // in case support changed, for example a server restart
    f.theme.value = themeChoice();
    f.querySelectorAll('[aria-invalid]').forEach((el) => el.removeAttribute('aria-invalid'));
    $('settings-error').hidden = true;
    $('dlg-settings').showModal();
  }
  // The time-away setting only shows where the server can read idle time.
  function showIdleSetting() {
    show('idle-field', idleSupported);
    show('idle-note', idleSupported);
  }

  async function saveSettings(ev) {
    ev.preventDefault();
    const a = view;
    const f = $('form-settings');
    const errs = [];
    const bad = (el, msg) => { el.setAttribute('aria-invalid', 'true'); errs.push(msg); };
    f.querySelectorAll('[aria-invalid]').forEach((el) => el.removeAttribute('aria-invalid'));

    const param = {};
    if (a.status !== 'completed') {
      const name = f.name.value.trim();
      const course = f.course.value.trim();
      const n = Number(f.n_total.value);
      const tgt = parseDuration(f.target.value);
      if (!name) bad(f.name, 'Name is required.');
      if (!Number.isInteger(n) || n < 1) bad(f.n_total, 'N must be a whole number of at least 1.');
      else if (n < a.graded) bad(f.n_total, `N cannot be less than the number graded (${a.graded}).`);
      if (!(tgt > 0)) bad(f.target, 'Target must be mm:ss and greater than zero.');
      if (name && name !== a.name) param.name = name;
      if (course !== (a.course || '')) param.course = course;
      if (Number.isInteger(n) && n !== a.n_total) param.n_total = n;
      if (tgt > 0 && tgt !== a.target_s) param.target_s = tgt;
      const cps = parseCheckpoints(f.checkpoints.value, tgt > 0 ? tgt : a.target_s);
      if (cps.error) bad(f.checkpoints, cps.error);
      else if (JSON.stringify(cps.list) !== JSON.stringify(copyPlan(a.checkpoints))) param.checkpoints = cps.list;
    }
    const warn = Number(f.warn_ratio.value);
    const over = Number(f.over_ratio.value);
    const gap = Number(f.gap_prompt_s.value);
    if (!(warn > 0 && warn <= 5)) bad(f.warn_ratio, 'Warning ratio must be between 0 and 5.');
    if (!(over > 0 && over <= 5)) bad(f.over_ratio, 'Over ratio must be between 0 and 5.');
    if (warn > 0 && over > 0 && warn > over) bad(f.warn_ratio, 'Warning ratio cannot exceed the over ratio.');
    if (!(Number.isInteger(gap) && gap >= 5)) bad(f.gap_prompt_s, 'Gap prompt must be a whole number of seconds (at least 5).');
    const idleOn = !$('idle-field').hidden;
    const idleMin = Number(f.idle_prompt_min.value);
    const breakMin = Number(f.break_check_min.value);
    const wholeMin = (v) => f[v].value.trim() !== '' && Number.isInteger(Number(f[v].value)) && Number(f[v].value) >= 0;
    if (idleOn && !wholeMin('idle_prompt_min')) bad(f.idle_prompt_min, 'Time away must be a whole number of minutes (0 turns it off).');
    if (!wholeMin('break_check_min')) bad(f.break_check_min, 'Break check must be a whole number of minutes (0 turns it off).');
    const errEl = $('settings-error');
    if (errs.length) {
      errEl.textContent = errs.join(' ');
      errEl.hidden = false;
      return;
    }
    const s = settings();
    const ui = {};
    if (warn !== s.warn_ratio) ui.warn_ratio = warn;
    if (over !== s.over_ratio) ui.over_ratio = over;
    if (gap !== s.gap_prompt_s) ui.gap_prompt_s = gap;
    if (f.audio_cue.checked !== !!s.audio_cue) ui.audio_cue = f.audio_cue.checked;
    if (f.wake_lock.checked !== !!s.wake_lock) ui.wake_lock = f.wake_lock.checked;
    if (idleOn && idleMin !== setting('idle_prompt_min', 10)) ui.idle_prompt_min = idleMin;
    if (breakMin !== setting('break_check_min', 5)) ui.break_check_min = breakMin;
    if (f.break_check_tone.checked !== !!setting('break_check_tone', false)) ui.break_check_tone = f.break_check_tone.checked;
    if (Object.keys(ui).length) {
      try {
        const r = await apiPost('/api/settings', ui);
        if (!r.ok) {
          errEl.textContent = r.body.error || `Could not save settings (${r.status}).`;
          errEl.hidden = false;
          return;
        }
      } catch (e) {
        setOnline(false);
        errEl.textContent = 'Server not reachable; display settings were not saved.';
        errEl.hidden = false;
        return;
      }
      if (server && server.settings) Object.assign(server.settings, ui); // don't wait for the next poll
      if (ui.audio_cue || ui.break_check_tone) ensureAudio(true);
    }
    if (Object.keys(param).length) sendEvent('PARAM_CHANGED', param);
    const theme = f.theme.value || 'system';
    const themeChanged = theme !== themeChoice();
    if (themeChanged) {
      lsSet(LS_THEME, theme);
      applyTheme(theme);
    }
    $('dlg-settings').close();
    if (Object.keys(ui).length || Object.keys(param).length || themeChanged) toast('Settings saved');
  }

  // ------------------------------------------------------------------ list-screen actions
  async function createAssignment(ev) {
    ev.preventDefault();
    const f = $('form-create');
    const errEl = $('create-error');
    const errs = [];
    f.querySelectorAll('[aria-invalid]').forEach((el) => el.removeAttribute('aria-invalid'));
    const bad = (el, msg) => { el.setAttribute('aria-invalid', 'true'); errs.push(msg); };
    const name = f.name.value.trim();
    const course = f.course.value.trim();
    const nText = f.n_total.value.trim();
    const n = Number(nText);
    const tgt = parseDuration(f.target.value);
    if (!name) bad(f.name, 'Name is required.');
    if (!nText || !Number.isInteger(n) || n < 1) bad(f.n_total, 'Number of reports must be a whole number of at least 1.');
    if (!(tgt > 0)) bad(f.target, 'Target must be mm:ss (for example 15:00) and greater than zero.');
    const cps = parseCheckpoints(f.checkpoints.value, tgt);
    if (cps.error) {
      bad(f.checkpoints, cps.error);
      $('create-parts').open = true;
    }
    if (errs.length) {
      errEl.textContent = errs.join(' ');
      errEl.hidden = false;
      return;
    }
    errEl.hidden = true;
    const body = { name, course, n_total: n, target_s: tgt, ts_ms: Math.round(now()) };
    if (cps.list.length) body.checkpoints = cps.list;
    try {
      const r = await apiPost('/api/assignments', body);
      if (!r.ok) {
        errEl.textContent = r.body.error || `Could not create the assignment (${r.status}).`;
        errEl.hidden = false;
        return;
      }
    } catch (e) {
      setOnline(false);
      errEl.textContent = 'Server not reachable. Start python3 grader.py and try again.';
      errEl.hidden = false;
      return;
    }
    f.reset();
    f.target.value = '15:00';
    $('create-parts').open = false;
    screen = 'tracker';
    render();
    toast(`Created “${name}”. Press Start session when you begin.`);
  }

  async function activate(id) {
    const r = await apiCall('/api/activate', { assignment_id: id });
    if (r) {
      screen = 'tracker';
      render();
    }
  }

  async function importCsv(file) {
    let text;
    try {
      text = await file.text();
    } catch (e) {
      toast('Could not read the file', 'error');
      return;
    }
    const r = await apiCall('/api/import', { csv: text });
    if (r) toast(`Imported ${r.body.imported || 'assignment'}`);
  }

  // ------------------------------------------------------------------ input handling
  function isTextField(el) {
    if (!el || !el.tagName) return false;
    if (el.isContentEditable || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') return true;
    if (el.tagName !== 'INPUT') return false;
    return !['button', 'checkbox', 'radio', 'submit', 'reset', 'file', 'range', 'color'].includes(el.type);
  }
  const dialogOpen = () => !!document.querySelector('dialog:modal'); // not the trend preview, which isn't modal

  function onKeyDown(e) {
    ensureAudio();
    if (dialogOpen()) return; // Dialogs use the browser's own keys. Esc closes them, except the gap dialog, which can't be dismissed.
    if (screen !== 'tracker' || !view || $('screen-tracker').hidden) return;
    const tgt = e.target;

    if (isTextField(tgt)) {
      const field = FIELD_OF[tgt.id];
      if (e.key === 'Escape') {
        if (tgt.dataset && tgt.dataset.edit) return; // inline label edit handles its own Esc
        e.preventDefault();
        tgt.blur(); // unsaved text stays as a draft, still marked by ✓
      } else if (e.key === 'Enter' && !e.isComposing && field) {
        e.preventDefault(); // Enter saves the field; a second Enter, outside it, finishes the report
        if (e.repeat) return;
        if (tgt.readOnly) editField(field);
        else saveField(field);
      }
      return;
    }
    if (e.altKey) return;
    const mod = e.ctrlKey || e.metaKey;
    if (mod && !e.shiftKey && (e.key === 'z' || e.key === 'Z')) {
      e.preventDefault();
      if (!e.repeat) doUndo();
      return;
    }
    if (mod) return;
    if (e.key === 'Escape') {
      $('export-menu').hidden = true;
      closeTrendPeek();
      return;
    }
    if ((e.key === 'Enter' || e.key === ' ') && tgt.id === 's-avg-tile') {
      e.preventDefault(); // on the focused tile, Enter and Space open its popup instead of finishing or pausing
      if (!e.repeat) openTrend(true);
      return;
    }
    if (e.key === 'Enter') {
      e.preventDefault(); // also stops a focused button from being "clicked" a second time
      if (e.repeat) return;
      if (view.status === 'idle') doStart();
      else doFinish();
      return;
    }
    switch (e.key.toLowerCase()) {
      case ' ':
      case 'b':
        e.preventDefault(); // for Space, also stops a focused button from being "clicked"
        if (!e.repeat) doPauseToggle();
        break;
      case 'o':
        e.preventDefault();
        if (!e.repeat) doOverheadToggle();
        break;
      case 'c':
        if (hasParts(view.current) && view.status !== 'completed') {
          e.preventDefault();
          if (!e.repeat) doNextPart();
        }
        break;
      case 'l':
        if (view.status !== 'completed') {
          e.preventDefault();
          editField('label');
        }
        break;
      default:
    }
  }

  function onKeyUp(e) {
    // Buttons fire click on Space keyup, and the keydown handler has already handled Space.
    if (e.key === ' ' && !dialogOpen() && !isTextField(e.target) && screen === 'tracker') e.preventDefault();
  }

  function commitLabelEdit(inp, save) {
    const idx = Number(inp.dataset.edit);
    editingIdx = null;
    if (save && view) {
      const r = view.reports.find((x) => x.report_index === idx);
      const cur = r && r.label !== String(r.report_index) ? r.label : '';
      const val = inp.value.trim();
      if (r && val !== cur) {
        sendEvent('REPORT_LABELED', { report_index: idx, label: val });
        if (isErrorLabel(val)) toast(`Removed #${idx}: labelled "error", so it is not graded and its time counts as a break.`, null, 5000);
        return;
      }
    }
    if (view) renderReports(view);
  }

  function bind() {
    // Capture phase: these run before onKeyDown and the click handlers, and can stop them.
    document.addEventListener('keydown', onInputWhileAway, true);
    document.addEventListener('keyup', onKeyUpWhileAway, true);
    document.addEventListener('pointerdown', onInputWhileAway, true);
    document.addEventListener('keydown', onKeyDown);
    // Browsers allow sound only after a user gesture, so unlock audio on clicks and taps as well as keys.
    document.addEventListener('pointerdown', () => ensureAudio(), true);
    $('btn-test-beep').addEventListener('click', () => { ensureAudio(true); beep(); });
    $('btn-test-tone').addEventListener('click', () => { ensureAudio(true); softTone(); });
    document.addEventListener('keyup', onKeyUp);
    document.addEventListener('pointerdown', ensureAudio);

    $('btn-finish').addEventListener('click', doFinish);
    $('btn-pause').addEventListener('click', () => (view && view.status === 'overhead' ? doOverheadToggle() : doPauseToggle()));
    $('mini-finish').addEventListener('click', doFinish);
    $('btn-next-part').addEventListener('click', doNextPart);
    $('mini-next').addEventListener('click', doNextPart);
    $('mini-pause').addEventListener('click', () => (view && view.status === 'overhead' ? doOverheadToggle() : doPauseToggle()));
    window.addEventListener('scroll', scheduleMini, { passive: true });
    window.addEventListener('resize', scheduleMini);
    // correcting the elapsed time: click the timer on the card or in the compact bar
    const curTimer = $('cur-timer');
    const timeInput = $('cur-timer-edit');
    curTimer.addEventListener('click', () => openTimeEdit(false));
    curTimer.addEventListener('keydown', (e) => {
      if (!canEditTime(view) || (e.key !== 'Enter' && e.key !== ' ')) return;
      e.preventDefault();
      e.stopPropagation(); // not Finish or Pause
      if (!e.repeat) openTimeEdit(false);
    });
    $('mini-timer').addEventListener('click', () => openTimeEdit(true));
    timeInput.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.isComposing) {
        e.preventDefault();
        e.stopPropagation();
        if (!e.repeat) saveTimeEdit();
      } else if (e.key === 'Escape') {
        e.preventDefault();
        e.stopPropagation();
        closeTimeEdit();
      }
    });
    timeInput.addEventListener('input', () => {
      timeInput.removeAttribute('aria-invalid');
      fitTimeEdit();
    });
    timeInput.addEventListener('blur', () => { if (timeEdit) closeTimeEdit(); });
    $('btn-overhead').addEventListener('click', doOverheadToggle);
    $('btn-aside').addEventListener('click', doSetAside);
    $('btn-start').addEventListener('click', doStart);
    $('btn-undo').addEventListener('click', doUndo);
    $('btn-end').addEventListener('click', doEndSession);
    $('btn-settings').addEventListener('click', openSettings);
    $('btn-assignments').addEventListener('click', () => { screen = 'list'; render(); refreshState(); });
    $('btn-back-tracker').addEventListener('click', () => { screen = 'tracker'; render(); });
    $('form-create').addEventListener('submit', createAssignment);
    $('form-settings').addEventListener('submit', saveSettings);
    $('import-file').addEventListener('change', (e) => {
      const file = e.target.files && e.target.files[0];
      if (file) importCsv(file);
      e.target.value = '';
    });

    Object.keys(FIELDS).forEach((key) => {
      const f = FIELDS[key];
      const inp = $(f.input);
      const btn = $(f.btn);
      inp.addEventListener('input', () => {
        if (!view) return;
        f.setDraft(inp.value);
        renderField(key);
      });
      inp.addEventListener('blur', () => { if (view) renderField(key); });
      inp.addEventListener('click', () => { if (inp.readOnly) editField(key); });
      btn.addEventListener('mousedown', (e) => e.preventDefault()); // keep focus in the field, so the mode doesn't flip mid-click
      btn.addEventListener('click', () => {
        if (!view) return;
        if (btn.dataset.mode === 'edit') editField(key);
        else saveField(key);
      });
    });
    $('break-reasons').addEventListener('click', (e) => {
      const b = e.target.closest('.chip');
      if (!b || !view || view.status !== 'break') return;
      const d = breakDraft();
      setSegDraft('break', { reason: d.reason === b.dataset.reason ? '' : b.dataset.reason });
      renderTracker();
    });
    $('overhead-reasons').addEventListener('click', (e) => {
      const b = e.target.closest('.chip');
      if (!b || !view || view.status !== 'overhead') return;
      const d = overheadDraft();
      setSegDraft('overhead', { reason: d.reason === b.dataset.reason ? '' : b.dataset.reason });
      renderTracker();
    });

    // export popover
    const menu = $('export-menu');
    $('btn-export').addEventListener('click', (e) => {
      e.stopPropagation();
      menu.hidden = !menu.hidden;
      $('btn-export').setAttribute('aria-expanded', String(!menu.hidden));
    });
    document.addEventListener('click', (e) => {
      if (!menu.hidden && !e.target.closest('.popover-wrap')) {
        menu.hidden = true;
        $('btn-export').setAttribute('aria-expanded', 'false');
      }
    });
    menu.addEventListener('click', (e) => {
      if (e.target.closest('a,button')) menu.hidden = true;
    });

    // delegated actions
    document.addEventListener('click', async (e) => {
      const el = e.target.closest('[data-action],[data-activate],[data-regen],[data-label-edit],[data-complete],[data-close],[data-gap],[data-pickup],[data-break-check],[data-break-remove],[data-remove-as]');
      if (!el) return;
      if (el.dataset.pickup) return doPickUp(Number(el.dataset.pickup));
      if (el.dataset.breakRemove) return openRemoveBreak(Number(el.dataset.breakRemove));
      if (el.dataset.removeAs) return removeBreak(el.dataset.removeAs);
      if (el.dataset.gap) return resolveGap(el.dataset.gap);
      if (el.dataset.breakCheck) return resolveBreakCheck(el.dataset.breakCheck);
      if (el.hasAttribute('data-close')) return el.closest('dialog').close();
      if (el.dataset.complete) {
        $('dlg-complete').close();
        sendEvent('ASSIGNMENT_COMPLETED', { set_n_to_graded: el.dataset.complete === 'set' });
        return;
      }
      if (el.dataset.activate) return activate(el.dataset.activate);
      if (el.dataset.regen) return apiCall('/api/summary', { assignment_id: el.dataset.regen }, 'Summary regenerated');
      if (el.dataset.labelEdit) {
        editingIdx = Number(el.dataset.labelEdit);
        renderReports(view);
        return;
      }
      switch (el.dataset.action) {
        case 'complete': return openComplete();
        case 'reveal-root': return apiCall('/api/reveal', {}, 'Opened the data folder');
        case 'reveal-assignment': return apiCall('/api/reveal', { assignment_id: view && view.id }, 'Opened the data folder');
        case 'to-list': screen = 'list'; render(); return undefined;
        default: return undefined;
      }
    });

    // inline label edit
    const rb = $('reports-body');
    rb.addEventListener('keydown', (e) => {
      const inp = e.target.closest('input[data-edit]');
      if (!inp) return;
      if (e.key === 'Enter') { e.preventDefault(); commitLabelEdit(inp, true); }
      if (e.key === 'Escape') { e.preventDefault(); commitLabelEdit(inp, false); }
    });
    rb.addEventListener('focusout', (e) => {
      const inp = e.target.closest('input[data-edit]');
      if (inp && editingIdx != null && inp.isConnected) commitLabelEdit(inp, true);
    });

    // The gap dialog must be answered. Other dialogs close on a backdrop click.
    // Chrome's close-watcher may ignore preventDefault on `cancel`, so the gap dialog also reopens on close while unanswered.
    const gapDlg = $('dlg-gap');
    gapDlg.addEventListener('cancel', (e) => e.preventDefault());
    gapDlg.addEventListener('keydown', (e) => { if (e.key === 'Escape') e.preventDefault(); });
    gapDlg.addEventListener('close', () => { if (gapPending) gapDlg.showModal(); });
    for (const id of ['dlg-complete', 'dlg-settings', 'dlg-remove-break']) {
      const d = $(id);
      d.addEventListener('click', (e) => { if (e.target === d) d.close(); });
    }
    $('dlg-remove-break').addEventListener('close', () => { removingBreak = null; });
    $('btn-breaks-all').addEventListener('click', () => {
      breaksAll = !breaksAll;
      if (view) renderBreaks(view);
    });

    // Session average tile: the trend popup
    const avgTile = $('s-avg-tile');
    const trendDlg = $('dlg-trend');
    const leaveTrend = (e) => {
      clearTimeout(trendHoverTimer);
      if (e.pointerType !== 'mouse' || !trendPeeking()) return;
      clearTimeout(trendLeaveTimer);
      trendLeaveTimer = setTimeout(closeTrendPeek, 250);
    };
    avgTile.addEventListener('click', () => openTrend(true));
    avgTile.addEventListener('pointerenter', (e) => {
      if (e.pointerType !== 'mouse') return; // touch and pen open it with a tap
      clearTimeout(trendLeaveTimer);
      if (!trendDlg.open && !dialogOpen()) trendHoverTimer = setTimeout(() => openTrend(false), 350);
    });
    avgTile.addEventListener('pointerleave', leaveTrend);
    trendDlg.addEventListener('pointerenter', () => clearTimeout(trendLeaveTimer));
    trendDlg.addEventListener('pointerleave', leaveTrend);
    trendDlg.addEventListener('click', (e) => { if (e.target === trendDlg && trendDlg.matches(':modal')) trendDlg.close(); });
    document.addEventListener('pointerdown', (e) => {
      if (trendPeeking() && !trendDlg.contains(e.target) && !avgTile.contains(e.target)) closeTrendPeek();
    });
    window.addEventListener('scroll', closeTrendPeek, { passive: true }); // the preview is placed next to the tile
    // Preview the appearance while Settings is open. Closing the dialog reapplies the stored choice,
    // which undoes the preview unless Save stored it first.
    $('form-settings').addEventListener('change', (e) => { if (e.target.name === 'theme') applyTheme(e.target.value); });
    $('dlg-settings').addEventListener('close', () => applyTheme(themeChoice()));

    document.addEventListener('visibilitychange', () => {
      if (document.visibilityState === 'visible') {
        tick();
        updateWakeLock();
        if (!queue.length) refreshState();
        pollIdle(); // coming back to this tab is input too
      }
    });
    window.addEventListener('pagehide', writeHeartbeat);
    window.addEventListener('online', () => (queue.length ? flush() : refreshState()));
  }

  // ------------------------------------------------------------------ compact bar (shown while the card's buttons are scrolled away)
  function updateMini() {
    const mini = $('minibar');
    const st = view && view.status;
    const acts = $('actions-running');
    let show = false;
    if (screen === 'tracker' && (st === 'running' || st === 'break' || st === 'overhead') && !acts.hidden) {
      const r = acts.getBoundingClientRect();
      const barBottom = mini.parentElement.getBoundingClientRect().bottom; // the toolbar, without the compact bar
      show = r.top + r.height / 2 < barBottom;
    }
    if (show) {
      const fin = $('btn-finish');
      const pause = $('btn-pause');
      const mf = $('mini-finish');
      const mp = $('mini-pause');
      mf.disabled = fin.disabled;
      mf.title = fin.title;
      const next = $('btn-next-part');
      const mn = $('mini-next');
      mn.hidden = next.hidden;
      mn.disabled = next.disabled;
      mn.title = next.title;
      if (mp.textContent !== pause.textContent) mp.textContent = pause.textContent;
      mp.disabled = pause.disabled;
      mp.title = pause.title;
      mp.classList.toggle('is-resume', pause.classList.contains('is-resume'));
      mp.classList.toggle('is-end-overhead', pause.classList.contains('is-end-overhead'));
    }
    if (mini.classList.contains('is-shown') !== show) {
      mini.classList.toggle('is-shown', show);
      mini.inert = !show;
    }
  }
  let miniFrame = 0;
  const scheduleMini = () => {
    if (!miniFrame) miniFrame = requestAnimationFrame(() => { miniFrame = 0; updateMini(); });
  };

  // ------------------------------------------------------------------ start-up
  async function init() {
    bind();
    const ok = await refreshState();
    if (!ok) {
      const cached = lsGet(LS_STATE, null);
      if (cached && cached.state) {
        server = cached.state;
        offset = Number(cached.offset) || 0;
        recomputeView();
      } else {
        $('loading').textContent = 'Server not reachable. Start python3 grader.py, then reload this page.';
      }
    }
    if (queue.length) await flush();
    if (server) checkGapOnLoad();
    if (!gapPending) writeHeartbeat();
    lastTick = Date.now();
    setInterval(tick, 250);
    setInterval(() => { if (!queue.length && !flushing && document.visibilityState === 'visible') refreshState(); }, POLL_MS);
    readIdle(); // is idle time available here?
    setInterval(pollIdle, IDLE_POLL_MS); // asks the server only while a report is timed
  }

  init();
})();
