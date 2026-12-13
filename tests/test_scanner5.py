import tempfile
from datetime import datetime, timedelta
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import scanner
import scanner5_engine as engine
import scanner5_engine_1 as engine1
engine = engine1  # Test the active Motor 1 implementation; Motor 2 tests select engine2 explicitly.
import scanner5_engine_2 as engine2
import scanner5_continuous as continuous
import scanner5_display as display
from scanner5_continuous import TelegramControl


def sample_candles(count=300):
    return [
        scanner.Candle(
            i * 60_000,
            100.0 + i * 0.01,
            101.0 + i * 0.01,
            99.0 + i * 0.01,
            100.5 + i * 0.01,
            1000.0,
        )
        for i in range(count)
    ]


class Scanner5CryptoUniverseTests(unittest.TestCase):
    def test_instrument_universe_excludes_non_crypto_underlyings(self):
        instruments = {
            "instruments": [
                {"symbol": "PF_XBTUSD", "type": "flexible_futures", "underlying": "rr_xbtusd", "tradeable": True},
                {"symbol": "PF_BTCUSD", "type": "flexible_futures", "underlying": "rr_btcusd", "tradeable": True},
                {"symbol": "FF_SOLUSD_270326", "type": "futures_vanilla", "underlying": "rr_solusd", "tradeable": True},
                {"symbol": "PF_BRENTOILUSD", "type": "flexible_futures", "underlying": "rr_brentoilusd", "tradeable": True},
                {"symbol": "PF_GOOGLXUSD", "type": "flexible_futures", "underlying": "rr_googlxusd", "tradeable": True},
                {"symbol": "PF_EURUSD", "type": "flexible_futures", "underlying": "rr_eurusd", "tradeable": True},
                {"symbol": "PF_TRXUSD", "type": "flexible_futures", "underlying": "rr_trxusd", "tradeable": True},
            ]
        }
        assets = {"XXBT": {"aclass": "currency", "altname": "XBT"},
                  "SOL": {"aclass": "currency", "altname": "SOL"},
                  "TRX": {"aclass": "currency", "altname": "TRX"},
                  "GOOGLX": {"aclass": "tokenized_asset", "altname": "GOOGLX"},
                  "ZEUR": {"aclass": "currency", "altname": "EUR"}}
        with patch.object(scanner, "api", return_value=instruments) as futures_api:
            self.assertEqual(
                scanner.get_instruments(),
                ["FF_SOLUSD_270326", "PF_BTCUSD", "PF_TRXUSD", "PF_XBTUSD"],
            )
            futures_api.assert_called_once_with(scanner.INSTRUMENTS)


    def test_instrument_universe_matches_crypto_base_from_symbol_when_underlying_alias_differs(self):
        instruments = {
            "instruments": [
                {"symbol": "PF_XBTUSD", "type": "flexible_futures",
                 "underlying": "new_xbt_usd_alias", "tradeable": True},
                {"symbol": "FF_SOLUSD_270326", "type": "flexible_futures",
                 "underlying": "", "tradeable": True},
                {"symbol": "PF_AAPLXUSD", "type": "flexible_futures",
                 "underlying": "rr_aaplXusd", "tradeable": True},
                {"symbol": "PF_EURUSD", "type": "flexible_futures",
                 "underlying": "rr_eurusd", "tradeable": True},
            ]
        }
        assets = {
            "XXBT": {"aclass": "currency", "altname": "XBT"},
            "SOL": {"aclass": "currency", "altname": "SOL"},
            "AAPLX": {"aclass": "tokenized_asset", "altname": "AAPLx"},
            "ZEUR": {"aclass": "currency", "altname": "EUR"},
        }
        with patch.object(scanner, "api", return_value=instruments) as futures_api:
            self.assertEqual(
                scanner.get_instruments(),
                ["FF_SOLUSD_270326", "PF_XBTUSD"],
            )
            futures_api.assert_called_once_with(scanner.INSTRUMENTS)


    def test_instrument_universe_accepts_current_perpetual_contract_types(self):
        instruments = {
            "instruments": [
                {"symbol": "PF_XBTUSD", "type": "perpetual_inverse",
                 "underlying": "rr_xbtusd", "tradeable": True},
                {"symbol": "PF_ETHUSD", "type": "perpetual_vanilla",
                 "underlying": "rr_ethusd", "tradeable": True},
                {"symbol": "PF_OILUSD", "type": "perpetual_vanilla",
                 "underlying": "rr_oilusd", "tradeable": True},
            ]
        }
        assets = {
            "XXBT": {"aclass": "currency", "altname": "XBT"},
            "ETH": {"aclass": "currency", "altname": "ETH"},
        }
        with patch.object(scanner, "api", return_value=instruments) as futures_api:
            self.assertEqual(scanner.get_instruments(), ["PF_ETHUSD", "PF_XBTUSD"])
            futures_api.assert_called_once_with(scanner.INSTRUMENTS)


class Scanner5BTCWindowChartTests(unittest.TestCase):
    def test_window_report_reuses_full_signal_chart_renderer(self):
        candles = sample_candles(210)
        box = SimpleNamespace(
            created_index=205, bias=1, bar_high=110.0, bar_low=105.0
        )
        with patch.object(scanner, "fetch_candles", return_value=candles), \
             patch.object(display, "_smc_build_order_blocks",
                          side_effect=[[("internal", box)], []]), \
             patch.object(display, "make_chart") as render:
            result = display.make_btc_window_chart("btc-window.png")
        render.assert_called_once_with("PF_XBTUSD", "btc-window.png")
        self.assertEqual(result["kind"], "internal")
        self.assertEqual(result["bias"], 1)
        self.assertEqual(result["low"], 105.0)
        self.assertEqual(result["high"], 110.0)
        self.assertEqual(result["created_time"], candles[205].time)


class Scanner5SharedBasketStartupTests(unittest.TestCase):
    def test_first_cycle_bootstraps_both_directions_before_six_hour_cache_completes(self):
        tickers = {
            "PF_UP1": {"change24h": 8.0},
            "PF_UP2": {"change24h": 3.0},
            "PF_DOWN1": {"change24h": -9.0},
            "PF_DOWN2": {"change24h": -2.0},
        }
        baskets = scanner.build_shared_directional_baskets(
            engine1, {"complete": False, "metrics": {}, "pending": ["PF_WAIT"]},
            tickers,
        )
        self.assertEqual([x[0] for x in baskets["BUY"]["movers"]], ["PF_UP1", "PF_UP2"])
        self.assertEqual([x[0] for x in baskets["SELL"]["movers"]], ["PF_DOWN1", "PF_DOWN2"])
        self.assertTrue(baskets["BUY"]["movers"][0][2]["bootstrap_24h"])
        self.assertTrue(baskets["SELL"]["movers"][0][2]["bootstrap_24h"])

    def test_hourly_refresh_keeps_last_published_baskets_until_new_cache_is_complete(self):
        previous = {
            "BUY": {"movers": [
                {"symbol": "PF_OLD_BUY", "six_hour_change": 12.0}
            ], "adx_er": []},
            "SELL": {"movers": [
                {"symbol": "PF_OLD_SELL", "six_hour_change": -11.0}
            ], "adx_er": []},
        }
        baskets = scanner.build_shared_directional_baskets(
            engine1, {"complete": False, "metrics": {"PF_PARTIAL": {
                "six_hour_change": 99.0, "direction": "BUY"
            }}}, {"PF_NEW": {"change24h": 20.0}}, previous_rows=previous,
        )
        self.assertEqual([x[0] for x in baskets["BUY"]["movers"]], ["PF_OLD_BUY"])
        self.assertEqual([x[0] for x in baskets["SELL"]["movers"]], ["PF_OLD_SELL"])

    def test_complete_hourly_cache_replaces_bootstrap_with_ranked_six_hour_basket(self):
        metrics = {
            "PF_NEW": {"six_hour_change": 15.0, "direction": "BUY"},
            "PF_OLD": {"six_hour_change": 4.0, "direction": "BUY"},
        }
        previous = {"BUY": {"movers": [
            {"symbol": "PF_BOOTSTRAP", "six_hour_change": 25.0}
        ], "adx_er": []}}
        baskets = scanner.build_shared_directional_baskets(
            engine1, {"complete": True, "metrics": metrics}, {},
            previous_rows=previous,
        )
        self.assertEqual([x[0] for x in baskets["BUY"]["movers"]], ["PF_NEW", "PF_OLD"])

    def test_engine_retains_shared_basket_even_when_its_btc_gate_is_inactive(self):
        shared = {"directional_baskets": {
            "BUY": {"movers": [("PF_BUY", 5.0, {"six_hour_change": 5.0})], "adx_er": []},
            "SELL": {"movers": [("PF_SELL", -5.0, {"six_hour_change": -5.0})], "adx_er": []},
        }}
        with patch.object(engine1, "_btc_gate", return_value=(None, {"active": False})):
            state, signals, basket, funnel, gate = engine1.run_engine_cycle(
                {}, {}, shared_basket=shared
            )
        self.assertEqual(state["shared_directional_baskets"], shared["directional_baskets"])
        self.assertEqual(signals, [])
        self.assertFalse(gate["active"])


    def test_daily_movers_are_ranked_independently_for_both_directions(self):
        tickers = {
            **{f"PF_UP{i}": {"change24h": float(i)} for i in range(1, 7)},
            **{f"PF_UP{i}": {"last": str(100 + i), "open24h": "100"} for i in range(7, 13)},
            **{f"PF_DOWN{i}": {"change24h": -float(i)} for i in range(1, 7)},
            **{f"PF_DOWN{i}": {"last": str(100 - i), "open24h": "100"} for i in range(7, 13)},
            "PF_NONCRYPTO": {"change24h": 99.0},
        }
        allowed = set(tickers) - {"PF_NONCRYPTO"}
        baskets = scanner.build_shared_directional_baskets(
            engine1, {"complete": True, "metrics": {}}, tickers,
            allowed_symbols=allowed,
        )
        self.assertEqual(
            [x[0] for x in baskets["BUY"]["daily_movers"]],
            [f"PF_UP{i}" for i in range(12, 2, -1)],
        )
        self.assertEqual(
            [x[0] for x in baskets["SELL"]["daily_movers"]],
            [f"PF_DOWN{i}" for i in range(12, 2, -1)],
        )
        self.assertAlmostEqual(baskets["BUY"]["daily_movers"][0][2]["daily_change"], 12.0)
        self.assertAlmostEqual(baskets["SELL"]["daily_movers"][0][2]["daily_change"], -12.0)


class Scanner5DirectionalBasketDisplayTests(unittest.TestCase):
    def test_shared_snapshot_keeps_buy_and_sell_lists_separate_and_ranked(self):
        hour = 1_800_000_000_000
        state = {
            "six_hour_universe_cache": {"complete": True, "refresh_bucket_start_ms": hour, "metrics": {}},
            "directional_baskets_bucket_start_ms": hour,
            "directional_baskets": {
                "BUY": {
                    "movers": [{"rank": i + 1, "symbol": f"PF_BUY_{i}", "direction": "BUY", "six_hour_change": 1.0} for i in range(10)],
                    "adx_er": [{"rank": i + 1, "symbol": f"PF_BUY_ADX_{i}", "direction": "BUY", "adx": 25.0, "plus_di": 30.0, "minus_di": 10.0, "er": 0.5, "adx_er_score": 12.5} for i in range(10)],
                    "daily_movers": [{"rank": i + 1, "symbol": f"PF_BUY_DAILY_{i}", "direction": "BUY", "daily_change": 1.0} for i in range(10)],
                },
                "SELL": {
                    "movers": [{"rank": i + 1, "symbol": f"PF_SELL_{i}", "direction": "SELL", "six_hour_change": -1.0} for i in range(10)],
                    "adx_er": [{"rank": i + 1, "symbol": f"PF_SELL_ADX_{i}", "direction": "SELL", "adx": 25.0, "plus_di": 10.0, "minus_di": 30.0, "er": -0.5, "adx_er_score": 12.5} for i in range(10)],
                    "daily_movers": [{"rank": i + 1, "symbol": f"PF_SELL_DAILY_{i}", "direction": "SELL", "daily_change": -1.0} for i in range(10)],
                },
            },
        }
        active_symbols = [
            row["symbol"]
            for side in state["directional_baskets"].values()
            for source in ("movers", "adx_er", "daily_movers")
            for row in side[source]
        ]
        with patch.object(scanner, "get_instruments", return_value=active_symbols):
            cache, ranked = scanner.ensure_shared_directional_baskets(
                engine1, state, {}, now_ms=hour + 10_000
            )
        snapshot = state["last_baskets"]
        self.assertEqual(snapshot["direction"], "BOTH")
        self.assertEqual(snapshot["directions"]["BUY"]["movers"][0]["symbol"], "PF_BUY_0")
        self.assertEqual(snapshot["directions"]["SELL"]["movers"][0]["symbol"], "PF_SELL_0")
        self.assertEqual(snapshot["directions"]["BUY"]["adx_er"][0]["symbol"], "PF_BUY_ADX_0")
        self.assertEqual(snapshot["directions"]["SELL"]["adx_er"][0]["symbol"], "PF_SELL_ADX_0")
        self.assertEqual(snapshot["directions"]["BUY"]["daily_movers"][0]["symbol"], "PF_BUY_DAILY_0")
        self.assertEqual(snapshot["directions"]["SELL"]["daily_movers"][0]["symbol"], "PF_SELL_DAILY_0")
        self.assertEqual(snapshot["directions"]["BUY"]["movers"][0]["rank"], 1)
        self.assertEqual(snapshot["directions"]["SELL"]["movers"][0]["rank"], 1)



