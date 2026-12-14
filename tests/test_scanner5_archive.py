import gzip
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from scanner5_archive import (
    archive_hourly_universe_snapshot,
    hourly_archive_due,
    hourly_archive_path,
)


class HourlyUniverseArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = datetime(2026, 12, 14, 17, 23, tzinfo=ZoneInfo("Asia/Tehran"))

    def tearDown(self):
        self.temp.cleanup()

    def test_saves_every_active_symbol_and_full_ticker_payload_once_per_hour(self):
        tickers = {
            "PF_BTCUSD": {"last": "90000", "volume24h": "12"},
            "PF_ETHUSD": {"last": "3000", "volume24h": "99"},
        }
        result = archive_hourly_universe_snapshot(
            tickers, ["PF_BTCUSD", "PF_ETHUSD"], {"breadth": {"bull": 5}},
            root=self.root, now=self.now,
        )
        self.assertEqual(result["status"], "saved")
        path = hourly_archive_path(self.root, self.now)
        self.assertTrue(path.exists())
        self.assertFalse(hourly_archive_due(self.root, self.now))
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        self.assertEqual(payload["universe_count"], 2)
        self.assertEqual(payload["symbols"], ["PF_BTCUSD", "PF_ETHUSD"])
        self.assertEqual(payload["tickers"]["PF_BTCUSD"]["last"], "90000")
        self.assertEqual(payload["market_context"]["breadth"]["bull"], 5)
        again = archive_hourly_universe_snapshot(
            tickers, ["PF_BTCUSD", "PF_ETHUSD"], root=self.root, now=self.now,
        )
        self.assertEqual(again["status"], "already_saved")

    def test_incomplete_ticker_universe_is_not_marked_as_archived(self):
        result = archive_hourly_universe_snapshot(
            {"PF_BTCUSD": {"last": "90000"}},
            ["PF_BTCUSD", "PF_ETHUSD"], root=self.root, now=self.now,
        )
        self.assertEqual(result["status"], "deferred")
        self.assertEqual(result["missing_symbols"], ["PF_ETHUSD"])
        self.assertTrue(hourly_archive_due(self.root, self.now))

    def test_each_tehran_hour_has_a_distinct_archive_path(self):
        later = datetime(2026, 12, 14, 18, 1, tzinfo=ZoneInfo("Asia/Tehran"))
        self.assertNotEqual(
            hourly_archive_path(self.root, self.now),
            hourly_archive_path(self.root, later),
        )


if __name__ == "__main__":
    unittest.main()
