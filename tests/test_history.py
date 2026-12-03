import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import history


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.state = Path(self.directory.name)
        self.zone = ZoneInfo("UTC")

    def tearDown(self):
        self.directory.cleanup()

    def test_url_redaction_drops_credentials_and_query(self):
        self.assertEqual(
            history.redact_url("https://user:secret@example.com:8443/rules.srs?token=abc#top"),
            "https://example.com:8443/rules.srs",
        )
        self.assertEqual(history.redact_url("rules.srs"), "<invalid-url>")
        self.assertEqual(history.redact_url("http://[broken"), "<invalid-url>")

    def test_events_are_appended_in_order_and_summarized(self):
        history.record(self.state, "startup", self.zone, sources=2)
        history.record(
            self.state, "update_success", self.zone, source="https://a.example/r.srs", bytes=10
        )
        history.record(self.state, "update_failure", self.zone, exit_code=1, rules_retained=True)
        entries = history.events(self.state)
        self.assertEqual(
            [entry["event"] for entry in entries],
            ["startup", "update_success", "update_failure"],
        )
        info = history.summary(self.state, self.state / "missing.srs")
        self.assertEqual(info["last_attempt"]["event"], "update_failure")
        self.assertEqual(info["last_success"]["event"], "update_success")
        self.assertFalse(info["rules"]["exists"])
        self.assertEqual(info["history"]["events"], 3)
        self.assertIsNotNone(info["history"]["since"])

    def test_malformed_lines_are_ignored(self):
        history.path(self.state).write_text(
            '{"event":"startup"}\nnot json\n[]\n{"missing":"event"}\n', encoding="utf-8"
        )
        self.assertEqual([entry["event"] for entry in history.events(self.state)], ["startup"])

    def test_history_is_trimmed_to_recent_lines(self):
        with patch.object(history, "MAX_BYTES", 1), patch.object(history, "KEEP_LINES", 2):
            for index in range(4):
                history.record(self.state, "startup", self.zone, index=index)
        entries = history.events(self.state)
        self.assertEqual([entry["index"] for entry in entries], [2, 3])


if __name__ == "__main__":
    unittest.main()
