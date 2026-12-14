import gzip
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from scanner5_archive import (
    archive_recommendations_hourly,
    build_recommendation_rows,
    hourly_archive_due,
    hourly_archive_path,
)


class RecommendationArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.now = datetime(2026, 12, 14, 17, 23, tzinfo=ZoneInfo("Asia/Tehran"))

    def tearDown(self):
        self.temp.cleanup()

    def test_archives_only_symbol_time_price_and_entry_setup(self):
        baskets = {
            "BUY": {
                "movers": [{"symbol": "PF_BTCUSD"}],
                "adx_er": [{"symbol": "PF_ETHUSD"}],
                "daily_movers": [],
            },
            "SELL": {
                "movers": [{"symbol": "PF_SOLUSD"}],
                "adx_er": [],
                "daily_movers": [],
            },
        }
        tickers = {
            "PF_BTCUSD": {"last": "90000", "volume24h": "12", "markPrice": "89900"},
            "PF_ETHUSD": {"last": "3000", "volume24h": "99"},
            "PF_SOLUSD": {"last": "150"},
        }
        rows = build_recommendation_rows(baskets, tickers, self.now)
        self.assertEqual(len(rows), 3)
        self.assertEqual(set(rows[0]), {"symbol", "timestamp", "price", "entry_setup"})
        self.assertEqual(rows[0]["price"], 90000.0)
        self.assertIn("BUY", rows[0]["entry_setup"])
        result = archive_recommendations_hourly(baskets, tickers, self.root, self.now)
        self.assertEqual(result["status"], "saved")
        path = hourly_archive_path(self.root, self.now)
        self.assertTrue(path.exists())
        self.assertFalse(hourly_archive_due(self.root, self.now))
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            payload = json.load(handle)
        self.assertEqual(len(payload), 3)
        self.assertTrue(all(set(row) == {"symbol", "timestamp", "price", "entry_setup"} for row in payload))
        again = archive_recommendations_hourly(baskets, tickers, self.root, self.now)
        self.assertEqual(again["status"], "already_saved")

    def test_missing_candidate_price_defers_instead_of_archiving_partial_list(self):
        baskets = {"BUY": {"movers": [{"symbol": "PF_BTCUSD"}, {"symbol": "PF_ETHUSD"}]}}
        result = archive_recommendations_hourly(
            baskets, {"PF_BTCUSD": {"last": "90000"}}, self.root, self.now
        )
        self.assertEqual(result["status"], "deferred")
        self.assertTrue(hourly_archive_due(self.root, self.now))

    def test_duplicate_symbol_sources_are_compacted_into_entry_setup(self):
        baskets = {"BUY": {
            "movers": [{"symbol": "PF_BTCUSD"}],
            "adx_er": [{"symbol": "PF_BTCUSD"}],
        }}
        rows = build_recommendation_rows(baskets, {"PF_BTCUSD": {"last": "100"}}, self.now)
        self.assertEqual(len(rows), 1)
        self.assertIn("6H_MOVERS", rows[0]["entry_setup"])
        self.assertIn("6H_ADX_ER", rows[0]["entry_setup"])

    def test_each_tehran_hour_has_a_distinct_archive_path(self):
        later = datetime(2026, 12, 14, 18, 1, tzinfo=ZoneInfo("Asia/Tehran"))
        self.assertNotEqual(hourly_archive_path(self.root, self.now),
                            hourly_archive_path(self.root, later))


if __name__ == "__main__":
    unittest.main()
