import fcntl
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime
from datetime import time as daily_time
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import history
import update_rules
from common import Config
from run import next_daily, retry_delay


class UpdaterTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.config = Config(
            Path(self.directory.name),
            "sing-box",
            ("source-a", "source-b"),
            10,
            1,
            2,
            0,
            1,
            (1, 2, 3),
            ZoneInfo("Asia/Shanghai"),
            daily_time(4, 30),
            Path(self.directory.name) / "state",
        )
        self.config.rules.write_bytes(b"old usable rules")

    def tearDown(self):
        self.directory.cleanup()

    def assert_clean(self):
        self.assertEqual(list(self.config.data_dir.glob(".adblock-updater-*")), [])

    def test_download_failure_keeps_rules_and_backup(self):
        backup = self.config.rules.with_suffix(".srs.bak")
        backup.write_bytes(b"previous backup")
        with patch.object(update_rules, "command", side_effect=RuntimeError("DNS failed")):
            self.assertEqual(update_rules.update(self.config), 1)
        self.assertEqual(self.config.rules.read_bytes(), b"old usable rules")
        self.assertEqual(backup.read_bytes(), b"previous backup")
        self.assert_clean()

    def test_invalid_primary_falls_back_and_backs_up_old_rules(self):
        sources = []

        def command(args, _timeout):
            if args[0] == "curl":
                sources.append(args[-3])
                Path(args[-1]).write_bytes(
                    b"bad" if args[-3] == "source-a" else b"new usable rules"
                )
            elif Path(args[3]).read_bytes() == b"bad":
                raise RuntimeError("invalid srs")

        self.config.rules.chmod(0o640)
        with patch.object(update_rules, "command", side_effect=command):
            self.assertEqual(update_rules.update(self.config), 0)
        self.assertEqual(sources, ["source-a", "source-b"])
        self.assertEqual(self.config.rules.read_bytes(), b"new usable rules")
        self.assertEqual(
            self.config.rules.with_suffix(".srs.bak").read_bytes(), b"old usable rules"
        )
        self.assertEqual(self.config.rules.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.config.rules.with_suffix(".srs.bak").stat().st_mode & 0o777, 0o640)
        self.assert_clean()

    def test_empty_download_never_replaces_rules(self):
        with patch.object(update_rules, "command"):
            self.assertEqual(update_rules.update(self.config), 1)
        self.assertEqual(self.config.rules.read_bytes(), b"old usable rules")
        self.assert_clean()

    def test_missing_rules_returns_failure_and_leaves_no_candidate(self):
        self.config.rules.unlink()
        with patch.object(update_rules, "command", side_effect=RuntimeError("offline")):
            self.assertEqual(update_rules.update(self.config), 1)
        self.assertFalse(self.config.rules.exists())
        self.assert_clean()

    def test_first_success_creates_readable_rules_without_backup(self):
        self.config.rules.unlink()

        def command(args, _timeout):
            if args[0] == "curl":
                Path(args[-1]).write_bytes(b"first usable rules")

        with patch.object(update_rules, "command", side_effect=command):
            self.assertEqual(update_rules.update(self.config), 0)
        self.assertEqual(self.config.rules.read_bytes(), b"first usable rules")
        self.assertEqual(self.config.rules.stat().st_mode & 0o777, 0o644)
        self.assertFalse(self.config.rules.with_suffix(".srs.bak").exists())
        self.assert_clean()

    def test_lock_excludes_concurrent_manual_update(self):
        with (self.config.data_dir / ".adblock-updater.lock").open("a") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with patch.object(update_rules, "command") as command:
                self.assertEqual(update_rules.update(self.config), update_rules.LOCK_BUSY)
                command.assert_not_called()
        with patch.object(update_rules, "command", side_effect=RuntimeError("offline")):
            self.assertEqual(update_rules.update(self.config), 1)

    def test_deadline_stops_before_any_download(self):
        with patch.object(update_rules.time, "monotonic", side_effect=[0, 11, 11]):
            with patch.object(update_rules, "command") as command:
                self.assertEqual(update_rules.update(self.config), 1)
                command.assert_not_called()
        self.assertEqual(self.config.rules.read_bytes(), b"old usable rules")
        self.assert_clean()

    def test_update_records_history_events(self):
        with patch.object(update_rules, "command", side_effect=RuntimeError("offline")):
            self.assertEqual(update_rules.update(self.config), 1)
        entries = history.events(self.config.state_dir)
        self.assertEqual(
            [entry["event"] for entry in entries],
            ["update_start", "source_failed", "source_failed", "update_failure"],
        )
        self.assertEqual(entries[1]["source"], "<invalid-url>")
        self.assertTrue(entries[-1]["rules_retained"])

    def test_timed_out_source_can_fall_back(self):
        def command(args, _timeout):
            if args[0] == "curl":
                if args[-3] == "source-a":
                    raise subprocess.TimeoutExpired(args, 1)
                Path(args[-1]).write_bytes(b"new usable rules")

        with patch.object(update_rules, "command", side_effect=command):
            self.assertEqual(update_rules.update(self.config), 0)