class Scanner5CompleteDirectionalBasketTests(unittest.TestCase):
    def test_incomplete_source_is_reported_without_blocking_valid_baskets(self):
        hour = 1_800_000_000_000
        metrics = {}
        instruments = []
        for direction in ("BUY", "SELL"):
            for i in range(10):
                symbol = f"PF_{direction}_{i}"
                instruments.append(symbol)
                positive = direction == "BUY"
                metrics[symbol] = {
                    "six_hour_change": float(i + 1) if positive else -float(i + 1),
                    "adx": 25.0, "plus_di": 30.0 if positive else 10.0,
                    "minus_di": 10.0 if positive else 30.0,
                    "er": 0.5 if positive else -0.5,
                    "score": 12.5, "direction": direction,
                }
        cache = {
            "complete": True, "refresh_bucket_start_ms": hour,
            "bucket_start_ms": hour, "metrics": metrics,
            "pending": [], "failed": [],
        }
        state = {"six_hour_universe_cache": cache}
        with (patch.object(scanner, "get_instruments", return_value=instruments),
              patch.object(engine1, "_refresh_six_hour_universe", return_value=cache),
              patch.object(scanner, "get_tickers", return_value={})):
            _, ranked = scanner.ensure_shared_directional_baskets(
                engine1, state, {}, now_ms=hour + 1_000
            )
        for direction in ("BUY", "SELL"):
            self.assertEqual(len(ranked[direction]["movers"]), 10)
            self.assertEqual(len(ranked[direction]["adx_er"]), 10)
            self.assertEqual(len(ranked[direction]["daily_movers"]), 0)
        self.assertTrue(any("daily_movers=0/10" in item
                            for item in state["directional_baskets_incomplete"]))
        self.assertFalse(state["six_hour_universe_cache"]["complete"])

    def test_incomplete_24h_snapshot_is_refreshed_before_publishing_daily_baskets(self):
        hour = 1_800_000_000_000
        metrics = {}
        instruments = []
        fresh_tickers = {}
        for direction in ("BUY", "SELL"):
            positive = direction == "BUY"
            for i in range(10):
                symbol = f"PF_{direction}_6H_{i}"
                instruments.append(symbol)
                metrics[symbol] = {
                    "six_hour_change": float(i + 1) if positive else -float(i + 1),
                    "adx": 25.0, "plus_di": 30.0 if positive else 10.0,
                    "minus_di": 10.0 if positive else 30.0,
                    "er": 0.5 if positive else -0.5,
                    "score": 12.5, "direction": direction,
                }
                daily_symbol = f"PF_{direction}_24H_{i}"
                instruments.append(daily_symbol)
                fresh_tickers[daily_symbol] = {
                    "change24h": float(i + 1) if positive else -float(i + 1)
                }
        cache = {
            "complete": True, "refresh_bucket_start_ms": hour,
            "bucket_start_ms": hour, "metrics": metrics,
            "pending": [], "failed": [],
        }
        state = {"six_hour_universe_cache": cache}
        with (patch.object(scanner, "get_instruments", return_value=instruments),
              patch.object(engine1, "_refresh_six_hour_universe", return_value=cache),
              patch.object(scanner, "get_tickers", return_value=fresh_tickers) as refresh):
            _, ranked = scanner.ensure_shared_directional_baskets(
                engine1, state, {}, now_ms=hour + 1_000
            )
        refresh.assert_called_once()
        for direction in ("BUY", "SELL"):
            self.assertEqual(len(ranked[direction]["movers"]), 10)
            self.assertEqual(len(ranked[direction]["adx_er"]), 10)
            self.assertEqual(len(ranked[direction]["daily_movers"]), 10)
        self.assertEqual(state["directional_baskets_incomplete"], [])
        self.assertTrue(state["six_hour_universe_cache"]["complete"])

    def test_each_direction_requires_all_six_complete_top_ten_lists(self):
        hour = 1_800_000_000_000
        state = {
            "six_hour_universe_cache": {"complete": True, "refresh_bucket_start_ms": hour, "metrics": {}},
            "directional_baskets_bucket_start_ms": hour,
            "directional_baskets": {
                "BUY": {"movers": [{"symbol": f"PF_BUY_{i}", "direction": "BUY", "six_hour_change": 1.0} for i in range(10)],
                        "adx_er": [{"symbol": f"PF_BUY_ADX_{i}", "direction": "BUY", "adx": 25.0, "plus_di": 30.0, "minus_di": 10.0, "er": 0.5, "adx_er_score": 12.5} for i in range(10)],
                        "daily_movers": [{"symbol": f"PF_BUY_DAILY_{i}", "direction": "BUY", "daily_change": 1.0} for i in range(10)]},
                "SELL": {"movers": [{"symbol": f"PF_SELL_{i}", "direction": "SELL", "six_hour_change": -1.0} for i in range(10)],
                         "adx_er": [{"symbol": f"PF_SELL_ADX_{i}", "direction": "SELL", "adx": 25.0, "plus_di": 10.0, "minus_di": 30.0, "er": -0.5, "adx_er_score": 12.5} for i in range(10)],
                         "daily_movers": [{"symbol": f"PF_SELL_DAILY_{i}", "direction": "SELL", "daily_change": -1.0} for i in range(10)]},
            },
        }
        active_symbols = [
            row["symbol"]
            for side in state["directional_baskets"].values()
            for source in ("movers", "adx_er", "daily_movers")
            for row in side[source]
        ]
        with patch.object(scanner, "get_instruments", return_value=active_symbols):
            cache, ranked = scanner.ensure_shared_directional_baskets(
                engine1, state, {}, now_ms=hour + 1_000
            )
        self.assertEqual(len(ranked["BUY"]["movers"]), 10)
        self.assertEqual(len(ranked["BUY"]["adx_er"]), 10)
        self.assertEqual(len(ranked["SELL"]["movers"]), 10)
        self.assertEqual(len(ranked["SELL"]["adx_er"]), 10)
        self.assertEqual(len(ranked["BUY"]["daily_movers"]), 10)
        self.assertEqual(len(ranked["SELL"]["daily_movers"]), 10)
        self.assertEqual(state["last_baskets"]["direction"], "BOTH")



class Scanner5ImpulseCrossTests(unittest.TestCase):
    def test_neutral_impulse_bar_cannot_confirm_signal_cross(self):
        candles = [scanner.Candle(1, 1, 1, 1, 1), scanner.Candle(2, 1, 1, 1, 1)]
        with patch.object(scanner, "impulse", return_value=([-1.0, 0.0], [-0.5, -0.1])):
            self.assertIsNone(scanner.last_closed_cross(candles))

    def test_active_impulse_buy_and_sell_crosses_are_confirmed(self):
        candles = [scanner.Candle(1, 1, 1, 1, 1), scanner.Candle(2, 1, 1, 1, 1)]
        with patch.object(scanner, "impulse", return_value=([0.5, 2.0], [1.0, 1.5])):
            self.assertEqual(scanner.last_closed_cross(candles)["direction"], "BUY")
        with patch.object(scanner, "impulse", return_value=([-0.5, -2.0], [-1.0, -1.5])):
            self.assertEqual(scanner.last_closed_cross(candles)["direction"], "SELL")


class Scanner5ImpulsePivotHelperTests(unittest.TestCase):
    def test_one_minute_impulse_signal_line_pivot_direction_in_both_motors(self):
        for motor in (engine1, engine2):
            self.assertTrue(motor._pivot_pattern([4.0, 2.0, 3.0, 2.0, 5.0], "BUY"))
            self.assertTrue(motor._pivot_pattern([1.0, 3.0, 2.0, 4.0, 1.0], "SELL"))
            self.assertFalse(motor._pivot_pattern([1.0, 2.0, 3.0, 4.0], "BUY"))
            self.assertEqual(motor._last_two_nonzero_slopes([1.0, 1.0, 2.0, 1.5]), [1, -1])
            # The 5m stage uses the same completed reversal, not merely its last slope.
            self.assertTrue(motor._pivot_pattern([4.0, 2.0, 3.0, 2.0, 5.0], "BUY"))
            self.assertTrue(motor._pivot_pattern([1.0, 3.0, 2.0, 4.0, 1.0], "SELL"))
            self.assertFalse(motor._pivot_pattern([1.0, 2.0, 3.0, 4.0], "BUY"))


