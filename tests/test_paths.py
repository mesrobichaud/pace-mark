"""Data folder location (issue #4). It is the OS app data folder, never inside the code folder."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path, PureWindowsPath

from pacemark.paths import (
    APP_NAME, ENV_VAR, default_data_dir, has_data, legacy_data_notice, nested_data_notice,
    resolve_data_dir,
)

REPO = Path(__file__).resolve().parent.parent
HOME = Path("/home/u")


class DefaultDataDir(unittest.TestCase):
    def test_macos(self):
        self.assertEqual(default_data_dir("darwin", {}, HOME), HOME / "Library" / "Application Support" / APP_NAME)

    def test_windows_appdata(self):
        got = default_data_dir("win32", {"APPDATA": r"C:\Users\u\AppData\Roaming"}, HOME)
        self.assertEqual(PureWindowsPath(str(got)), PureWindowsPath(r"C:\Users\u\AppData\Roaming\PaceMark"))

    def test_windows_without_appdata(self):
        self.assertEqual(default_data_dir("win32", {}, HOME), HOME / "AppData" / "Roaming" / APP_NAME)

    def test_linux_xdg(self):
        self.assertEqual(default_data_dir("linux", {"XDG_DATA_HOME": "/data/xdg"}, HOME),
                         Path("/data/xdg") / APP_NAME)

    def test_linux_fallback_and_relative_xdg_ignored(self):
        expected = HOME / ".local" / "share" / APP_NAME
        self.assertEqual(default_data_dir("linux", {}, HOME), expected)
        self.assertEqual(default_data_dir("linux", {"XDG_DATA_HOME": "rel/path"}, HOME), expected)
        self.assertEqual(default_data_dir("freebsd13", {}, HOME), expected)

    def test_default_is_never_inside_the_code_folder(self):
        for platform in ("darwin", "win32", "linux"):
            d = default_data_dir(platform).resolve()
            self.assertNotEqual(d, REPO)
            self.assertNotIn(REPO, d.parents, f"{platform}: {d} is inside {REPO}")


class ResolveDataDir(unittest.TestCase):
    def test_cli_beats_env_beats_default(self):
        env = {ENV_VAR: "/from/env"}
        self.assertEqual(resolve_data_dir("/from/cli", env, "linux", HOME), Path("/from/cli"))
        self.assertEqual(resolve_data_dir(None, env, "linux", HOME), Path("/from/env"))
        self.assertEqual(resolve_data_dir(None, {}, "linux", HOME), HOME / ".local" / "share" / APP_NAME)

    def test_blank_values_ignored_and_tilde_expanded(self):
        self.assertEqual(resolve_data_dir(None, {ENV_VAR: "  "}, "linux", HOME),
                         HOME / ".local" / "share" / APP_NAME)
        self.assertEqual(resolve_data_dir("~/marking", {}, "linux", HOME), Path.home() / "marking")


class LegacyNotice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.legacy, self.new = root / "repo" / "data", root / "appdata" / APP_NAME

    def tearDown(self):
        self.tmp.cleanup()

    def test_no_notice_without_legacy_data(self):
        self.assertIsNone(legacy_data_notice(self.legacy, self.new))  # missing
        self.legacy.mkdir(parents=True)
        (self.legacy / "settings.json").write_text("{}")
        self.assertIsNone(legacy_data_notice(self.legacy, self.new))  # settings only, no assignments

    def test_notice_when_legacy_holds_data_and_nothing_moves(self):
        a = self.legacy / "2026-11-21_lab"
        a.mkdir(parents=True)
        (a / "2026-11-21_lab_events.csv").write_text("event_id\n")
        self.assertTrue(has_data(self.legacy))
        msg = legacy_data_notice(self.legacy, self.new)
        self.assertIn(str(self.legacy), msg)
        self.assertIn(f"--data-dir {self.legacy}", msg)
        self.assertTrue((a / "2026-11-21_lab_events.csv").exists())
        self.assertFalse(self.new.exists())

    def test_no_notice_when_legacy_is_in_use(self):
        self.legacy.mkdir(parents=True)
        (self.legacy / "assignments.csv").write_text("assignment_id\n")
        self.assertIsNone(legacy_data_notice(self.legacy, self.legacy))


class NestedNotice(unittest.TestCase):
    def test_data_folder_moved_inside(self):
        with tempfile.TemporaryDirectory() as t:
            chosen = Path(t) / APP_NAME
            (chosen / "data").mkdir(parents=True)
            self.assertIsNone(nested_data_notice(chosen))  # empty nested folder
            (chosen / "data" / "assignments.csv").write_text("assignment_id\n")
            self.assertIn("one level too deep", nested_data_notice(chosen))
            (chosen / "assignments.csv").write_text("assignment_id\n")  # real data at the top level wins
            self.assertIsNone(nested_data_notice(chosen))


if __name__ == "__main__":
    unittest.main()