class SchedulingTests(unittest.TestCase):
    def test_daily_time_before_and_after_cutoff(self):
        zone = ZoneInfo("Asia/Shanghai")
        before = datetime(2026, 12, 3, 4, 29, tzinfo=zone)
        at = datetime(2026, 12, 3, 4, 30, tzinfo=zone)
        self.assertEqual(next_daily(before, daily_time(4, 30)), at)
        self.assertEqual(next_daily(at, daily_time(4, 30)).day, 4)
        end_of_year = datetime(2026, 12, 31, 23, 59, tzinfo=zone)
        self.assertEqual(
            next_daily(end_of_year, daily_time(4, 30)).date().isoformat(), "2027-01-01"
        )

    def test_retry_backoff_stays_at_final_interval(self):
        self.assertEqual(
            [retry_delay((30, 60, 120, 300, 1800), n) for n in (1, 2, 3, 4, 5, 100)],
            [30, 60, 120, 300, 1800, 1800],
        )

    def test_invalid_config_fails_clearly(self):
        for key, value in (
            ("TZ", "Missing/Zone"),
            ("UPDATE_TIME", "24:00"),
            ("RETRY_DELAYS_SECONDS", "0"),
            ("UPDATE_BUDGET_SECONDS", "-1"),
        ):
            with (
                self.subTest(key=key),
                patch.dict(
                    os.environ,
                    {"DOWNLOAD_URL_1": "https://rules.example.com/test.srs", key: value},
                    clear=True,
                ),
            ):
                with self.assertRaises(ValueError):
                    Config.load()


class SourceConfigTests(unittest.TestCase):
    def test_unconfigured_sources_fail_clearly(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaisesRegex(ValueError, "Configure at least one DOWNLOAD_URL_1"):
                Config.load()

    def test_default_timezone_with_an_explicit_source(self):
        with patch.dict(
            os.environ, {"DOWNLOAD_URL_1": "https://rules.example.com/test.srs"}, clear=True
        ):
            config = Config.load()
        self.assertEqual(config.timezone.key, "UTC")

    def test_custom_primary_and_fallback_override_defaults(self):
        with patch.dict(
            os.environ,
            {
                "DOWNLOAD_URL_1": "https://rules.example.com/primary.srs",
                "DOWNLOAD_URL_2": "https://rules.example.com/fallback.srs",
            },
            clear=True,
        ):
            config = Config.load()
        self.assertEqual(
            config.urls,
            ("https://rules.example.com/primary.srs", "https://rules.example.com/fallback.srs"),
        )

    def test_empty_primary_can_be_disabled_with_custom_fallback(self):
        with patch.dict(
            os.environ,
            {"DOWNLOAD_URL_1": "", "DOWNLOAD_URL_3": "https://rules.example.com/only.srs"},
            clear=True,
        ):
            self.assertEqual(Config.load().urls, ("https://rules.example.com/only.srs",))

    def test_all_sources_disabled_fails_clearly(self):
        with patch.dict(os.environ, {f"DOWNLOAD_URL_{i}": "" for i in range(1, 5)}, clear=True):
            with self.assertRaisesRegex(ValueError, "Configure at least one"):
                Config.load()


if __name__ == "__main__":
    unittest.main()