class Scanner5EngineTests(unittest.TestCase):
    def setUp(self):
        self.candles = sample_candles()

    def patch_market(self, module=engine):
        stack = [
            patch.object(scanner, "fetch_candles", return_value=self.candles),
            patch.object(scanner, "last_closed_cross", return_value={
                "direction": "BUY",
                "time": int(time.time() * 1000) - 2 * 60 * 60 * 1000,
                "index": len(self.candles) - 1,
            }),
            patch.object(module, "_btc_smc_confirmation", return_value={"bias": 1, "box_low": 99.0, "box_high": 100.0}),
            patch.object(scanner, "send_text", return_value=True),
            patch.object(scanner, "get_instruments", return_value=[
                "PF_XBTUSD", "PF_XAUTUSD", "PF_TEST",
            ]),
            patch.object(scanner, "get_tickers", return_value={
                "PF_TEST": {"last":"110", "lastTime":"2026-12-12T16:00:00.000Z"}
            }),
            patch.object(module, "_refresh_six_hour_universe", return_value={
                "complete": True, "bucket_start_ms": 1, "failed": [],
                "metrics": {"PF_TEST": {
                    "six_hour_change": 10.0, "adx": 32.0, "plus_di": 28.0,
                    "minus_di": 12.0, "er": 0.5, "score": 16.0, "direction": "BUY"
                }}
            }),
            patch.object(module, "_regular_macd_direction", return_value="BUY"),
            patch.object(scanner, "impulse", return_value=([0.0] * 299 + [2.0], [1.0] * 300)),
            patch.object(module, "_macd_signal_line_12_26_9",
                         return_value=[None] * 296 + [4.0, 2.0, 3.0, 5.0]),
            patch.object(module, "_impulse_signal_line",
                         return_value=[None] * 296 + [4.0, 2.0, 3.0, 2.0, 5.0]),
        ]
        for item in stack:
            item.start()
            self.addCleanup(item.stop)

    def test_15m_macd_signal_line_slope_matches_signal_direction_in_both_motors(self):
        for motor in (engine1, engine2):
            self.assertEqual(motor._latest_slope_direction([1.0, 1.5, 2.0]), 1)
            self.assertEqual(motor._latest_slope_direction([2.0, 1.5, 1.0]), -1)
            self.assertEqual(motor._latest_slope_direction([1.0, 1.0]), 0)
            self.assertEqual(motor._latest_slope_direction([1.0]), 0)
            self.assertEqual(motor._latest_slope_direction([1.0, 2.0]), 1)
            self.assertNotEqual(motor._latest_slope_direction([2.0, 1.0]), 1)

    def test_btc_smc_requires_latest_aligned_box_and_live_price_outside_directional_edge(self):
        import scanner5_display as display
        candles = [
            scanner.Candle(0, 98, 99, 97, 98.5, 1),
            scanner.Candle(900_000, 99, 100, 98, 99.5, 1),
            scanner.Candle(1_800_000, 100, 102, 99, 101, 1),
        ]
        buy_box = SimpleNamespace(bias=1, created_index=1, bar_high=100, bar_low=98)
        with patch.object(display, "_smc_build_order_blocks",
                          side_effect=lambda cs, length, kind, return_latest:
                          [(kind, buy_box)] if kind == "internal" else []), \
             patch.object(scanner, "get_tickers",
                          return_value={"PF_XBTUSD": {"last": "100.5"}}):
            result = engine1._btc_smc_confirmation(candles, "BUY")
        self.assertEqual(result["confirmation_type"], "live_price_breakout")
        self.assertEqual(result["live_price"], 100.5)

        with patch.object(display, "_smc_build_order_blocks",
                          side_effect=lambda cs, length, kind, return_latest:
                          [(kind, buy_box)] if kind == "internal" else []), \
             patch.object(scanner, "get_tickers",
                          return_value={"PF_XBTUSD": {"last": "100.0"}}):
            self.assertIsNone(engine1._btc_smc_confirmation(candles, "BUY"))

        sell_box = SimpleNamespace(bias=-1, created_index=1, bar_high=102, bar_low=100)
        with patch.object(display, "_smc_build_order_blocks",
                          side_effect=lambda cs, length, kind, return_latest:
                          [(kind, sell_box)] if kind == "internal" else []), \
             patch.object(scanner, "get_tickers",
                          return_value={"PF_XBTUSD": {"last": "99.5"}}):
            result = engine1._btc_smc_confirmation(candles, "SELL")
        self.assertEqual(result["confirmation_type"], "live_price_breakout")
        self.assertEqual(result["live_price"], 99.5)

    def test_btc_gate_starts_without_smc_and_ends_own_ten_hour_window(self):
        now_ms = int(time.time() * 1000)
        cross = {
            "direction": "BUY",
            "time": now_ms - 2 * 60 * 60 * 1000,
            "index": len(self.candles)-1,
        }
        state = {}
        with patch.object(engine1.time, "time", return_value=now_ms / 1000), \
             patch.object(scanner, "fetch_candles", return_value=self.candles), \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(scanner, "calculate_technical_rating", return_value="BUY"), \
             patch.object(engine1, "_btc_smc_confirmation", return_value=None), \
             patch.object(scanner, "send_text", return_value=True) as send:
            gate, report = engine1._btc_gate(state)
        self.assertTrue(gate)
        self.assertTrue(report["active"])
        self.assertEqual(state["btc_scan_lifecycle"]["status"], "active")
        self.assertEqual(state["btc_scan_lifecycle"]["btc_smc_status"], "SMC برقرار نیست")
        self.assertEqual(gate["scan_started_ms"], now_ms)
        self.assertEqual(
            gate["scan_ends_ms"],
            now_ms + engine1.BTC_WINDOW_MS,
        )
        self.assertIn("BTC STARTED", send.call_args.args[0])
        self.assertIn("𝗕𝗨𝗬", send.call_args.args[0])

        with patch.object(engine1.time, "time", return_value=(now_ms + engine1.BTC_WINDOW_MS) / 1000), \
             patch.object(scanner, "last_closed_cross", return_value=None), \
             patch.object(scanner, "send_text", return_value=True) as send:
            gate, report = engine1._btc_gate(state)
        self.assertIsNone(gate)
        self.assertFalse(report["active"])
        self.assertEqual(state["btc_scan_lifecycle"]["status"], "ended")
        self.assertIn("BTC ENDED", send.call_args.args[0])

    def test_newest_reversal_cross_uses_closed_impulse_transitions_after_opening_cross(self):
        candles = sample_candles()
        for module in (engine1, engine2):
            with patch.object(module.sc, "impulse",
                              return_value=([0.0, 2.0, 0.0, -1.0], [1.0, 1.0, 1.0, 1.0])):
                cross = module._newest_reversal_cross(
                    candles[:4], int(candles[0].time), "BUY"
                )
            self.assertIsNotNone(cross)
            self.assertEqual(cross["direction"], "SELL")
            self.assertEqual(cross["index"], 2)

    def test_opposite_cross_ends_old_window_then_evaluates_new_window_in_both_motors(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        opposite = {
            "direction": "SELL", "time": now_ms - 60 * 60 * 1000,
            "index": len(candles) - 1,
        }
        for module, timeframe, lifecycle_key in (
            (engine1, "1h", "btc_scan_lifecycle"),
            (engine2, "30m", "btc_scan_lifecycle_30m"),
        ):
            state = {lifecycle_key: {
                "status": "active", "direction": "BUY",
                "cross_time_ms": now_ms - 2 * 60 * 60 * 1000,
                "cross_confirmed_ms": now_ms - 90 * 60 * 1000,
                "start_ms": now_ms - 30 * 60 * 1000,
                "end_ms": now_ms + 2 * 60 * 60 * 1000,
                "btc_smc": {"bias": 1},
            }}
            with patch.object(module.time, "time", return_value=now_ms / 1000), \
                 patch.object(scanner, "fetch_candles", return_value=candles), \
                 patch.object(module, "_newest_reversal_cross", return_value=opposite), \
                 patch.object(scanner, "last_closed_cross", side_effect=[opposite, opposite]), \
                 patch.object(scanner, "calculate_technical_rating", return_value="SELL"), \
                 patch.object(scanner, "impulse", return_value=([0.0], [1.0])), \
                 patch.object(module, "_btc_smc_confirmation",
                              return_value={"bias": -1, "confirmation_type": "live_price_breakout"}), \
                 patch.object(scanner, "send_text", return_value=True) as send:
                gate, report = module._btc_gate(
                    state, timeframe=timeframe, lifecycle_key=lifecycle_key,
                    require_1h_alignment=(module is engine2),
                )
            self.assertTrue(gate)
            self.assertTrue(report["active"])
            self.assertEqual(gate["direction"], "SELL")
            self.assertEqual(state[lifecycle_key]["status"], "active")
            self.assertEqual(send.call_count, 2)
            self.assertIn("BTC ENDED", send.call_args_list[0].args[0])
            self.assertIn("BTC STARTED", send.call_args_list[1].args[0])

    def test_smc_never_blocks_either_active_scan_window(self):
        now_ms = int(time.time() * 1000)
        aligned_breakout = {
            "bias": 1, "box_low": 99.0, "box_high": 100.0,
            "live_price": 100.5, "confirmation_type": "live_price_breakout",
        }
        for module, timeframe, lifecycle_key in (
            (engine1, "1h", "btc_scan_lifecycle"),
            (engine2, "30m", "btc_scan_lifecycle_30m"),
        ):
            state = {lifecycle_key: {
                "status": "active", "direction": "BUY",
                "cross_time_ms": now_ms - 3_600_000,
                "cross_confirmed_ms": now_ms - 3_000_000,
                "start_ms": now_ms - 60_000,
                "end_ms": now_ms + 3_600_000,
                "btc_smc": {"bias": 1},
            }}
            with patch.object(module.time, "time", return_value=now_ms / 1000), \
                 patch.object(scanner, "fetch_candles", return_value=sample_candles()), \
                 patch.object(scanner, "last_closed_cross", return_value=None), \
                 patch.object(module, "_btc_smc_confirmation", side_effect=[None, aligned_breakout]) as smc:
                gate, report = module._btc_gate(
                    state, timeframe=timeframe, lifecycle_key=lifecycle_key
                )
                self.assertTrue(gate)
                self.assertTrue(report["active"])
                self.assertEqual(state[lifecycle_key]["btc_smc_status"], "SMC برقرار نیست")
                gate, report = module._btc_gate(
                    state, timeframe=timeframe, lifecycle_key=lifecycle_key
                )
                self.assertTrue(gate)
                self.assertTrue(report["active"])
                self.assertEqual(gate["btc_smc"]["confirmation_type"], "live_price_breakout")
                self.assertEqual(state[lifecycle_key]["btc_smc_status"], "SMC برقرار است")
                self.assertEqual(smc.call_count, 2)

    def test_engine_two_gate_uses_30m_candles_and_its_own_lifecycle(self):
        now_ms = int(time.time() * 1000)
        cross = {
            "direction": "BUY",
            "time": now_ms - 60 * 60 * 1000,
            "index": len(self.candles)-1,
        }
        calls = []
        state = {}
        def fetch(symbol, timeframe):
            calls.append((symbol, timeframe))
            return self.candles
        aligned = {"bias": 1, "box_low": 99.0, "box_high": 100.0}
        with patch.object(engine2.time, "time", return_value=now_ms / 1000), \
             patch.object(scanner, "fetch_candles", side_effect=fetch), \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(engine2, "_btc_smc_confirmation", return_value=aligned), \
             patch.object(scanner, "send_text", return_value=True):
            gate, report = engine2._btc_gate(state, timeframe="30m",
                                            lifecycle_key="btc_scan_lifecycle_30m")
        self.assertTrue(report["active"])
        self.assertTrue(gate)
        self.assertIn(("PF_XBTUSD", "30m"), calls)
        self.assertIn(("PF_XBTUSD", "15m"), calls)
        self.assertIn("btc_scan_lifecycle_30m", state)
        self.assertNotIn("btc_scan_lifecycle", state)
        self.assertEqual(
            gate["scan_ends_ms"],
            now_ms + engine2.BTC_WINDOW_MS,
        )

    def test_engine_two_emitted_signal_keeps_distinct_engine_version(self):
        self.patch_market(engine2)
        tickers = {"PF_TEST": {"last": "110", "change24h": 10.0}}
        state, signals, basket, funnel, gate = engine2.run_engine_cycle(
            {}, tickers, 
        )
        self.assertTrue(gate["active"])
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0]["engine_version"], engine2.ENGINE_VERSION + "-btc30m")
        self.assertEqual(funnel["report_version"], "scanner5-four-stage-v1-engine-2")

    def test_btc_cross_confirmation_expires_after_five_hours_without_start(self):
        now_ms = int(time.time() * 1000)
        cross = {
            "direction": "SELL",
            "time": now_ms - 60 * 60 * 1000,
            "index": len(self.candles)-1,
        }
        state = {}
        with patch.object(engine.time, "time", return_value=now_ms / 1000), \
             patch.object(scanner, "fetch_candles", return_value=self.candles), \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(engine, "_btc_smc_confirmation", return_value=None), \
             patch.object(scanner, "send_text", return_value=True):
            gate, _ = engine._btc_gate(state)
            self.assertIsNone(gate)
            self.assertEqual(state["btc_scan_lifecycle"]["status"], "pending")

        expired_now = now_ms + 10 * 60 * 60 * 1000 + 1
        with patch.object(engine.time, "time", return_value=expired_now / 1000), \
             patch.object(scanner, "fetch_candles", return_value=self.candles), \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(engine, "_btc_smc_confirmation", return_value={"bias": -1}), \
             patch.object(scanner, "send_text", return_value=True) as send:
            gate, report = engine._btc_gate(state)
            self.assertIsNone(gate)
            self.assertEqual(state["btc_scan_lifecycle"]["status"], "expired")
            self.assertIn("10 closed candles", report["reason"])
            send.assert_not_called()

    def test_six_hour_candle_aggregation_uses_only_complete_utc_bars(self):
        base = 1_800_000_000_000
        base = (base // engine.SIX_HOUR_MS) * engine.SIX_HOUR_MS
        hourly = [
            scanner.Candle(base+i*3_600_000, 100+i, 102+i, 99+i, 101+i, 10)
            for i in range(12)
        ]
        bars = engine._aggregate_six_hour_candles(hourly, base+12*3_600_000)
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[0].open, 100)
        self.assertEqual(bars[0].close, 106)
        self.assertEqual(bars[1].open, 106)
        self.assertEqual(bars[1].close, 112)

    def test_six_hour_universe_refresh_is_batched_and_cached(self):
        now_ms = int(time.time()*1000)
        bucket = (now_ms//engine.SIX_HOUR_MS)*engine.SIX_HOUR_MS
        first_bucket = bucket-30*engine.SIX_HOUR_MS
        hourly = []
        for i in range(30*6):
            stamp = first_bucket+i*3_600_000
            price = 100.0+i
            hourly.append(scanner.Candle(
                stamp, price, price+2, price-1, price+1, 10.0
            ))
        symbols = [f"PF_TEST{i}" for i in range(8)]
        state = {}
        with patch.object(scanner, "get_instruments", return_value=symbols), \
             patch.object(scanner, "fetch_candles", return_value=hourly):
            first = engine._refresh_six_hour_universe(state, set())
            self.assertFalse(first["complete"])
            self.assertEqual(len(first["metrics"]), engine.SIX_HOUR_BATCH_SIZE)
            self.assertEqual(len(first["pending"]), 2)
            second = engine._refresh_six_hour_universe(state, set())
        self.assertTrue(second["complete"])
        self.assertEqual(len(second["metrics"]), 8)
        self.assertEqual(second["bucket_start_ms"], bucket-engine.SIX_HOUR_MS)

    def test_one_symbol_with_missing_data_is_excluded_without_blocking_others(self):
        symbols = ["PF_BAD"] + [f"PF_GOOD{i}" for i in range(6)]
        bars = [
            scanner.Candle(0, 100, 102, 99, 101, 1),
            scanner.Candle(engine.SIX_HOUR_MS, 101, 103, 100, 102, 1),
        ]

        def fetch(symbol, timeframe):
            if symbol == "PF_BAD":
                raise RuntimeError("symbol-specific data unavailable")
            return []

        state = {}
        with patch.object(scanner, "get_instruments", return_value=symbols), \
             patch.object(scanner, "fetch_candles", side_effect=fetch), \
             patch.object(engine, "_aggregate_six_hour_candles", return_value=bars):
            first_live = engine._refresh_six_hour_universe(state, set())
            first = {**first_live, "metrics":dict(first_live["metrics"]),
                     "pending":list(first_live["pending"]), "failed":list(first_live["failed"])}
            second_live = engine._refresh_six_hour_universe(state, set())
            second = {**second_live, "metrics":dict(second_live["metrics"]),
                      "pending":list(second_live["pending"]), "failed":list(second_live["failed"])}
            third = engine._refresh_six_hour_universe(state, set())

        self.assertFalse(first["complete"])
        self.assertFalse(second["complete"])
        self.assertTrue(third["complete"])
        self.assertEqual(third["failed"], ["PF_BAD"])
        self.assertNotIn("PF_BAD", third["metrics"])
        self.assertEqual(set(third["metrics"]), set(symbols[1:]))
        self.assertEqual(third["pending"], [])

        movers, _ = engine._select_allowed_baskets("BUY", third["metrics"], set())
        self.assertEqual({item[0] for item in movers}, set(symbols[1:]))

    def test_adx_er_metrics_are_directional_and_composite(self):
        rising = [
            scanner.Candle(i*engine.SIX_HOUR_MS, 100+i, 102+i, 99+i, 101+i, 1)
            for i in range(40)
        ]
        falling = [
            scanner.Candle(i*engine.SIX_HOUR_MS, 200-i, 201-i, 198-i, 199-i, 1)
            for i in range(40)
        ]
        buy = engine._adx_er_metrics(rising)
        sell = engine._adx_er_metrics(falling)
        self.assertEqual(buy["direction"], "BUY")
        self.assertEqual(sell["direction"], "SELL")
        self.assertGreater(buy["plus_di"], buy["minus_di"])
        self.assertGreater(sell["minus_di"], sell["plus_di"])
        self.assertAlmostEqual(buy["score"], buy["adx"]*abs(buy["er"]))

    def test_new_contract_can_qualify_as_six_hour_mover_without_adx_history(self):
        bars = [
            scanner.Candle(0,100,102,99,100,1),
            scanner.Candle(engine.SIX_HOUR_MS,100,112,99,110,1),
        ]
        metrics = engine._six_hour_metrics(bars)
        self.assertAlmostEqual(metrics["six_hour_change"], 10.0)
        self.assertNotIn("adx", metrics)
        movers, adx_er = engine._select_allowed_baskets(
            "BUY", {"PF_NEW":metrics}, set()
        )
        self.assertEqual([x[0] for x in movers], ["PF_NEW"])
        self.assertEqual(adx_er, [])

    def test_two_allowed_baskets_rank_only_in_btc_direction(self):
        metrics = {
            "PF_A":{"six_hour_change":8.0,"adx":30,"er":0.5,"score":15,"direction":"BUY"},
            "PF_B":{"six_hour_change":19.0,"adx":20,"er":0.4,"score":8,"direction":"BUY"},
            "PF_C":{"six_hour_change":-4.0,"adx":40,"er":-0.7,"score":28,"direction":"SELL"},
            "PF_D":{"six_hour_change":12.0,"adx":35,"er":0.6,"score":21,"direction":"BUY"},
        }
        movers, adx_er = engine._select_allowed_baskets("BUY", metrics, set())
        self.assertEqual([x[0] for x in movers], ["PF_B","PF_D","PF_A"])
        self.assertEqual([x[0] for x in adx_er], ["PF_D","PF_A","PF_B"])
        movers_sell, adx_sell = engine._select_allowed_baskets("SELL", metrics, set())
        self.assertEqual([x[0] for x in movers_sell], ["PF_C"])
        self.assertEqual([x[0] for x in adx_sell], ["PF_C"])

    def test_full_four_stage_path_and_one_signal_per_basket_entry(self):
        self.patch_market()
        tickers = {"PF_TEST": {"last": "110", "change24h": 10.0}}
        state, signals, basket, funnel, gate = engine.run_engine_cycle({}, tickers)
        self.assertTrue(gate["active"])
        self.assertEqual([x["symbol"] for x in basket], ["PF_TEST"])
        self.assertEqual(basket[0]["basket_sources"], ["6H_MOVERS", "6H_ADX_ER"])
        self.assertEqual(funnel["mover_basket_size"], 1)
        self.assertEqual(funnel["adx_er_basket_size"], 1)
        self.assertEqual(len(signals), 1)
        self.assertEqual(signals[0]["signal_price"], 110.0)
        self.assertEqual(signals[0]["signal_price_last_time"], "2026-12-12T16:00:00.000Z")
        self.assertGreaterEqual(signals[0]["signal_time_ms"], signals[0]["final_filter_entered_at_ms"])
        self.assertLess(
            signals[0]["signal_time_ms"] - signals[0]["final_filter_entered_at_ms"],
            engine.FINAL_WINDOW_MS,
        )
        self.assertEqual(
            state["basket_entries"]["PF_TEST"]["final_filter_entered_at_ms"],
            signals[0]["final_filter_entered_at_ms"],
        )
        self.assertTrue(funnel["chain_valid"])
        for stage in engine.STAGES:
            self.assertEqual(funnel["funnel"][stage]["entered"], 1)
            self.assertEqual(funnel["funnel"][stage]["passed"], 1)
            self.assertEqual(funnel["funnel"][stage]["rejected"], 0)

        emitted_key = (
            f"1|PF_TEST|BUY|{signals[0]['basket_entered_at_ms']}|"
            f"{signals[0]['cross_time_ms']}|{engine.ENGINE_VERSION}"
        )
        state["emitted_cross_keys"] = [emitted_key]
        state2, repeated, basket2, funnel2, gate2 = engine.run_engine_cycle(state, tickers)
        self.assertTrue(gate2["active"])
        self.assertEqual(repeated, [])
        self.assertEqual(funnel2["already_signaled_in_basket"], 1)
        self.assertEqual(funnel2["eligible_filter_input"], 0)
        self.assertTrue(funnel2["chain_valid"])

    def test_five_minute_pivot_is_checked_only_once_per_basket_entry(self):
        self.patch_market()
        with patch.object(engine, "_pivot_pattern", return_value=False), \
             patch.object(scanner, "fetch_candles", wraps=scanner.fetch_candles) as fetch:
            state, _, _, first_funnel, _ = engine.run_engine_cycle(
                {}, {"PF_TEST": {"last": "110", "change24h": 10.0}}
            )
            state, _, _, second_funnel, _ = engine.run_engine_cycle(
                state, {"PF_TEST": {"last": "110", "change24h": 10.0}}
            )
        five_minute_calls = [
            call for call in fetch.call_args_list
            if len(call.args) >= 2 and call.args[1] == "5m"
        ]
        self.assertEqual(len(five_minute_calls), 1)
        self.assertEqual(first_funnel["funnel"]["impulse_signal_slope_5m"]["entered"], 1)
        self.assertEqual(second_funnel["funnel"]["impulse_signal_slope_5m"]["entered"], 1)
        self.assertFalse(state["basket_entries"]["PF_TEST"]["impulse_signal_slope_5m"]["passed"])

    def test_final_deadline_is_checked_after_one_minute_data_fetch(self):
        self.patch_market()
        start_ms = int(time.time() * 1000)
        entered = start_ms - (engine.FINAL_WINDOW_MS - 1000)
        state = {"basket_entries":{
            "PF_TEST":{"entered_at_ms":entered,"final_filter_entered_at_ms":entered,"direction":"BUY"}
        }}
        clock = [start_ms/1000, start_ms/1000, start_ms/1000, (start_ms+2000)/1000, (start_ms+2000)/1000, (start_ms+2000)/1000]
        with patch.object(engine.time, "time", side_effect=clock):
            _, signals, _, funnel, _ = engine.run_engine_cycle(
                state, {"PF_TEST":{"last":"110","change24h":10.0}}
            )
        self.assertEqual(signals, [])
        self.assertEqual(funnel["funnel"]["impulse_pivot_1m"]["rejected"], 1)

    def test_final_deadline_is_rechecked_after_live_ticker_request(self):
        self.patch_market()
        start_ms = int(time.time() * 1000)
        entered = start_ms - (engine.FINAL_WINDOW_MS - 2000)
        state = {"basket_entries":{
            "PF_TEST":{"entered_at_ms":entered,"final_filter_entered_at_ms":entered,"direction":"BUY"}
        }}
        clock = [
            start_ms/1000,
            start_ms/1000,
            start_ms/1000,
            (start_ms+1000)/1000,
            (start_ms+3000)/1000,
            (start_ms+3000)/1000,
        ]
        with patch.object(engine.time, "time", side_effect=clock):
            _, signals, _, funnel, _ = engine.run_engine_cycle(
                state, {"PF_TEST":{"last":"110","change24h":10.0}}
            )
        self.assertEqual(signals, [])
        self.assertEqual(funnel["funnel"]["impulse_pivot_1m"]["rejected"], 1)

    def test_final_filter_expires_from_individual_final_filter_basket_entry(self):
        self.patch_market()
        entered = int(time.time() * 1000) - 30 * 60 * 1000
        state = {"basket_entries": {
            "PF_TEST": {
                "entered_at_ms": entered - 60 * 60 * 1000,
                "final_filter_entered_at_ms": entered,
                "direction": "BUY",
                "impulse_signal_slope_5m": {"checked": True, "passed": True},
            }
        }}
        tickers = {"PF_TEST": {"last": "110", "change24h": 10.0}}
        _, signals, _, funnel, _ = engine.run_engine_cycle(state, tickers)
        final = funnel["funnel"]["impulse_pivot_1m"]
        self.assertEqual(signals, [])
        self.assertEqual(final["entered"], 1)
        self.assertEqual(final["passed"], 0)
        self.assertEqual(final["rejected"], 1)

    def test_final_deadline_starts_at_final_filter_basket_not_initial_basket(self):
        self.patch_market()
        now_ms = int(time.time() * 1000)
        state = {"basket_entries": {
            "PF_TEST": {
                "entered_at_ms": now_ms - 60 * 60 * 1000,
                "final_filter_entered_at_ms": now_ms - 5 * 60 * 1000,
                "direction": "BUY",
                "impulse_signal_slope_5m": {"checked": True, "passed": True},
            }
        }}
        _, signals, _, funnel, _ = engine.run_engine_cycle(
            state, {"PF_TEST": {"last": "110", "change24h": 10.0}}
        )
        self.assertEqual(len(signals), 1)
        self.assertEqual(funnel["funnel"]["impulse_pivot_1m"]["passed"], 1)

    def test_missing_shared_ticker_snapshot_does_not_block_candle_ranked_basket(self):
        self.patch_market()
        _, signals, basket, funnel, _ = engine.run_engine_cycle({}, {})
        self.assertEqual([x["symbol"] for x in basket], ["PF_TEST"])
        self.assertEqual(funnel["basket_size"], 1)
        self.assertTrue(funnel["chain_valid"])

    def test_incomplete_six_hour_cache_preserves_existing_entry_clock(self):
        self.patch_market()
        entered = int(time.time() * 1000) - 7 * 60 * 1000
        with patch.object(engine, "_refresh_six_hour_universe", return_value={
            "complete":False,"metrics":{},"pending":["PF_TEST"],
            "failed":[],"last_batch_errors":0
        }):
            state = {"basket_entries":{
                "PF_TEST":{"entered_at_ms":entered,"direction":"BUY"}
            }}
            updated, signals, basket, funnel, _ = engine.run_engine_cycle(state, {})
        self.assertEqual(signals, [])
        self.assertEqual(basket, [])
        self.assertTrue(funnel["market_data_refreshing"])
        self.assertEqual(updated["basket_entries"]["PF_TEST"]["entered_at_ms"], entered)

    def test_removed_asset_macd_filter_does_not_block_first_remaining_filter(self):
        for motor in (engine1, engine2):
            now_ms = int(time.time() * 1000)
            gate = {
                "direction": "BUY",
                "cross": {"time": now_ms - 2 * 60 * 60 * 1000},
                "cross_confirmed_ms": now_ms - 60 * 60 * 1000,
                "btc_smc": {"bias": 1},
                "scan_ends_ms": now_ms + 60 * 60 * 1000,
            }
            cache = {
                "complete": True, "bucket_start_ms": 1, "failed": [],
                "metrics": {"PF_TEST": {
                    "six_hour_change": 10.0, "adx": 30.0, "plus_di": 20.0,
                    "minus_di": 10.0, "er": 0.5, "score": 15.0,
                    "direction": "BUY",
                }},
            }
            with patch.object(motor, "_btc_gate", return_value=(gate, {"active": True})), \
                 patch.object(motor, "_refresh_six_hour_universe", return_value=cache), \
                 patch.object(scanner, "fetch_candles", return_value=self.candles), \
                 patch.object(scanner, "last_closed_cross", return_value={
                     "direction": "BUY", "time": now_ms - 60 * 60 * 1000,
                     "index": len(self.candles) - 1,
                 }), \
                 patch.object(scanner, "get_tickers", return_value={
                     "PF_TEST": {"last": "110", "lastTime": "2026-12-13T16:00:00.000Z"}
                 }), \
                 patch.object(motor, "_macd_signal_line_12_26_9", return_value=[4.0, 2.0, 3.0, 5.0]), \
                 patch.object(motor, "_impulse_signal_line", return_value=[4.0, 2.0, 3.0, 5.0]), \
                 patch.object(motor, "_regular_macd_direction", return_value="SELL") as removed_filter:
                _, _, _, funnel, _ = motor.run_engine_cycle(
                    {}, {"PF_TEST": {"last": "110", "change24h": 10.0}}
                )
            removed_filter.assert_not_called()
            self.assertNotIn("macd_1h", funnel["funnel"])
            self.assertEqual(funnel["funnel"]["macd_signal_slope_15m"]["entered"], 1)
            self.assertTrue(funnel["chain_valid"])

    def test_remove_persists_exclusion_and_entry_timestamp(self):
        state = {
            "basket_entries": {"PF_TEST": {"entered_at_ms": 123, "direction": "BUY"}},
            "last_basket": [{"symbol": "PF_TEST"}],
        }
        updated = engine.remove_from_basket(state, "PF_TEST")
        self.assertIn("PF_TEST", updated["excluded_symbols"])
        self.assertNotIn("PF_TEST", updated["basket_entries"])
        self.assertEqual(updated["last_basket"], [])
        self.assertGreater(updated["excluded_symbols_at_ms"]["PF_TEST"], 0)


class Scanner5TelegramBasketRemovalTests(unittest.TestCase):
    def test_telegram_remove_callback_is_scoped_to_basket_and_direction(self):
        metrics = {}
        for i in range(1, 13):
            metrics[f"PF_UP{i:02d}"] = {
                "six_hour_change": float(i), "adx": 30.0,
                "plus_di": 20.0, "minus_di": 5.0,
                "er": 0.5, "score": float(i), "direction": "BUY",
            }
            metrics[f"PF_DOWN{i:02d}"] = {
                "six_hour_change": -float(i), "adx": 30.0,
                "plus_di": 5.0, "minus_di": 20.0,
                "er": -0.5, "score": float(i), "direction": "SELL",
            }
        state = {
            "btc_scan_lifecycle": {"direction": "BUY", "cross_time_ms": 123},
            "six_hour_universe_cache": {
                "complete": True, "bucket_start_ms": 600000, "metrics": metrics,
            },
        }
        engine.refresh_basket_snapshot(state)
        control = TelegramControl.__new__(TelegramControl)
        control.chat = "12345"
        control.state_dirty = SimpleNamespace(set=lambda: None)
        update = {
            "callback_query": {
                "id": "callback-1",
                "data": "s5_remove:6H_MOVERS:BUY:PF_UP12",
                "message": {"chat": {"id": 12345}},
            }
        }

        def apply_update(mutator):
            return mutator(state)

        with patch.object(scanner, "update_state_document", side_effect=apply_update), \
             patch.object(control, "api") as telegram_api:
            control.handle(update)

        self.assertEqual(
            state["basket_exclusions"]["6H_MOVERS"]["BUY"], ["PF_UP12"]
        )
        self.assertNotIn(
            "PF_UP12", [row["symbol"] for row in state["last_baskets"]["movers"]]
        )
        self.assertEqual(
            state["last_baskets"]["movers"][-1]["symbol"], "PF_UP02"
        )
        self.assertEqual(
            [row["symbol"] for row in state["last_baskets"]["adx_er"]],
            [f"PF_UP{i:02d}" for i in range(12, 2, -1)],
        )
        telegram_api.assert_any_call(
            "sendMessage",
            {
                "chat_id": "12345",
                "text": "PF_UP12 از سبد مشترک هر دو موتور در جهت BUY حذف شد؛ رتبه بعدی همان سبد و همان جهت جایگزین می‌شود. سبد دیگر و جهت مخالف تغییر نمی‌کنند.",
            },
        )


class Scanner5ScopedBasketReplacementTests(unittest.TestCase):
    def test_scoped_removal_replaces_only_the_selected_source_and_direction(self):
        cache = {"complete": True, "metrics": {
            "PF_BUY_A": {"six_hour_change": 9.0, "direction": "BUY", "score": 9.0, "adx": 30.0, "er": 0.3},
            "PF_BUY_B": {"six_hour_change": 8.0, "direction": "BUY", "score": 8.0, "adx": 29.0, "er": 0.3},
            "PF_SELL_A": {"six_hour_change": -9.0, "direction": "SELL", "score": 9.0, "adx": 30.0, "er": -0.3},
            "PF_SELL_B": {"six_hour_change": -8.0, "direction": "SELL", "score": 8.0, "adx": 29.0, "er": -0.3},
        }}
        state = {
            "six_hour_universe_cache": cache,
            "basket_exclusions": {},
            "directional_baskets": {
                "BUY": {"movers": [{"symbol": "PF_BUY_A"}], "adx_er": [{"symbol": "PF_BUY_A"}]},
                "SELL": {"movers": [{"symbol": "PF_SELL_A"}], "adx_er": [{"symbol": "PF_SELL_A"}]},
            },
            "last_baskets": {"direction": "BOTH", "directions": {
                "BUY": {"movers": [{"symbol": "PF_BUY_A"}], "adx_er": [{"symbol": "PF_BUY_A"}]},
                "SELL": {"movers": [{"symbol": "PF_SELL_A"}], "adx_er": [{"symbol": "PF_SELL_A"}]},
            }},
        }
        engine1.remove_from_basket(state, "PF_BUY_A", "6H_MOVERS", "BUY")
        self.assertEqual(state["directional_baskets"]["BUY"]["movers"][0]["symbol"], "PF_BUY_B")
        self.assertEqual(state["directional_baskets"]["BUY"]["adx_er"][0]["symbol"], "PF_BUY_A")
        self.assertEqual(state["directional_baskets"]["SELL"]["movers"][0]["symbol"], "PF_SELL_A")
        self.assertEqual(state["last_baskets"]["directions"]["BUY"]["movers"][0]["symbol"], "PF_BUY_B")



class Scanner5HourlyBasketLifecycleTests(unittest.TestCase):
    @staticmethod
    def _complete_cache(hour, suffix):
        metrics = {}
        for i in range(10):
            metrics[f"PF_BUY_{suffix}_{i}"] = {
                "six_hour_change": 20.0-i, "direction": "BUY",
                "score": 20.0-i, "er": 0.5, "adx": 30.0,
                "plus_di": 28.0, "minus_di": 12.0,
            }
            metrics[f"PF_SELL_{suffix}_{i}"] = {
                "six_hour_change": -20.0+i, "direction": "SELL",
                "score": 20.0-i, "er": -0.5, "adx": 30.0,
                "plus_di": 12.0, "minus_di": 28.0,
            }
        return {"complete": True, "refresh_bucket_start_ms": hour,
                "bucket_start_ms": hour-6*60*60*1000, "metrics": metrics,
                "pending": [], "failed": []}

    def test_empty_startup_builds_all_four_lists_then_refreshes_at_next_utc_hour(self):
        hour = 1_800_000_000_000
        first = self._complete_cache(hour, "A")
        second = self._complete_cache(hour+3_600_000, "B")
        state = {}
        daily_tickers = {
            **{f"PF_DAILY_BUY_{i}": {"change24h": float(20-i)} for i in range(10)},
            **{f"PF_DAILY_SELL_{i}": {"change24h": -float(20-i)} for i in range(10)},
        }
        active_symbols = list(first["metrics"]) + list(second["metrics"]) + list(daily_tickers)
        with patch.object(engine1, "_refresh_six_hour_universe",
                          side_effect=[first, second]) as refresh, \
             patch.object(scanner, "get_instruments", return_value=active_symbols):
            cache, first_ranked = scanner.ensure_shared_directional_baskets(
                engine1, state, daily_tickers, now_ms=hour+1_000
            )
            self.assertEqual(refresh.call_count, 1)
            for direction in ("BUY", "SELL"):
                self.assertEqual(len(first_ranked[direction]["movers"]), 10)
                self.assertEqual(len(first_ranked[direction]["adx_er"]), 10)
                self.assertEqual(len(first_ranked[direction]["daily_movers"]), 10)
            first_snapshot = state["directional_baskets_snapshot_at_ms"]

            # Same UTC hour: do not rebuild or touch the published baskets.
            _, same_hour = scanner.ensure_shared_directional_baskets(
                engine1, state, daily_tickers, now_ms=hour+2_000
            )
            self.assertEqual(refresh.call_count, 1)
            self.assertEqual(same_hour["BUY"]["movers"][0][0], first_ranked["BUY"]["movers"][0][0])
            self.assertEqual(state["directional_baskets_snapshot_at_ms"], first_snapshot)

            # First cycle after the UTC boundary rebuilds both directions before scan.
            _, next_hour = scanner.ensure_shared_directional_baskets(
                engine1, state, daily_tickers, now_ms=hour+3_600_000+1_000
            )
            self.assertEqual(refresh.call_count, 2)
            self.assertTrue(next_hour["BUY"]["movers"][0][0].startswith("PF_BUY_B_"))
            self.assertTrue(next_hour["SELL"]["movers"][0][0].startswith("PF_SELL_B_"))
            self.assertEqual(state["last_baskets"]["direction"], "BOTH")



class Scanner5BasketEntryClockTests(unittest.TestCase):
    def test_shared_dict_rows_start_each_direction_clock_at_snapshot_time(self):
        snapshot_ms = 1_800_000_000_000
        shared = {"directional_baskets": {
            "BUY": {"movers": [{"symbol": "PF_BUY"}] * 10, "adx_er": [{"symbol": "PF_BUY_ADX"}] * 10},
            "SELL": {"movers": [{"symbol": "PF_SELL"}] * 10, "adx_er": [{"symbol": "PF_SELL_ADX"}] * 10},
        }, "basket_snapshot_at_ms": snapshot_ms}
        with patch.object(engine1, "_btc_gate", return_value=(None, {"active": False})):
            state, signals, basket, funnel, gate = engine1.run_engine_cycle({}, {}, shared)
        entries = state["basket_entries_by_direction"]
        self.assertEqual(entries["BUY"]["PF_BUY"]["entered_at_ms"], snapshot_ms)
        self.assertEqual(entries["SELL"]["PF_SELL"]["entered_at_ms"], snapshot_ms)
        self.assertEqual(entries["BUY"]["PF_BUY_ADX"]["direction"], "BUY")
        self.assertEqual(entries["SELL"]["PF_SELL_ADX"]["direction"], "SELL")



class Scanner5IndicatorTests(unittest.TestCase):
    def test_signal_price_uses_last_trade_not_mark_price(self):
        self.assertEqual(scanner.last_trade_price({"last":"101","markPrice":"99"}), 101.0)
        self.assertIsNone(scanner.last_trade_price({"markPrice":"99"}))

    def test_impulse_and_technical_rating_run_on_closed_ohlcv(self):
        candles = sample_candles()
        md, signal = scanner.impulse(candles)
        self.assertEqual(len(md), len(candles))
        self.assertEqual(len(signal), len(candles))
        self.assertIsNotNone(signal[-1])
        self.assertIn(
            scanner.calculate_technical_rating(candles),
            {"BUY", "SELL", "NEUTRAL", "N/A"},
        )

    def test_zlema_is_not_dema_and_uses_half_period_lag(self):
        values = [float(i * i + 3 * i + 7) for i in range(120)]
        length = 34
        lag = (length - 1) // 2
        advanced = [
            value + (value - (values[i-lag] if i >= lag else 0.0))
            for i, value in enumerate(values)
        ]
        self.assertEqual(scanner.zlema(values, length), scanner.ema(advanced, length))
        first = scanner.ema(values, length)
        second = scanner.ema(first, length)
        dema = [2.0 * a - b for a, b in zip(first, second)]
        self.assertNotEqual(scanner.zlema(values, length), dema)


class Scanner5CycleDiagnosticsTests(unittest.TestCase):
    def test_cycle_diagnostics_capture_baskets_both_engines_and_filter_counts(self):
        state = {"directional_baskets_incomplete": ["SELL:daily_movers=1/2"]}
        directional = {
            "BUY": {
                "movers": [("PF_A", 1.0, {})],
                "adx_er": [("PF_B", 2.0, {})],
                "daily_movers": [("PF_A", 3.0, {})],
            },
            "SELL": {
                "movers": [("PF_C", -1.0, {})],
                "adx_er": [("PF_D", 2.0, {})],
                "daily_movers": [("PF_E", -3.0, {})],
            },
        }
        per_engine = {
            "1": {
                "state": {},
                "basket": [
                    {"symbol": "PF_A", "basket_sources": ["6H_MOVERS", "24H_MOVERS"]},
                    {"symbol": "PF_B", "basket_sources": ["6H_ADX_ER"]},
                ],
                "signals": [{}],
                "filter_report": {
                    "eligible_filter_input": 2, "data_errors": 1,
                    "data_error_symbols": ["PF_B"], "chain_valid": True,
                    "funnel": {
                        "macd_signal_slope_15m": {"entered": 2, "passed": 1, "rejected": 1},
                        "impulse_signal_slope_5m": {"entered": 1, "passed": 1, "rejected": 0},
                    },
                },
                "gate_report": {"active": True, "direction": "BUY"},
            },
            "2": {"error": "isolated engine exception"},
        }
        report = scanner._build_scan_diagnostics(
            state, {"complete": False, "metrics": {"PF_A": {}}, "pending": ["PF_Z"],
                    "failed": ["PF_BAD"], "last_batch_errors": 1},
            directional, per_engine, tickers_available=True, target_size=2,
        )
        self.assertEqual(report["basket"]["directions"]["BUY"]["movers"]["count"], 1)
        self.assertFalse(report["basket"]["directions"]["SELL"]["daily_movers"]["complete"])
        self.assertEqual(report["engines"]["1"]["scanned_count"], 2)
        self.assertEqual(report["engines"]["1"]["source_scanned_counts"]["6H_MOVERS"], 1)
        self.assertEqual(report["engines"]["1"]["source_scanned_counts"]["24H_MOVERS"], 1)
        self.assertEqual(report["engines"]["1"]["filters"]["macd_signal_slope_15m"]["rejected"], 1)
        self.assertEqual(report["engines"]["1"]["data_error_symbols"], ["PF_B"])
        self.assertEqual(report["engines"]["2"]["status"], "error")
        self.assertEqual(report["engines"]["2"]["error"], "isolated engine exception")
        self.assertEqual(report["cycle_status"], "partial")

    def test_cycle_diagnostics_are_written_as_json_archive(self):
        import json
        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(scanner, "SCAN_DIAGNOSTICS_DIR", Path(tmp)):
                path = scanner._write_scan_diagnostics(
                    {"cycle_status": "complete", "engines": {}},
                    now=datetime(2026, 12, 13, 12, 0, tzinfo=scanner.REPORT_TZ),
                )
                scanner._write_scan_diagnostics(
                    {"cycle_status": "partial", "engines": {}},
                    now=datetime(2026, 12, 13, 12, 0, tzinfo=scanner.REPORT_TZ),
                )
            saved_records = [
                json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            ]
            self.assertEqual(len(saved_records), 2)
            self.assertEqual(saved_records[0]["cycle_status"], "complete")
            self.assertEqual(saved_records[1]["cycle_status"], "partial")
            self.assertIn("cycle_id", saved_records[0])
            self.assertIn("created_at_tehran", saved_records[0])


class Scanner5ReportTests(unittest.TestCase):
    def test_manual_report_filters_signals_and_funnel_by_selected_engine(self):
        now_ms = int(time.time() * 1000)
        history = [
            {"engine_id":1,"symbol":"PF_ENGINE1","direction":"BUY","signal_time_ms":now_ms,"signal_price":10},
            {"engine_id":2,"symbol":"PF_ENGINE2","direction":"SELL","signal_time_ms":now_ms,"signal_price":20},
        ]
        state = {
            "daily_signal_history": history,
            "last_filter_reports": {
                "1":{"report_version":"scanner5-four-stage-v1-engine-1","eligible_filter_input":3,"data_errors":1,"confirmed_signals":1,"gate":{"active":True},"funnel":{}},
                "2":{"report_version":"scanner5-four-stage-v1-engine-2","eligible_filter_input":7,"data_errors":2,"confirmed_signals":1,"gate":{"active":True},"funnel":{}},
            },
            "btc_scan_lifecycle_30m":{"direction":"SELL","cross_time_ms":now_ms-1800000},
        }
        with (
            patch.object(scanner, "context_text", return_value="market status"),
            patch.object(scanner, "report_indicator_lines", return_value=[]),
            patch.object(scanner, "ticker_price", return_value=20),
            patch.object(scanner, "market_metrics_text", return_value="metrics"),
        ):
            report = scanner.build_message([], state, {"PF_ENGINE2":{"last":"20"}}, manual=True, engine_id=2)
        self.assertIn("PF_ENGINE2", report)
        self.assertNotIn("PF_ENGINE1", report)
        self.assertIn("تعداد سیگنال‌های موتور 2: 1", report)
        self.assertIn("⚫ 0 | 🔴 0 | 🟢 0", report)
        self.assertNotIn("کنترل پیوستگی زنجیره", report)

    def test_manual_report_shows_shared_basket_counts_when_btc_gate_is_inactive(self):
        shared = {
            direction: {
                "movers": [(f"PF_{direction}_M{i}", 1.0, {}) for i in range(10)],
                "adx_er": [(f"PF_{direction}_A{i}", 1.0, {}) for i in range(10)],
            }
            for direction in ("BUY", "SELL")
        }
        state = {
            "daily_signal_history": [],
            "shared_directional_baskets": shared,
            "last_filter_report": {
                "report_version": "scanner5-four-stage-v1-engine-1",
                "gate": {"active": False, "reason": "BTC cross already processed"},
                "basket_size": 0, "mover_basket_size": 0, "adx_er_basket_size": 0,
                "eligible_filter_input": 0, "confirmed_signals": 0,
                "funnel": {name: {"entered": 0, "passed": 0, "rejected": 0}
                           for name in engine.STAGES},
                "final_pass": 0, "chain_valid": True,
            },
        }
        with (patch.object(scanner, "context_text", return_value="market status"),
              patch.object(scanner, "report_indicator_lines", return_value=[])):
            report = scanner.build_message([], state, {}, manual=True)
        self.assertIn("BUY | سبد رشد/افت ۶ساعته: 10 | سبد ADX+ER: 10 | سبد تغییر روزانه: 0 | اجتماع بدون تکرار: 20", report)
        self.assertIn("SELL | سبد رشد/افت ۶ساعته: 10 | سبد ADX+ER: 10 | سبد تغییر روزانه: 0 | اجتماع بدون تکرار: 20", report)
        self.assertNotIn("سبد رشد/افت ۶ساعته: 0", report)

    def test_manual_report_renders_real_four_stage_funnel(self):
        funnel = {
            name: {"entered":1, "passed":1 if i < 2 else 0, "rejected":0 if i < 2 else 1}
            for i, name in enumerate(engine.STAGES)
        }
        state = {
            "daily_signal_history": [],
            "last_symbols_scanned": 1,
            "last_data_errors": 0,
            "last_signals_count": 0,
            "last_filter_report": {
                "report_version":"scanner5-four-stage-v1",
                "gate":{"active":True},
                "basket_size":2,
                "mover_basket_size":1,
                "adx_er_basket_size":1,
                "already_signaled_in_basket":1,
                "eligible_filter_input":1,
                "funnel":funnel,
                "final_pass":0,
                "chain_valid":True,
            },
        }
        with patch.object(scanner, "context_text", return_value="market status"), \
             patch.object(scanner, "report_indicator_lines", return_value=[]):
            report = scanner.build_message([], state, {}, manual=True)
        self.assertIn("تعداد سیگنال‌های موتور 1: 0", report)
        self.assertIn("شیب خط سیگنال MACD پانزده‌دقیقه‌ای | ⚫ 1 | 🔴 0 | 🟢 1", report)
        self.assertIn("Impulse MACD پنج‌دقیقه‌ای | ⚫ 1 | 🔴 0 | 🟢 1", report)
        self.assertIn("Impulse MACD یک‌دقیقه‌ای | ⚫ 1 | 🔴 1 | 🟢 0", report)
        self.assertIn("⚫ 1 | 🔴 0 | 🟢 1", report)
        self.assertNotIn("ورودی این فیلتر = خروجی فیلتر قبل", report)


class Scanner5ArchiveTests(unittest.TestCase):
    def test_each_engine_gets_a_separate_daily_archive_and_reports_share_one_sequence(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            old_file, old_lock = scanner.__file__, scanner.STATE_LOCK_PATH
            scanner.__file__ = str(root / "scanner.py")
            scanner.STATE_LOCK_PATH = root / "state.json.lock"
            try:
                from datetime import datetime
                from zoneinfo import ZoneInfo
                stamp = datetime(2026, 12, 12, 12, 0, tzinfo=ZoneInfo("Asia/Tehran"))
                self.assertEqual(scanner.next_auto_report_number(stamp), 1)
                self.assertEqual(scanner.next_auto_report_number(stamp), 2)
                for engine_id in (1, 2):
                    cycle = f"engine-{engine_id}-cycle"
                    archive = root / "reports" / f"engine-{engine_id}" / "2026" / "12" / "12" / cycle
                    archive.mkdir(parents=True)
                    metadata = {
                        "engine_id": engine_id,
                        "created_at_tehran": stamp.isoformat(),
                        "signals": [{
                            "engine_id": engine_id, "symbol": f"PF_ENGINE{engine_id}",
                            "direction": "BUY", "signal_time_ms": int(stamp.timestamp()*1000),
                            "signal_price": 100 + engine_id
                        }]
                    }
                    scanner.update_daily_package(
                        archive, cycle, "automatic", metadata,
                        {"daily_signal_history": metadata["signals"]}
                    )
                package1 = root / "reports" / "engine-1" / "2026" / "12" / "12" / "daily-package.json"
                package2 = root / "reports" / "engine-2" / "2026" / "12" / "12" / "daily-package.json"
                data1 = __import__("json").loads(package1.read_text(encoding="utf-8"))
                data2 = __import__("json").loads(package2.read_text(encoding="utf-8"))
                self.assertEqual([x["symbol"] for x in data1["signals"]], ["PF_ENGINE1"])
                self.assertEqual([x["symbol"] for x in data2["signals"]], ["PF_ENGINE2"])
                self.assertNotEqual(package1, package2)
            finally:
                scanner.__file__, scanner.STATE_LOCK_PATH = old_file, old_lock

    def test_daily_package_merges_concurrent_reports_and_chart_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            now_ms = int(time.time() * 1000)
            today = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000 + 3.5 * 3600))
            year, month, day = today.split("-")
            day_dir = root / "reports" / year / month / day
            cycle_dir = day_dir / "new-cycle"
            charts_dir = cycle_dir / "charts"
            charts_dir.mkdir(parents=True)
            (charts_dir / "PF_TEST.png").write_bytes(b"chart")
            package_path = day_dir / "daily-package.json"
            package_path.write_text(
                '{"date_tehran":"' + today + '","signal_count":1,'
                '"signals":[{"symbol":"PF_OLD","direction":"BUY","signal_time_ms":1}],'
                '"reports":[{"cycle_id":"old-cycle","report_type":"manual",'
                '"created_at_tehran":"' + today + 'T10:00:00+03:30","charts":[]}] }',
                encoding="utf-8",
            )
            old_lock = scanner.STATE_LOCK_PATH
            scanner.STATE_LOCK_PATH = root / "state.json.lock"
            try:
                scanner.update_daily_package(
                    cycle_dir,
                    "new-cycle",
                    "automatic",
                    {"created_at_tehran":today + "T12:00:00+03:30"},
                    {"daily_signal_history":[
                        {"symbol":"PF_NEW","direction":"SELL","signal_time_ms":now_ms,"signal_price":12.5}
                    ]},
                )
                package = __import__("json").loads(package_path.read_text(encoding="utf-8"))
                self.assertEqual(len(package["reports"]), 2)
                self.assertEqual(len(package["signals"]), 2)
                self.assertEqual(
                    package["reports"][1]["charts"],
                    ["new-cycle/charts/PF_TEST.png"],
                )
            finally:
                scanner.STATE_LOCK_PATH = old_lock


