"""Time away (issue #6): reading the computer's idle time, /api/idle, and the events the page
sends for an idle gap and for the "Still on break?" banner."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from pacemark import engine, idle
from pacemark.api import dispatch
from pacemark.store import Store
from tests.helpers import Log

# The structure of `ioreg -c IOHIDSystem -r -d 1 -k HIDIdleTime` on macOS, with most keys left out.
IOREG_SAMPLE = """\
+-o IOHIDSystem  <class IOHIDSystem, id 0x100000000, registered, matched, active, busy 0 (0 ms), retain 10>
    {
      "IOClass" = "IOHIDSystem"
      "HIDScrollCountMaxTimeDeltaBetween" = 600
      "IOProbeScore" = 0
      "HIDIdleTime" = 754321987654
      "HIDScrollCountIgnoreMomentumScrolls" = Yes
      "HIDParameters" = {"HIDClickTime"=500000000,"HIDKeyRepeat"=33333333}
    }
"""


class ParseIoregTests(unittest.TestCase):
    def test_reads_nanoseconds_as_seconds(self):
        self.assertAlmostEqual(idle.parse_ioreg(IOREG_SAMPLE), 754.321987654)

    def test_tree_drawing_prefix(self):
        # Without -r, ioreg prints the same lines behind "  | ".
        text = '  | {\n  |   "IOClass" = "IOHIDSystem"\n  |   "HIDIdleTime" = 1500000000\n  | }\n'
        self.assertAlmostEqual(idle.parse_ioreg(text), 1.5)

    def test_zero(self):
        self.assertEqual(idle.parse_ioreg('"HIDIdleTime" = 0'), 0.0)

    def test_missing_or_not_a_number(self):
        self.assertIsNone(idle.parse_ioreg(""))
        self.assertIsNone(idle.parse_ioreg('"IOClass" = "IOHIDSystem"'))
        self.assertIsNone(idle.parse_ioreg('"HIDIdleTime" = <00e1f50500000000>'))
        # Other keys whose names contain the same text don't count.
        self.assertIsNone(idle.parse_ioreg('"HIDIdleTimeOther" = 5'))


class WindowsTickTests(unittest.TestCase):
    def test_difference(self):
        self.assertEqual(idle.tick_diff_s(10_500, 10_000), 0.5)

    def test_wraps_at_32_bits(self):
        # GetTickCount64 has passed 2**32 ms; the 32-bit last-input count wrapped to a small value.
        self.assertEqual(idle.tick_diff_s(2**32 + 3_000, 1_000), 2.0)
        # The last input came just before the wrap.
        self.assertEqual(idle.tick_diff_s(2**32 + 1_000, 2**32 - 1_000), 2.0)


class IdleSecondsTests(unittest.TestCase):
    def test_unsupported_systems(self):
        for system in ("Linux", "FreeBSD", "Emscripten", "Java", ""):
            with self.subTest(system=system), mock.patch.object(idle.platform, "system", return_value=system):
                self.assertIsNone(idle.idle_seconds(system or None))

    def test_macos_reads_ioreg(self):
        done = subprocess.CompletedProcess(idle.IOREG_CMD, 0, stdout=IOREG_SAMPLE, stderr="")
        with mock.patch.object(idle.subprocess, "run", return_value=done) as run:
            self.assertAlmostEqual(idle.idle_seconds("Darwin"), 754.321987654)
        self.assertEqual(run.call_args[0][0][:3], ["ioreg", "-c", "IOHIDSystem"])

    def test_macos_failures_give_none(self):
        failures = [FileNotFoundError("ioreg"), subprocess.TimeoutExpired("ioreg", 3),
                    subprocess.CalledProcessError(1, "ioreg"), PermissionError()]
        for exc in failures:
            with self.subTest(exc=type(exc).__name__), mock.patch.object(idle.subprocess, "run", side_effect=exc):
                self.assertIsNone(idle.idle_seconds("Darwin"))
        empty = subprocess.CompletedProcess(idle.IOREG_CMD, 0, stdout="", stderr="")
        with mock.patch.object(idle.subprocess, "run", return_value=empty):
            self.assertIsNone(idle.idle_seconds("Darwin"))

    def test_reader_errors_and_bad_values_give_none(self):
        def boom():
            raise OSError("no user32")
        for reader in (boom, lambda: None, lambda: -1.0):
            with mock.patch.dict(idle.READERS, {"Windows": reader}):
                self.assertIsNone(idle.idle_seconds("Windows"))
        with mock.patch.dict(idle.READERS, {"Windows": lambda: 42}):
            self.assertEqual(idle.idle_seconds("Windows"), 42.0)

    def test_this_computer_never_raises(self):
        v = idle.idle_seconds()
        self.assertTrue(v is None or v >= 0)


class IdleApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def get(self, **kw):
        r = dispatch(self.store, "GET", "/api/idle", **kw)
        self.assertEqual(r.status, 200)
        return json.loads(r.body)

    def test_without_an_idle_reader_as_in_the_demo(self):
        self.assertEqual(self.get(), {"supported": False, "idle_s": None})

    def test_reader_with_no_reading(self):
        self.assertEqual(self.get(idle=lambda: None), {"supported": False, "idle_s": None})

    def test_reading(self):
        self.assertEqual(self.get(idle=lambda: 12.5), {"supported": True, "idle_s": 12.5})

    def test_settings_defaults(self):
        s = json.loads(dispatch(self.store, "GET", "/api/state").body)["settings"]
        self.assertEqual((s["idle_prompt_min"], s["break_check_min"], s["break_check_tone"]), (10, 5, False))
        dispatch(self.store, "POST", "/api/settings", {"idle_prompt_min": 0, "break_check_min": 15})
        s = json.loads(dispatch(self.store, "GET", "/api/state").body)["settings"]
        self.assertEqual((s["idle_prompt_min"], s["break_check_min"]), (0, 15))


class TimeAwayEventTests(unittest.TestCase):
    """The page records time away with existing events only. These check the results."""

    def test_idle_gap_classified_at_the_return_time(self):
        # Timing from 0; no input from 300 s; back at 1200 s; the answer comes at 1500 s, so the
        # page sends GAP_CLASSIFIED with the return time as its timestamp.
        log = Log(target_s=3600).at(0).add(engine.SESSION_START)
        log.at(1200).add(engine.GAP_CLASSIFIED, classification="break", gap_start=log.iso(300))
        log.at(2000).add(engine.REPORT_FINISHED)
        a = log.replay()
        self.assertAlmostEqual(a.reports[0].active_exact, 300 + 800)
        self.assertEqual(len(a.breaks), 1)
        self.assertAlmostEqual(a.breaks[0].duration(), 900)
        self.assertEqual(a.breaks[0].source, "gap")

    def test_idle_gap_counted_as_active_changes_nothing(self):
        log = Log(target_s=3600).at(0).add(engine.SESSION_START)
        log.at(1200).add(engine.GAP_CLASSIFIED, classification="active", gap_start=log.iso(300))
        log.at(2000).add(engine.REPORT_FINISHED)
        a = log.replay()
        self.assertAlmostEqual(a.reports[0].active_exact, 2000)
        self.assertEqual(a.breaks, [])

    def test_back_when_the_banner_appeared(self):
        # Break from 100 s; the banner appears at 400 s; the answer at 700 s sends BREAK_END with
        # the banner time, so 400 to 700 counts as report time.
        log = Log(target_s=3600).at(0).add(engine.SESSION_START)
        log.at(100).add(engine.BREAK_START)
        log.at(400).add(engine.BREAK_END, reason="personal")
        a = log.replay()
        a_t = a.t_cur(log.now + 300)
        self.assertAlmostEqual(a_t, 100 + 300)
        self.assertAlmostEqual(a.breaks[0].duration(), 300)
        self.assertEqual(a.breaks[0].reason, "personal")

    def test_store_accepts_a_break_end_in_the_past(self):
        with tempfile.TemporaryDirectory() as d:
            store = Store(Path(d))
            a = store.create_assignment("Lab", "", 5, 900, ts_ms=1_000_000)
            store.append_event(a.id, engine.SESSION_START, {}, ts_ms=1_000_000)
            store.append_event(a.id, engine.BREAK_START, {}, ts_ms=1_100_000)
            # Sent at 1 700 000 ms with the banner time, 1 400 000 ms.
            a, new = store.append_event(a.id, engine.BREAK_END, {}, ts_ms=1_400_000)
            self.assertTrue(new)
            self.assertAlmostEqual(a.breaks[0].duration(), 300)
            self.assertEqual(a.status, engine.RUNNING)
            self.assertAlmostEqual(a.t_cur(1_700), 100 + 300)


if __name__ == "__main__":
    unittest.main()
