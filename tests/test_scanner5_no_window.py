import unittest
from unittest.mock import patch

import scanner
import scanner5_engine_1 as engine1
import scanner5_engine_2 as engine2
from scanner import Candle


class Scanner5NoWindowGateTests(unittest.TestCase):
    def _run_no_window(self, engine, timeframe, direction="BUY", rating="BUY",
                       start_offset_ms=30 * 60 * 1000, end_offset_ms=30 * 60 * 1000):
        now_ms = 2_000_000_000_000
        candles = [Candle(i * 60_000, 100, 101, 99, 100, 1000) for i in range(300)]
        cross = {"direction": direction, "time": now_ms - 60_000, "index": 299}
        session = {
            "status": "active",
            "active": True,
            "start_ms": now_ms - start_offset_ms,
            "end_ms": now_ms + end_offset_ms,
        }
        with patch.object(engine.time, "time", return_value=now_ms / 1000), \
             patch.object(engine.sc, "fetch_candles", return_value=candles), \
             patch.object(engine.sc, "last_closed_cross", return_value=cross), \
             patch.object(engine.sc, "calculate_technical_rating", return_value=rating):
            return engine._btc_gate({}, timeframe=timeframe, no_window_scan=session)

    def test_both_motors_scan_latest_cross_in_their_own_timeframe_without_window(self):
        for engine, timeframe in ((engine1, "1h"), (engine2, "30m")):
            with self.subTest(engine=engine.MOTOR_ID, timeframe=timeframe):
                gate, report = self._run_no_window(engine, timeframe, "BUY", "BUY")
                self.assertIsNotNone(gate)
                self.assertEqual(gate["direction"], "BUY")
                self.assertTrue(gate["no_window"])
                self.assertTrue(report["active"])
                self.assertEqual(report["mode"], "no_window")
                self.assertEqual(report["remaining_ms"], 30 * 60 * 1000)

    def test_no_window_pauses_when_btc_four_hour_rating_opposes_latest_cross(self):
        for engine, timeframe in ((engine1, "1h"), (engine2, "30m")):
            with self.subTest(engine=engine.MOTOR_ID, timeframe=timeframe):
                gate, report = self._run_no_window(engine, timeframe, "BUY", "SELL")
                self.assertIsNone(gate)
                self.assertFalse(report["active"])
                self.assertIn("Technical Rating alignment", report["reason"])

    def test_no_window_expires_after_one_hour_without_fetching_market_data(self):
        now_ms = 2_000_000_000_000
        session = {"status": "active", "active": True,
                   "start_ms": now_ms - 60 * 60 * 1000,
                   "end_ms": now_ms - 1}
        for engine, timeframe in ((engine1, "1h"), (engine2, "30m")):
            with self.subTest(engine=engine.MOTOR_ID, timeframe=timeframe):
                with patch.object(engine.time, "time", return_value=now_ms / 1000), \
                     patch.object(engine.sc, "fetch_candles") as fetch:
                    gate, report = engine._btc_gate({}, timeframe=timeframe,
                                                    no_window_scan=session)
                self.assertIsNone(gate)
                self.assertIn("expired", report["reason"])
                fetch.assert_not_called()

    def test_active_window_is_paused_each_cycle_when_btc_four_hour_rating_flips(self):
        now_ms = 2_000_000_000_000
        candles = [Candle(i * 60_000, 100, 101, 99, 100, 1000) for i in range(300)]
        for engine, timeframe, key in (
            (engine1, "1h", "btc_scan_lifecycle"),
            (engine2, "30m", "btc_scan_lifecycle_30m"),
        ):
            state = {key: {
                "status": "active", "direction": "BUY",
                "cross_time_ms": now_ms - 60 * 60 * 1000,
                "cross_confirmed_ms": now_ms - 30 * 60 * 1000,
                "start_ms": now_ms - 10 * 60 * 1000,
                "end_ms": now_ms + 50 * 60 * 1000,
            }}
            with self.subTest(engine=engine.MOTOR_ID), \
                 patch.object(engine.time, "time", return_value=now_ms / 1000), \
                 patch.object(engine.sc, "fetch_candles", return_value=candles), \
                 patch.object(engine, "_newest_reversal_cross", return_value=None), \
                 patch.object(engine.sc, "calculate_technical_rating", return_value="SELL"):
                gate, report = engine._btc_gate(state, timeframe=timeframe,
                                                lifecycle_key=key)
            self.assertIsNone(gate)
            self.assertFalse(report["active"])
            self.assertIn("cycle paused", report["reason"])
            self.assertEqual(state[key]["status"], "active")
            self.assertEqual(report["remaining_ms"], 50 * 60 * 1000)


class Scanner5WindowReportTests(unittest.TestCase):
    def test_window_start_and_remaining_are_reported_for_both_engines(self):
        now_ms = 2_000_000_000_000
        for engine_id, key in ((1, "btc_scan_lifecycle"),
                               (2, "btc_scan_lifecycle_30m")):
            state = {key: {
                "status": "active", "start_ms": now_ms - 5 * 60 * 1000,
                "end_ms": now_ms + 55 * 60 * 1000,
            }}
            with patch.object(scanner.time, "time", return_value=now_ms / 1000):
                lines = scanner._window_report_lines(
                    state, engine_id, {"gate": {"active": True}}
                )
            joined = "\n".join(lines)
            self.assertIn("زمان شروع پنجره", joined)
            self.assertIn("زمان باقی‌مانده پنجره", joined)
            self.assertIn("باز و در حال اسکن", joined)

    def test_no_window_timer_is_reported_at_the_top_of_engine_report(self):
        now_ms = 2_000_000_000_000
        state = {"no_window_scan": {
            "status": "active", "start_ms": now_ms - 10 * 60 * 1000,
            "end_ms": now_ms + 50 * 60 * 1000,
        }}
        with patch.object(scanner.time, "time", return_value=now_ms / 1000):
            lines = scanner._window_report_lines(
                state, 1, {"gate": {"active": False, "reason": "waiting for BTC 4h Technical Rating alignment"}}
            )
        joined = "\n".join(lines)
        self.assertIn("اسکن بی‌پنجره فعال", joined)
        self.assertIn("زمان شروع اسکن بی‌پنجره", joined)
        self.assertIn("زمان باقی‌مانده", joined)
        self.assertIn("متوقف موقت", joined)

    def test_expired_no_window_does_not_hide_an_active_normal_window(self):
        now_ms = 2_000_000_000_000
        state = {
            "no_window_scan": {
                "status": "expired", "start_ms": now_ms - 2 * 60 * 60 * 1000,
                "end_ms": now_ms - 60 * 60 * 1000,
            },
            "btc_scan_lifecycle": {
                "status": "active", "start_ms": now_ms - 5 * 60 * 1000,
                "end_ms": now_ms + 55 * 60 * 1000,
            },
        }
        with patch.object(scanner.time, "time", return_value=now_ms / 1000):
            lines = scanner._window_report_lines(
                state, 1, {"gate": {"active": True}}
            )
        joined = "\n".join(lines)
        self.assertIn("زمان شروع پنجره", joined)
        self.assertIn("باز و در حال اسکن", joined)
        self.assertNotIn("اسکن بی‌پنجره پایان‌یافته", joined)


if __name__ == "__main__":
    unittest.main()