class Scanner5StateTests(unittest.TestCase):
    def test_date_scoped_clear_keeps_previous_days_and_post_clear_signals(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            original_path, original_lock = scanner.STATE_PATH, scanner.STATE_LOCK_PATH
            scanner.STATE_PATH = path
            scanner.STATE_LOCK_PATH = path.with_suffix(".json.lock")
            try:
                now_ms = int(time.time() * 1000)
                today = time.strftime("%Y-%m-%d", time.gmtime(now_ms / 1000 + 3.5 * 3600))
                yesterday_ms = now_ms - 24 * 60 * 60 * 1000
                state = {
                    "daily_history_clear_at_ms_by_date": {today: now_ms},
                    "daily_signal_history": [],
                }
                path.write_text(
                    __import__("json").dumps({"scanner5_v1": state}),
                    encoding="utf-8",
                )
                stale = {
                    "daily_signal_history": [
                        {"symbol":"PF_YESTERDAY","signal_time_ms":yesterday_ms},
                        {"symbol":"PF_CLEARED","signal_time_ms":now_ms-1000},
                        {"symbol":"PF_AFTER_CLEAR","signal_time_ms":now_ms+1000},
                    ],
                }
                merged = scanner.save_state(stale)
                self.assertEqual(
                    [x["symbol"] for x in merged["daily_signal_history"]],
                    ["PF_YESTERDAY", "PF_AFTER_CLEAR"],
                )
            finally:
                scanner.STATE_PATH = original_path
                scanner.STATE_LOCK_PATH = original_lock


    def test_save_state_preserves_scoped_basket_exclusions(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            original_path, original_lock = scanner.STATE_PATH, scanner.STATE_LOCK_PATH
            scanner.STATE_PATH = path
            scanner.STATE_LOCK_PATH = path.with_suffix(".json.lock")
            try:
                path.write_text(
                    __import__("json").dumps({"scanner5_v1": {
                        "basket_exclusions": {
                            "6H_MOVERS": {"BUY": ["PF_OLD"]},
                        },
                    }}),
                    encoding="utf-8",
                )
                merged = scanner.save_state({
                    "basket_exclusions": {
                        "6H_MOVERS": {"BUY": ["PF_NEW"]},
                        "6H_ADX_ER": {"SELL": ["PF_SELL"]},
                    },
                })
                self.assertEqual(
                    merged["basket_exclusions"]["6H_MOVERS"]["BUY"],
                    ["PF_NEW", "PF_OLD"],
                )
                self.assertEqual(
                    merged["basket_exclusions"]["6H_ADX_ER"]["SELL"],
                    ["PF_SELL"],
                )
            finally:
                scanner.STATE_PATH = original_path
                scanner.STATE_LOCK_PATH = original_lock

    def test_save_state_merges_concurrent_removal_and_history_clear(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "state.json"
            original_path, original_lock = scanner.STATE_PATH, scanner.STATE_LOCK_PATH
            scanner.STATE_PATH = path
            scanner.STATE_LOCK_PATH = path.with_suffix(".json.lock")
            try:
                path.write_text(
                    '{"schema_version":1,"scanner5_v1":'
                    '{"excluded_symbols":["PF_REMOVE"],'
                    '"excluded_symbols_at_ms":{"PF_REMOVE":200},'
                    '"daily_history_clear_at_ms":200,'
                    '"daily_signal_history":[]}}',
                    encoding="utf-8",
                )
                stale = {
                    "excluded_symbols": [],
                    "basket_entries": {
                        "PF_REMOVE": {"entered_at_ms": 100, "direction": "BUY"},
                        "PF_KEEP": {"entered_at_ms": 100, "direction": "BUY"},
                    },
                    "last_basket": [
                        {"symbol": "PF_REMOVE"}, {"symbol": "PF_KEEP"}
                    ],
                    "daily_history_clear_at_ms": 100,
                    "daily_signal_history": [
                        {"symbol": "PF_OLD", "signal_time_ms": 150},
                        {"symbol": "PF_NEW", "signal_time_ms": 250},
                    ],
                }
                merged = scanner.save_state(stale)
                self.assertIn("PF_REMOVE", merged["excluded_symbols"])
                self.assertNotIn("PF_REMOVE", merged["basket_entries"])
                self.assertEqual([x["symbol"] for x in merged["last_basket"]], ["PF_KEEP"])
                self.assertEqual([x["symbol"] for x in merged["daily_signal_history"]], ["PF_NEW"])
            finally:
                scanner.STATE_PATH = original_path
                scanner.STATE_LOCK_PATH = original_lock


class Scanner5BasketSnapshotTests(unittest.TestCase):
    def test_snapshot_uses_latest_btc_direction_and_sorts_each_basket(self):
        metrics = {
            "PF_A": {"six_hour_change": -5.0, "adx": 20.0, "plus_di": 8.0, "minus_di": 18.0, "er": -0.2, "score": 4.0, "direction": "SELL"},
            "PF_B": {"six_hour_change": -2.0, "adx": 30.0, "plus_di": 7.0, "minus_di": 22.0, "er": -0.5, "score": 15.0, "direction": "SELL"},
            "PF_C": {"six_hour_change": -8.0, "adx": 25.0, "plus_di": 5.0, "minus_di": 20.0, "er": -0.3, "score": 7.5, "direction": "SELL"},
            "PF_D": {"six_hour_change": 9.0, "adx": 40.0, "plus_di": 25.0, "minus_di": 5.0, "er": 0.8, "score": 32.0, "direction": "BUY"},
        }
        state = {
            "btc_scan_lifecycle": {"direction": "SELL", "cross_time_ms": 123456},
            "six_hour_universe_cache": {
                "complete": True, "bucket_start_ms": 600000,
                "metrics": metrics,
            },
        }
        engine.refresh_basket_snapshot(state)
        snapshot = state["last_baskets"]
        self.assertEqual(snapshot["direction"], "SELL")
        self.assertEqual(snapshot["cross_time_ms"], 123456)
        self.assertEqual([x["symbol"] for x in snapshot["movers"]], ["PF_C", "PF_A", "PF_B"])
        self.assertEqual([x["symbol"] for x in snapshot["adx_er"]], ["PF_B", "PF_C", "PF_A"])
        self.assertNotIn("PF_D", [x["symbol"] for x in snapshot["movers"] + snapshot["adx_er"]])

    def test_incomplete_cache_does_not_replace_last_complete_basket_snapshot(self):
        previous = {"direction": "BUY", "movers": [{"symbol": "PF_KEEP"}], "adx_er": []}
        state = {
            "btc_scan_lifecycle": {"direction": "SELL", "cross_time_ms": 456},
            "last_baskets": previous,
            "six_hour_universe_cache": {
                "complete": False, "metrics": {
                    "PF_PARTIAL": {"six_hour_change": -9.0, "direction": "SELL", "score": 9.0, "adx": 20.0, "er": -0.4}
                },
            },
        }
        engine.refresh_basket_snapshot(state)
        self.assertEqual(state["last_baskets"], previous)

    def test_remove_from_basket_removes_symbol_from_both_saved_lists(self):
        state = {
            "last_basket": [{"symbol": "PF_A"}, {"symbol": "PF_B"}],
            "last_baskets": {
                "direction": "BUY",
                "movers": [{"symbol": "PF_A"}, {"symbol": "PF_B"}],
                "adx_er": [{"symbol": "PF_B"}, {"symbol": "PF_A"}],
            },
        }
        engine.remove_from_basket(state, "PF_A")
        self.assertEqual([x["symbol"] for x in state["last_baskets"]["movers"]], ["PF_B"])
        self.assertEqual([x["symbol"] for x in state["last_baskets"]["adx_er"]], ["PF_B"])

    def test_removing_member_refills_only_same_basket_direction(self):
        metrics = {}
        for i in range(1, 13):
            metrics[f"PF_UP{i:02d}"] = {
                "six_hour_change": float(i), "adx": 30.0,
                "plus_di": 20.0, "minus_di": 5.0,
                "er": 0.5, "score": float(i), "direction": "BUY",
            }
            metrics[f"PF_DOWN{i:02d}"] = {
                "six_hour_change": -float(i), "adx": 30.0,
                "plus_di": 5.0, "minus_di": 20.0,
                "er": -0.5, "score": float(i), "direction": "SELL",
            }
        state = {
            "btc_scan_lifecycle": {"direction": "BUY", "cross_time_ms": 123},
            "six_hour_universe_cache": {
                "complete": True, "bucket_start_ms": 600000, "metrics": metrics,
            },
        }
        engine.refresh_basket_snapshot(state)
        before_movers = [x["symbol"] for x in state["last_baskets"]["movers"]]
        before_adx = [x["symbol"] for x in state["last_baskets"]["adx_er"]]
        self.assertEqual(len(before_movers), 10)
        self.assertEqual(len(before_adx), 10)
        removed = before_movers[0]

        engine.remove_from_basket(state, removed, "6H_MOVERS", "BUY")

        after_movers = [x["symbol"] for x in state["last_baskets"]["movers"]]
        after_adx = [x["symbol"] for x in state["last_baskets"]["adx_er"]]
        self.assertEqual(len(after_movers), 10)
        self.assertNotIn(removed, after_movers)
        self.assertEqual(after_movers[-1], "PF_UP02")
        self.assertEqual(after_adx, before_adx)
        self.assertEqual(
            [x[0] for x in engine._select_allowed_baskets(
                "BUY", metrics, set(), state["basket_exclusions"]
            )[0]],
            after_movers,
        )
        self.assertEqual(
            [x[0] for x in engine._select_allowed_baskets(
                "SELL", metrics, set(), state["basket_exclusions"]
            )[0]],
            [f"PF_DOWN{i:02d}" for i in range(12, 2, -1)],
        )

    def test_automatic_report_no_longer_contains_basket_lists(self):
        with patch.object(scanner, "context_text", return_value="market status"), \
             patch.object(scanner, "report_indicator_lines", return_value=[]):
            report = scanner.build_message(
                [], {"last_basket": [{"symbol": "PF_HIDDEN"}]}, {},
                manual=False, basket=[{"symbol": "PF_HIDDEN"}],
            )
        self.assertNotIn("ALLOWED FUTURES BASKETS", report)
        self.assertNotIn("PF_HIDDEN", report)

    def test_manual_report_uses_saved_latest_btc_direction_for_baskets(self):
        state = {
            "last_baskets": {"direction": "SELL", "cross_time_ms": 123456},
            "btc_scan_lifecycle": {"direction": "SELL", "cross_time_ms": 123456},
            "daily_signal_history": [],
            "last_filter_report": {"report_version": "scanner5-four-stage-v1", "gate": {"active": False, "reason": "ended"}},
        }
        with patch.object(scanner, "context_text", return_value="market status"), \
             patch.object(scanner, "report_indicator_lines", return_value=[]):
            report = scanner.build_message([], state, {}, manual=True)
        self.assertIn("جهت آخرین تقاطع بیت‌کوین و مبنای سبدها: SELL", report)


    def test_mover_basket_fills_ten_valid_assets_in_btc_direction(self):
        metrics = {}
        for i in range(1, 13):
            metrics[f"PF_UP{i:02d}"] = {"six_hour_change": float(i), "score": None}
            metrics[f"PF_DOWN{i:02d}"] = {"six_hour_change": -float(i), "score": None}
        metrics["PF_NO_DATA"] = {"six_hour_change": None}
        metrics["PF_NONFINITE"] = {"six_hour_change": float("nan")}

        buy, _ = engine._select_allowed_baskets("BUY", metrics, set())
        sell, _ = engine._select_allowed_baskets("SELL", metrics, set())

        self.assertEqual(len(buy), 10)
        self.assertEqual([x[0] for x in buy],
                         [f"PF_UP{i:02d}" for i in range(12, 2, -1)])
        self.assertEqual(len(sell), 10)
        self.assertEqual([x[0] for x in sell],
                         [f"PF_DOWN{i:02d}" for i in range(12, 2, -1)])
        self.assertNotIn("PF_NO_DATA", [x[0] for x in buy + sell])
        self.assertNotIn("PF_NONFINITE", [x[0] for x in buy + sell])


class IndependentEngineCopyTests(unittest.TestCase):
    def test_engine_copies_are_full_parallel_implementations_with_only_btc_gate_difference(self):
        import inspect
        source1 = inspect.getsource(engine1.run_engine_cycle)
        source2 = inspect.getsource(engine2.run_engine_cycle)
        normalized1 = source1
        normalized2 = source2
        normalized1 = normalized1.replace('gate_timeframe = "1h"', 'gate_timeframe = "BTC_TF"')
        normalized2 = normalized2.replace('gate_timeframe = "30m"', 'gate_timeframe = "BTC_TF"')
        normalized1 = normalized1.replace('engine_version = ENGINE_VERSION', 'engine_version = ENGINE_VER')
        normalized2 = normalized2.replace('engine_version = ENGINE_VERSION + "-btc30m"', 'engine_version = ENGINE_VER')
        normalized1 = normalized1.replace('lifecycle_key = "btc_scan_lifecycle"', 'lifecycle_key = BTC_LIFECYCLE')
        normalized2 = normalized2.replace('lifecycle_key = "btc_scan_lifecycle_30m"', 'lifecycle_key = BTC_LIFECYCLE')
        normalized1 = normalized1.replace('_btc_gate(state, timeframe="1h", lifecycle_key=None)', '_btc_gate(state, timeframe="BTC_TF", lifecycle_key=None, ALIGNMENT_OPTION)')
        normalized2 = normalized2.replace('_btc_gate(state, timeframe="1h", lifecycle_key=None, require_1h_alignment=False)', '_btc_gate(state, timeframe="BTC_TF", lifecycle_key=None, ALIGNMENT_OPTION)')
        normalized2 = normalized2.replace(', require_1h_alignment=True', '')
        for engine_number in (1, 2):
            normalized1 = normalized1.replace(
                f"scanner5-four-stage-v1-engine-{engine_number}",
                "scanner5-four-stage-v1-engine-N"
            )
            normalized2 = normalized2.replace(
                f"scanner5-four-stage-v1-engine-{engine_number}",
                "scanner5-four-stage-v1-engine-N"
            )
        self.assertEqual(normalized1, normalized2)
        self.assertEqual(engine1.ENGINE_VERSION, engine2.ENGINE_VERSION)
        self.assertEqual(engine1.run_engine_cycle.__module__, "scanner5_engine_1")
        self.assertEqual(engine2.run_engine_cycle.__module__, "scanner5_engine_2")

    def test_both_independent_copies_can_emit_signals_from_the_same_shared_basket(self):
        candles = sample_candles()
        now_ms = int(time.time() * 1000)
        gate = {
            "direction": "BUY",
            "cross": {"direction": "BUY", "time": now_ms - 60_000},
            "cross_confirmed_ms": now_ms - 30_000,
            "btc_smc": {"bias": 1},
            "scan_started_ms": now_ms,
            "scan_ends_ms": now_ms + engine1.BTC_WINDOW_MS,
        }
        cache = {
            "complete": True, "bucket_start_ms": 1, "failed": [],
            "metrics": {"PF_TEST": {
                "six_hour_change": 10.0, "adx": 32.0, "plus_di": 28.0,
                "minus_di": 12.0, "er": 0.5, "score": 16.0, "direction": "BUY"
            }}
        }
        tickers = {"PF_TEST": {"last": "110", "lastTime": "2026-12-12T19:00:00.000Z"}}
        shared_basket = {
            "six_hour_universe_cache": cache,
            "basket_refresh_done": True,
        }
        shared_basket_before = __import__("copy").deepcopy(shared_basket)
        for module in (engine1, engine2):
            patchers = [
                patch.object(module, "_btc_gate", return_value=(gate, {"active": True})),
                patch.object(module, "_refresh_six_hour_universe", return_value=cache),
                patch.object(module, "_regular_macd_direction", return_value="BUY"),
                patch.object(module.sc, "last_closed_cross",
                             return_value={"direction": "BUY", "time": now_ms}),
                patch.object(module, "_macd_signal_line_12_26_9", return_value=[4.0, 2.0, 3.0, 2.0, 5.0]),
                patch.object(module, "_impulse_signal_line",
                             side_effect=[[4.0, 2.0, 3.0, 2.0, 5.0], [4.0, 2.0, 3.0, 2.0, 5.0]]),
            ]
            for patcher in patchers:
                patcher.start()
                self.addCleanup(patcher.stop)
        shared_patchers = [
            patch.object(scanner, "fetch_candles", return_value=candles),
            patch.object(scanner, "get_tickers", return_value=tickers),
            patch.object(scanner, "last_trade_price", return_value=110.0),
        ]
        for patcher in shared_patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        outputs = scanner.run_engine_cycles_concurrently(
            {1: engine1.run_engine_cycle, 2: engine2.run_engine_cycle},
            {"1": {}, "2": {}}, tickers, shared_basket
        )
        state1, signals1, basket1, funnel1, report1 = outputs["1"]["result"]
        state2, signals2, basket2, funnel2, report2 = outputs["2"]["result"]
        self.assertEqual(len(signals1), 1)
        self.assertEqual(len(signals2), 1)
        self.assertEqual(signals1[0]["engine_version"], engine1.ENGINE_VERSION)
        self.assertEqual(signals2[0]["engine_version"], engine2.ENGINE_VERSION + "-btc30m")
        self.assertEqual([x["symbol"] for x in basket1], ["PF_TEST"])
        self.assertEqual([x["symbol"] for x in basket2], ["PF_TEST"])
        self.assertIsNot(state1, state2)
        self.assertEqual(shared_basket, shared_basket_before)
        self.assertEqual(funnel1["chain_valid"], True)
        self.assertEqual(funnel2["chain_valid"], True)

    def test_engine_cycles_run_in_parallel_and_failure_is_isolated(self):
        barrier = threading.Barrier(2)
        sessions = {}
        def motor_one(state, tickers, shared_basket=None):
            sessions[1] = scanner._active_http_session()
            barrier.wait(timeout=3)
            state["completed"] = "motor-1"
            return state, [], [], {"chain_valid": True}, {"active": True}
        def motor_two(state, tickers, shared_basket=None):
            sessions[2] = scanner._active_http_session()
            barrier.wait(timeout=3)
            raise RuntimeError("simulated motor 2 failure")
        outputs = scanner.run_engine_cycles_concurrently(
            {1: motor_one, 2: motor_two},
            {"1": {}, "2": {}}, {}, {"basket_refresh_done": True}
        )
        self.assertEqual(outputs["1"]["result"][0]["completed"], "motor-1")
        self.assertIn("error", outputs["2"])
        self.assertIsNot(sessions[1], sessions[2])

    def test_engine_copies_use_only_their_own_btc_gate_and_lifecycle(self):
        calls1, calls2 = [], []
        with patch.object(engine1, "_btc_gate", side_effect=lambda state, **kw:
                          (None, {"active": False, "reason": "test"})) as gate1, \
             patch.object(engine2, "_btc_gate", side_effect=lambda state, **kw:
                          (None, {"active": False, "reason": "test"})) as gate2:
            state1, signals1, basket1, report1, btc1 = engine1.run_engine_cycle({}, {})
            state2, signals2, basket2, report2, btc2 = engine2.run_engine_cycle({}, {})
        self.assertEqual(gate1.call_args.kwargs["timeframe"], "1h")
        self.assertEqual(gate1.call_args.kwargs["lifecycle_key"], "btc_scan_lifecycle")
        self.assertEqual(gate2.call_args.kwargs["timeframe"], "30m")
        self.assertEqual(gate2.call_args.kwargs["lifecycle_key"], "btc_scan_lifecycle_30m")
        self.assertIsNot(state1, state2)
        self.assertEqual(state1["last_filter_report"]["report_version"],
                         "scanner5-four-stage-v1-engine-1")
        self.assertEqual(state2["last_filter_report"]["report_version"],
                         "scanner5-four-stage-v1-engine-2")


class MotorLabelAndReportHeadingTests(unittest.TestCase):
    def test_all_report_types_have_explicit_motor_and_signal_scope(self):
        self.assertEqual(
            scanner.report_heading("automatic", 1, 1),
            "SMC برقرار نیست\nگزارش اتومات شماره 1 | موتور 1"
        )
        self.assertEqual(
            scanner.report_heading("automatic", 2, 2),
            "SMC برقرار نیست\nگزارش اتومات شماره 2 | موتور 2"
        )
        self.assertEqual(
            scanner.report_heading("manual", 2),
            "SMC برقرار نیست\nگزارش دستی | موتور 2 | سیگنال‌های روزانه موتور 2"
        )
        self.assertEqual(
            scanner.report_heading("daily_aggregate", 1, 3),
            "SMC برقرار نیست\nگزارش تجمیعی روزانه شماره 3 | موتور 1 | سیگنال‌های روزانه موتور 1"
        )
        self.assertEqual(
            scanner.report_heading("pending", 2),
            "SMC برقرار نیست\nگزارش اتومات معوق | موتور 2"
        )

    def test_btc_started_notifications_identify_the_owning_motor(self):
        now_ms = int(time.time() * 1000)
        notifications = []
        for module, interval_ms, expected in (
            (engine1, 60 * 60 * 1000, "BTC STARTED | MOTOR 1"),
            (engine2, 30 * 60 * 1000, "BTC STARTED | MOTOR 2"),
        ):
            cross = {"direction": "BUY", "time": now_ms - interval_ms - 1000, "index": 299}
            with patch.object(module.sc, "fetch_candles", return_value=[]), \
                 patch.object(module.sc, "last_closed_cross", return_value=cross), \
                 patch.object(module.sc, "impulse", return_value=([1.0], [0.0])), \
                 patch.object(module, "_btc_smc_confirmation", return_value={"bias": 1}), \
                 patch.object(module.sc, "calculate_technical_rating", return_value="BUY"), \
                 patch.object(module.sc, "send_text",
                              side_effect=lambda message: notifications.append(message) or True):
                gate, report = module._btc_gate({}, timeframe="1h" if module is engine1 else "30m")
            self.assertIsNotNone(gate)
            self.assertTrue(report["active"])
            self.assertIn(expected, notifications[-1])

    def test_full_engine_source_copies_remain_identical_except_btc_gate_configuration(self):
        from pathlib import Path
        source1 = Path(engine1.__file__).read_text(encoding="utf-8")
        source2 = Path(engine2.__file__).read_text(encoding="utf-8")
        def normalize(source, engine_id):
            start = source.find("def _btc_smc_confirmation(")
            end = source.find("\ndef _btc_gate(", start)
            if start >= 0 and end >= 0:
                source = source[:start] + "def _btc_smc_confirmation(BTC_GATE_HELPER):\n    pass\n" + source[end+1:]
            start = source.find("def _btc_gate(")
            end = source.find("\ndef run_engine_cycle(", start)
            if start >= 0 and end >= 0:
                source = source[:start] + "def _btc_gate(BTC_GATE_IMPLEMENTATION):\n    pass\n" + source[end+1:]
            source = source.replace(f"MOTOR_ID = {engine_id}", "MOTOR_ID = ENGINE_ID")
            source = source.replace(f"engine_id = {engine_id}", "engine_id = ENGINE_ID")
            source = source.replace(
                f'gate_timeframe = "{ "1h" if engine_id == 1 else "30m" }"',
                'gate_timeframe = "BTC_TIMEFRAME"'
            )
            source = source.replace(
                'engine_version = ENGINE_VERSION' if engine_id == 1
                else 'engine_version = ENGINE_VERSION + "-btc30m"',
                'engine_version = ENGINE_VERSION'
            )
            source = source.replace(
                'lifecycle_key = "btc_scan_lifecycle"' if engine_id == 1
                else 'lifecycle_key = "btc_scan_lifecycle_30m"',
                'lifecycle_key = "btc_scan_lifecycle"'
            )
            source = source.replace(
                'def _btc_gate(state=None, timeframe="1h", lifecycle_key=None):' if engine_id == 1
                else 'def _btc_gate(state=None, timeframe="1h", lifecycle_key=None, require_1h_alignment=False):',
                'def _btc_gate(state=None, timeframe="BTC_TIMEFRAME", lifecycle_key=None, ALIGNMENT_OPTION):'
            )
            if engine_id == 2:
                source = source.replace(", require_1h_alignment=True, no_window_scan=", ", no_window_scan=")
            alignment_marker = "# Motor 1 only:" if engine_id == 1 else "# Motor 2 only:"
            alignment_start = source.find(alignment_marker)
            if alignment_start >= 0:
                alignment_end = source.find('    cross_time_ms = int(cross["time"])', alignment_start)
                source = source[:alignment_start] + "    # BTC_HIGHER_TIMEFRAME_ALIGNMENT\n" + source[alignment_end:]
            source = source.replace(
                f"scanner5-four-stage-v1-engine-{engine_id}",
                "scanner5-four-stage-v1-engine-ENGINE"
            )
            source = source.replace(f"MOTOR {engine_id}", "MOTOR ENGINE")
            return source
        self.assertEqual(normalize(source1, 1), normalize(source2, 2))


class Scanner5WorkflowContinuityTests(unittest.TestCase):
    def test_one_serial_live_workflow_always_queues_next_session_from_latest_main(self):
        workflow_path = Path(__file__).resolve().parents[1] / ".github" / "workflows"
        workflow_files = list(workflow_path.glob("*.yml")) + list(workflow_path.glob("*.yaml"))
        self.assertEqual([path.name for path in workflow_files], ["scanner5-live.yml"])
        content = (workflow_path / "scanner5-live.yml").read_text(encoding="utf-8")
        scan_job = content.split("  scan:", 1)[1].split("\n  continue:", 1)[0]
        self.assertIn("group: scanner5-live", scan_job)
        self.assertIn("cancel-in-progress: false", scan_job)
        self.assertIn("group: scanner5-orchestrator", content)
        self.assertIn("cancel-in-progress: false", content.split("jobs:", 1)[0])
        self.assertEqual(content.count("Clean inactive runs"), 0)
        self.assertNotIn("Preserving active Scanner 5 run", content)
        self.assertIn("ref: main", scan_job)
        self.assertNotIn("Queue the next continuous session", scan_job)
        continue_job = content.split("  continue:", 1)[1]
        self.assertIn("needs: scan", content)
        self.assertIn("if: always() && (needs.scan.result == 'success' || needs.scan.result == 'failure')", content)
        self.assertEqual(content.count("group: scanner5-live"), 1)
        self.assertIn("Queue the next continuous session even if the scan job times out", continue_job)
        self.assertIn("gh workflow run scanner5-live.yml --ref main", continue_job)
        self.assertIn("validation_retry", content)
        self.assertEqual(content.count("Preserving completed run"), 0)
        self.assertLessEqual(continuous.SESSION_MINUTES, 340)
        self.assertIn("needs.validate.result == 'failure'", content)
        self.assertIn("inputs.validation_retry != true", content)
        self.assertIn('gh workflow run scanner5-live.yml --ref main --repo "$GITHUB_REPOSITORY" -f validation_retry=true', content)
        self.assertEqual(content.count('if [[ "$run_id" -lt "$GITHUB_RUN_ID" ]]; then'), 0)
        self.assertEqual(content.count("Preserving newer run"), 0)




class Scanner5TenCandleBTCTimingTests(unittest.TestCase):
    def test_motor_window_lengths_are_ten_candles_on_each_motor_timeframe(self):
        self.assertEqual(engine1.BTC_CROSS_MAX_AGE_CANDLES, 10)
        self.assertEqual(engine2.BTC_CROSS_MAX_AGE_CANDLES, 10)
        self.assertEqual(engine1.BTC_WINDOW_MS, 10 * 60 * 60 * 1000)
        self.assertEqual(engine2.BTC_WINDOW_MS, 10 * 30 * 60 * 1000)

    def test_both_motors_accept_initial_confirmation_inside_tenth_candle(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        for module, timeframe, lifecycle_key, interval in (
            (engine1, "1h", "btc_scan_lifecycle", 60 * 60 * 1000),
            (engine2, "30m", "btc_scan_lifecycle_30m", 30 * 60 * 1000),
        ):
            cross = {
                "direction": "BUY",
                "time": now_ms - 9 * interval,
                "index": len(candles) - 10,
            }
            with patch.object(module.time, "time", return_value=now_ms / 1000), \
                 patch.object(scanner, "fetch_candles", return_value=candles), \
                 patch.object(scanner, "last_closed_cross", return_value=cross), \
                 patch.object(scanner, "calculate_technical_rating", return_value="BUY"), \
                 patch.object(scanner, "impulse", return_value=([2.0], [1.0])), \
                 patch.object(module, "_btc_smc_confirmation", return_value={"bias": 1}), \
                 patch.object(scanner, "send_text", return_value=True):
                gate, report = module._btc_gate(
                    {}, timeframe=timeframe, lifecycle_key=lifecycle_key,
                    require_1h_alignment=(module is engine2),
                )
            self.assertTrue(report["active"], (module.MOTOR_ID, report))
            self.assertEqual(gate["direction"], "BUY")
            self.assertEqual(gate["scan_ends_ms"], gate["scan_started_ms"] + module.BTC_WINDOW_MS)

    def test_both_motors_expire_initial_confirmation_after_tenth_candle_deadline(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        for module, timeframe, lifecycle_key, interval in (
            (engine1, "1h", "btc_scan_lifecycle", 60 * 60 * 1000),
            (engine2, "30m", "btc_scan_lifecycle_30m", 30 * 60 * 1000),
        ):
            cross = {
                "direction": "BUY",
                "time": now_ms - 12 * interval,
                "index": len(candles) - 13,
            }
            state = {}
            with patch.object(module.time, "time", return_value=now_ms / 1000), \
                 patch.object(scanner, "fetch_candles", return_value=candles), \
                 patch.object(scanner, "last_closed_cross", return_value=cross):
                gate, report = module._btc_gate(
                    state, timeframe=timeframe, lifecycle_key=lifecycle_key,
                    require_1h_alignment=(module is engine2),
                )
            self.assertIsNone(gate)
            self.assertIn("expired after 10 closed candles", report["reason"])
            self.assertEqual(state[lifecycle_key]["status"], "expired")

    def test_waiting_candidate_expires_after_ten_candles_even_if_latest_cross_disappears(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        for module, timeframe, lifecycle_key, interval in (
            (engine1, "1h", "btc_scan_lifecycle", 60 * 60 * 1000),
            (engine2, "30m", "btc_scan_lifecycle_30m", 30 * 60 * 1000),
        ):
            state = {lifecycle_key: {
                "status": "pending", "direction": "BUY",
                "cross_time_ms": now_ms - 12 * interval,
                "cross_confirmed_ms": now_ms - 11 * interval,
            }}
            with patch.object(module.time, "time", return_value=now_ms / 1000), \
                 patch.object(scanner, "fetch_candles", return_value=candles), \
                 patch.object(module, "_newest_reversal_cross", return_value=None), \
                 patch.object(scanner, "last_closed_cross", return_value=None):
                gate, report = module._btc_gate(
                    state, timeframe=timeframe, lifecycle_key=lifecycle_key,
                    require_1h_alignment=(module is engine2),
                )
            self.assertIsNone(gate)
            self.assertIn("expired after 10 closed candles", report["reason"])
            self.assertEqual(state[lifecycle_key]["status"], "expired")

    def test_pending_candidate_checks_opposite_cross_each_cycle_for_both_motors(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        for module, timeframe, lifecycle_key, interval in (
            (engine1, "1h", "btc_scan_lifecycle", 60 * 60 * 1000),
            (engine2, "30m", "btc_scan_lifecycle_30m", 30 * 60 * 1000),
        ):
            state = {lifecycle_key: {
                "status": "pending", "direction": "BUY",
                "cross_time_ms": now_ms - interval,
                "cross_confirmed_ms": now_ms,
            }}
            reversal = {"direction": "SELL", "time": now_ms - interval // 2, "index": 10}
            with patch.object(module.time, "time", return_value=now_ms / 1000), \
                 patch.object(scanner, "fetch_candles", return_value=candles), \
                 patch.object(module, "_newest_reversal_cross", return_value=reversal) as check, \
                 patch.object(scanner, "last_closed_cross", return_value=reversal):
                module._btc_gate(
                    state, timeframe=timeframe, lifecycle_key=lifecycle_key,
                    require_1h_alignment=(module is engine2),
                )
            check.assert_called_once()
            self.assertEqual(state[lifecycle_key]["direction"], "SELL")
            self.assertEqual(state[lifecycle_key]["cross_time_ms"], reversal["time"])


class Scanner5MotorAlignmentAndDailyMaintenanceTests(unittest.TestCase):
    def test_motor1_requires_btc_4h_technical_rating_to_match_recent_1h_cross(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        cross = {"direction": "BUY", "time": now_ms - 2 * 60 * 60 * 1000,
                 "index": len(candles) - 1}

        with patch.object(scanner, "fetch_candles", return_value=candles) as fetch, \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(scanner, "calculate_technical_rating", return_value="SELL"), \
             patch.object(engine1, "_btc_smc_confirmation") as smc, \
             patch.object(scanner, "send_text", return_value=True):
            state = {}
            gate, report = engine1._btc_gate(state, timeframe="1h")
        self.assertIsNone(gate)
        self.assertFalse(report["active"])
        self.assertEqual(fetch.call_args_list[1].args, ("PF_XBTUSD", "4h"))
        smc.assert_not_called()

        with patch.object(scanner, "fetch_candles", return_value=candles), \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(scanner, "calculate_technical_rating", return_value="BUY"), \
             patch.object(engine1, "_btc_smc_confirmation", return_value={"bias": 1, "breakout_close": 101.0}), \
             patch.object(scanner, "send_text", return_value=True):
            gate, report = engine1._btc_gate({}, timeframe="1h")
        self.assertTrue(report["active"])
        self.assertEqual(gate["direction"], "BUY")

    def test_motor1_rejects_1h_cross_older_than_ten_closed_candles(self):
        now_ms = int(time.time() * 1000)
        candles = sample_candles()
        cross = {"direction": "BUY", "time": now_ms - 12 * 60 * 60 * 1000,
                 "index": len(candles) - 12}
        with patch.object(scanner, "fetch_candles", return_value=candles), \
             patch.object(scanner, "last_closed_cross", return_value=cross):
            gate, report = engine1._btc_gate({}, timeframe="1h")
        self.assertIsNone(gate)
        self.assertIn("expired after 10 closed candles", report["reason"])
    
    def test_both_motors_use_live_price_breakout_not_closed_candle_breakout(self):
        import scanner5_display as display
        candles = [
            scanner.Candle(0, 98, 99, 97, 98.5, 1),
            scanner.Candle(900_000, 99, 100, 98, 99.5, 1),
            scanner.Candle(1_800_000, 100, 102, 99, 101, 1),
        ]
        box = SimpleNamespace(bias=1, created_index=0, bar_high=100, bar_low=98)
        for module in (engine1, engine2):
            with patch.object(display, "_smc_build_order_blocks",
                              side_effect=lambda cs, length, kind, return_latest:
                              [(kind, box)] if kind == "internal" else []), \
                 patch.object(scanner, "get_tickers",
                              return_value={"PF_XBTUSD": {"last": "100.5"}}):
                result = module._btc_smc_confirmation(candles, "BUY")
            self.assertEqual(result["confirmation_type"], "live_price_breakout")
            self.assertEqual(result["live_price"], 100.5)

            with patch.object(display, "_smc_build_order_blocks",
                              side_effect=lambda cs, length, kind, return_latest:
                              [(kind, box)] if kind == "internal" else []), \
                 patch.object(scanner, "get_tickers",
                              return_value={"PF_XBTUSD": {"last": "99.9"}}):
                self.assertIsNone(module._btc_smc_confirmation(candles, "BUY"))

    def test_motor2_requires_btc_1h_impulse_direction_to_match_30m_cross(self):
        now_ms = int(time.time() * 1000)
        cross = {"direction": "SELL", "time": now_ms - 60 * 60 * 1000,
                 "index": 10}
        candles = sample_candles()

        with patch.object(scanner, "fetch_candles", return_value=candles) as fetch, \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(scanner, "calculate_technical_rating", return_value="SELL"), \
             patch.object(scanner, "impulse", return_value=([1.0], [0.0])), \
             patch.object(engine2, "_btc_smc_confirmation") as smc, \
             patch.object(scanner, "send_text", return_value=True):
            state = {}
            gate, report = engine2._btc_gate(
                state, timeframe="30m",
                lifecycle_key="btc_scan_lifecycle_30m",
                require_1h_alignment=True,
            )
        self.assertIsNone(gate)
        self.assertFalse(report["active"])
        self.assertEqual(fetch.call_args_list[1].args, ("PF_XBTUSD", "4h"))
        self.assertEqual(fetch.call_args_list[2].args, ("PF_XBTUSD", "1h"))
        smc.assert_not_called()
        self.assertNotIn("btc_scan_lifecycle", state)

        with patch.object(scanner, "fetch_candles", return_value=candles), \
             patch.object(scanner, "last_closed_cross", return_value=cross), \
             patch.object(scanner, "calculate_technical_rating", return_value="SELL"), \
             patch.object(scanner, "impulse", return_value=([0.0], [1.0])), \
             patch.object(engine2, "_btc_smc_confirmation", return_value={"bias": -1}), \
             patch.object(scanner, "send_text", return_value=True):
            gate, report = engine2._btc_gate(
                {}, timeframe="30m",
                lifecycle_key="btc_scan_lifecycle_30m",
                require_1h_alignment=True,
            )
        self.assertTrue(report["active"])
        self.assertEqual(gate["direction"], "SELL")

    def test_motor_report_uses_its_own_initial_btc_macd_timeframe(self):
        with patch.object(scanner, "fetch_candles", return_value=sample_candles()) as fetch, \
             patch.object(scanner, "impulse", return_value=([1.0], [0.0])):
            line1 = scanner.motor_initial_macd_direction_line(1)
            line2 = scanner.motor_initial_macd_direction_line(2)
        self.assertEqual(fetch.call_args_list[0].args, ("PF_XBTUSD", "1h"))
        self.assertEqual(fetch.call_args_list[1].args, ("PF_XBTUSD", "30m"))
        self.assertIn("1h", line1)
        self.assertIn("30m", line2)
        self.assertIn("صعودی", line1)
        self.assertIn("صعودی", line2)

    def test_clear_all_signals_clears_both_motors_and_pending_but_preserves_dedupe(self):
        now = datetime.now(continuous.TEHRAN)
        old_ms = int((now - timedelta(days=30)).timestamp() * 1000)
        today_ms = int(now.timestamp() * 1000)
        state = {
            "engines": {
                "1": {
                    "daily_signal_history": [
                        {"symbol": "PF_TODAY1", "signal_time_ms": today_ms},
                        {"symbol": "PF_OLD1", "signal_time_ms": old_ms},
                    ],
                    "pending_signal_report": [
                        {"symbol": "PF_PENDING1", "signal_time_ms": today_ms},
                    ],
                    "emitted_cross_keys": ["keep-engine-1"],
                },
                "2": {
                    "daily_signal_history": [
                        {"symbol": "PF_TODAY2", "signal_time_ms": today_ms},
                        {"symbol": "PF_OLD2", "signal_time_ms": old_ms},
                    ],
                    "pending_signal_report": [
                        {"symbol": "PF_PENDING2", "signal_time_ms": today_ms},
                    ],
                    "emitted_cross_keys": ["keep-engine-2"],
                },
            },
            "daily_signal_history": [
                {"symbol": "PF_LEGACY", "signal_time_ms": old_ms},
            ],
            "pending_signal_report": [
                {"symbol": "PF_LEGACY_PENDING", "signal_time_ms": today_ms},
            ],
            "emitted_cross_keys": ["keep-global"],
        }

        def apply_mutation(mutator):
            return mutator(state)

        control = TelegramControl()
        with patch.object(scanner, "update_state_document", side_effect=apply_mutation), \
             patch.object(control, "api") as api:
            control.clear_history()

        for engine_id in ("1", "2"):
            self.assertEqual(state["engines"][engine_id]["daily_signal_history"], [])
            self.assertNotIn("pending_signal_report", state["engines"][engine_id])
            self.assertTrue(state["engines"][engine_id]["emitted_cross_keys"])
        self.assertEqual(state["daily_signal_history"], [])
        self.assertNotIn("pending_signal_report", state)
        self.assertEqual(state["emitted_cross_keys"], ["keep-global"])
        self.assertGreater(state["signal_history_cleared_at_ms"], 0)
        api.assert_called_once()

    def test_global_signal_clear_wins_against_stale_scan_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            original_path, original_lock = scanner.STATE_PATH, scanner.STATE_LOCK_PATH
            scanner.STATE_PATH = path
            scanner.STATE_LOCK_PATH = path.with_suffix(".json.lock")
            try:
                clear_at = int(time.time() * 1000)
                path.write_text(
                    __import__("json").dumps({"scanner5_v1": {
                        "signal_history_cleared_at_ms": clear_at,
                        "engines": {
                            "1": {"daily_signal_history": [], "emitted_cross_keys": ["keep1"]},
                            "2": {"daily_signal_history": [], "emitted_cross_keys": ["keep2"]},
                        },
                        "daily_signal_history": [],
                    }}),
                    encoding="utf-8",
                )
                stale = {
                    "engines": {
                        "1": {"daily_signal_history": [
                            {"symbol": "PF_STALE1", "signal_time_ms": clear_at - 10}],
                            "emitted_cross_keys": ["keep1"]},
                        "2": {"daily_signal_history": [
                            {"symbol": "PF_STALE2", "signal_time_ms": clear_at - 10}],
                            "emitted_cross_keys": ["keep2"]},
                    },
                    "daily_signal_history": [
                        {"symbol": "PF_STALE_LEGACY", "signal_time_ms": clear_at - 10}],
                }
                merged = scanner.save_state(stale)
                self.assertEqual(merged["daily_signal_history"], [])
                for engine_id in ("1", "2"):
                    self.assertEqual(merged["engines"][engine_id]["daily_signal_history"], [])
                    self.assertTrue(merged["engines"][engine_id]["emitted_cross_keys"])
            finally:
                scanner.STATE_PATH = original_path
                scanner.STATE_LOCK_PATH = original_lock

    def test_daily_aggregate_is_not_due_before_2350_tehran(self):
        with patch.object(continuous, "daily_report_sent", return_value=False):
            before = datetime(2026, 12, 13, 23, 49, tzinfo=continuous.TEHRAN)
            due = datetime(2026, 12, 13, 23, 50, tzinfo=continuous.TEHRAN)
            after = datetime(2026, 12, 13, 23, 55, tzinfo=continuous.TEHRAN)
            self.assertFalse(continuous.due_daily(before))
            self.assertTrue(continuous.due_daily(due))
            self.assertTrue(continuous.due_daily(after))


class Scanner5WorkflowRetentionTests(unittest.TestCase):
    def test_live_workflow_only_runs_the_scanner_and_does_not_self_dispatch(self):
        root = Path(__file__).resolve().parents[1]
        workflow = (root / ".github" / "workflows" / "scanner5-live.yml").read_text(encoding="utf-8")
        self.assertIn("group: scanner5-live", workflow)
        self.assertIn("cancel-in-progress: false", workflow)
        self.assertIn("timeout-minutes: 360", workflow)
        self.assertNotIn("recover-validation:", workflow)
        self.assertNotIn("  continue:", workflow)
        self.assertNotIn("gh workflow run", workflow)
        self.assertNotIn("Delete older completed workflow runs", workflow)

    def test_independent_manager_owns_continuity_and_cleanup(self):
        root = Path(__file__).resolve().parents[1]
        manager_path = root / ".github" / "workflows" / "scanner5-manager.yml"
        self.assertTrue(manager_path.exists())
        manager = manager_path.read_text(encoding="utf-8")
        self.assertIn('cron: "*/5 * * * *"', manager)
        self.assertIn("workflow_run:", manager)
        self.assertIn("types: [completed]", manager)
        self.assertIn("workflow_dispatch:", manager)
        self.assertIn("actions: write", manager)
        self.assertIn("scanner5-live.yml/runs", manager)
        self.assertIn('status == "in_progress"', manager)
        self.assertIn('status == "queued"', manager)
        self.assertIn("gh workflow run", manager)
        self.assertIn("--method DELETE", manager)
        self.assertIn("scanner5-manager.yml/runs", manager)
        self.assertIn("cancel-in-progress: false", manager)
        self.assertIn("Never cancel an in-progress scan", manager)
        self.assertIn("Keep the newest queued scan only", manager)
        self.assertIn("retaining the two newest", manager)
        self.assertIn("sort -r | tail -n +3", manager)
        self.assertNotIn("--slurp", manager)
        self.assertNotIn("scanner5_engine", manager)



if __name__ == "__main__":
    unittest.main()
