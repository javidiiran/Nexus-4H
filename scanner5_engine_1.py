#!/usr/bin/env python3
"""Scanner 5 v2: clean, sequential basket-to-signal engine."""
from __future__ import annotations
import math
import time
from datetime import datetime
from typing import Any

import scanner as sc

ENGINE_VERSION = "scanner5-standard-macd-mixed-slope-v1"
MOTOR_ID = 1
BASKET_SIZE = 10
SIX_HOUR_MS = 6 * 60 * 60 * 1000
SIX_HOUR_BATCH_SIZE = 6
SIX_HOUR_CACHE_RETRIES = 3
FINAL_WINDOW_MS = 30 * 60 * 1000
BTC_CROSS_MAX_AGE_CANDLES = 10
BTC_WINDOW_CANDLES = 10
BTC_WINDOW_INTERVAL_MS = (60 if MOTOR_ID == 1 else 30) * 60 * 1000
BTC_WINDOW_MS = BTC_WINDOW_CANDLES * BTC_WINDOW_INTERVAL_MS
STAGES = ("macd_signal_slope_15m", "macd_signal_slope_5m", "macd_signal_slope_1m")
STAGE_LABELS = {
    "macd_signal_slope_15m": "۱) هم‌جهتی شیب خط سیگنال MACD پانزده‌دقیقه‌ای",
    "macd_signal_slope_5m": "۲) MACD معمولی پنج‌دقیقه؛ شیب مثبت و منفی در ۱۰ کندل و شیب آخر هم‌جهت",
    "macd_signal_slope_1m": "۳) MACD معمولی یک‌دقیقه؛ شیب مثبت و منفی در ۱۰ کندل و شیب آخر هم‌جهت (مهلت ۳۰ دقیقه)",
}


def _num(value):
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _aggregate_six_hour_candles(hourly_candles, now_ms=None):
    """Aggregate complete UTC-aligned groups of six closed 1h candles."""
    now_ms = int(time.time() * 1000) if now_ms is None else int(now_ms)
    grouped = {}
    for candle in hourly_candles:
        stamp = int(candle.time)
        if stamp % 3_600_000:
            continue
        bucket = (stamp // SIX_HOUR_MS) * SIX_HOUR_MS
        if bucket + SIX_HOUR_MS > now_ms:
            continue
        grouped.setdefault(bucket, {})[stamp] = candle
    output = []
    for bucket in sorted(grouped):
        hours = grouped[bucket]
        expected = [bucket + i * 3_600_000 for i in range(6)]
        if any(stamp not in hours for stamp in expected):
            continue
        bars = [hours[stamp] for stamp in expected]
        output.append(sc.Candle(
            bucket, bars[0].open, max(x.high for x in bars),
            min(x.low for x in bars), bars[-1].close,
            sum(x.volume for x in bars),
        ))
    return output


def _adx_er_metrics(candles, length=14):
    """Return Wilder ADX/DI and signed Kaufman ER from closed 6h bars."""
    n = len(candles)
    if n < 2 * length + 1:
        return None
    plus_dm = [0.0] * n
    minus_dm = [0.0] * n
    tr = [0.0] * n
    for i in range(1, n):
        up = candles[i].high - candles[i-1].high
        down = candles[i-1].low - candles[i].low
        plus_dm[i] = up if up > down and up > 0 else 0.0
        minus_dm[i] = down if down > up and down > 0 else 0.0
        tr[i] = max(
            candles[i].high-candles[i].low,
            abs(candles[i].high-candles[i-1].close),
            abs(candles[i].low-candles[i-1].close),
        )
    sm_tr = [None] * n
    sm_plus = [None] * n
    sm_minus = [None] * n
    first = length
    sm_tr[first] = sum(tr[1:first+1])
    sm_plus[first] = sum(plus_dm[1:first+1])
    sm_minus[first] = sum(minus_dm[1:first+1])
    for i in range(first+1, n):
        sm_tr[i] = sm_tr[i-1] - sm_tr[i-1]/length + tr[i]
        sm_plus[i] = sm_plus[i-1] - sm_plus[i-1]/length + plus_dm[i]
        sm_minus[i] = sm_minus[i-1] - sm_minus[i-1]/length + minus_dm[i]
    dx = [None] * n
    pdi = [None] * n
    mdi = [None] * n
    for i in range(first, n):
        if not sm_tr[i]:
            continue
        pdi[i] = 100.0 * sm_plus[i] / sm_tr[i]
        mdi[i] = 100.0 * sm_minus[i] / sm_tr[i]
        denom = pdi[i] + mdi[i]
        dx[i] = 100.0 * abs(pdi[i]-mdi[i]) / denom if denom else 0.0
    seed = 2*length-1
    if any(v is None for v in dx[first:seed+1]):
        return None
    adx = sum(dx[first:seed+1]) / length
    for i in range(seed+1, n):
        adx = (adx*(length-1)+dx[i])/length
    net = candles[-1].close-candles[-1-length].close
    path = sum(abs(candles[i].close-candles[i-1].close)
               for i in range(n-length, n))
    er = net/path if path > 0 else 0.0
    plus_now = float(pdi[-1] or 0.0)
    minus_now = float(mdi[-1] or 0.0)
    direction = (
        "BUY" if er > 0 and plus_now > minus_now else
        "SELL" if er < 0 and minus_now > plus_now else None
    )
    return {
        "adx": float(adx), "plus_di": plus_now, "minus_di": minus_now,
        "er": float(er), "score": float(adx * abs(er)),
        "direction": direction,
    }


def _six_hour_metrics(candles_6h):
    if len(candles_6h) < 2:
        return None
    previous = candles_6h[-2].close
    current = candles_6h[-1].close
    if previous <= 0:
        return None
    change = (current / previous - 1.0) * 100.0
    # A new contract can qualify for the six-hour mover basket before it
    # has enough history for ADX(14). Keep its return; omit only ADX/ER ranking.
    trend = _adx_er_metrics(candles_6h)
    return {"six_hour_change": float(change), **(trend or {})}


def _refresh_six_hour_universe(state, excluded):
    """Refresh six-hour closed-candle metrics in small batches, cached per UTC 6h bar."""
    now_ms = int(time.time() * 1000)
    bucket_start = (now_ms // SIX_HOUR_MS) * SIX_HOUR_MS - SIX_HOUR_MS
    universe = [
        symbol for symbol in sc.get_instruments()
        if symbol not in ("PF_XBTUSD", "PF_XAUTUSD") and symbol not in excluded
    ]
    refresh_bucket_start = (now_ms // 3_600_000) * 3_600_000
    cache = state.get("six_hour_universe_cache")
    if (not isinstance(cache, dict)
            or int(cache.get("refresh_bucket_start_ms", 0) or 0) != refresh_bucket_start):
        cache = {
            "bucket_start_ms": bucket_start,
            "refresh_bucket_start_ms": refresh_bucket_start,
            "metrics": {},
            "pending": list(universe),
            "attempts": {},
            "failed": [],
            "complete": False,
        }
    else:
        active = set(universe)
        metrics = cache.setdefault("metrics", {})
        for symbol in list(metrics):
            if symbol not in active:
                metrics.pop(symbol, None)
        cache["failed"] = [symbol for symbol in cache.get("failed", []) if symbol in active]
        pending = [symbol for symbol in cache.setdefault("pending", []) if symbol in active]
        cache["pending"] = pending
        queued = set(pending)
        for symbol in universe:
            if symbol not in metrics and symbol not in queued and symbol not in cache.get("failed", []):
                pending.append(symbol)
                queued.add(symbol)

    metrics = cache.setdefault("metrics", {})
    pending = cache.setdefault("pending", [])
    attempts = cache.setdefault("attempts", {})
    failed = cache.setdefault("failed", [])
    batch = pending[:SIX_HOUR_BATCH_SIZE]
    del pending[:len(batch)]
    errors = 0
    for symbol in batch:
        try:
            hourly = sc.fetch_candles(symbol, "1h")
            six_hour = _aggregate_six_hour_candles(hourly, now_ms)
            result = _six_hour_metrics(six_hour)
            if result is None:
                raise ValueError("insufficient closed 6h candles for ADX(14)/ER(14)")
            metrics[symbol] = result
            attempts.pop(symbol, None)
        except Exception as exc:
            errors += 1
            count = int(attempts.get(symbol, 0) or 0) + 1
            attempts[symbol] = count
            if count < SIX_HOUR_CACHE_RETRIES:
                pending.append(symbol)
            else:
                failed.append(symbol)
                sc.LOG.warning("Six-hour ranking data unavailable for %s after %d attempts: %s",
                               symbol, count, exc)
    cache["complete"] = not pending
    cache["last_batch_at_ms"] = now_ms
    cache["last_batch_errors"] = errors
    cache["failed"] = sorted(set(failed))
    state["six_hour_universe_cache"] = cache
    return cache


def _select_allowed_baskets(direction, metrics, excluded, basket_exclusions=None):
    """Select the top ten for each source/direction, honoring only scoped removals."""
    basket_exclusions = basket_exclusions if isinstance(basket_exclusions, dict) else {}
    mover_excluded = set(excluded) | set(
        basket_exclusions.get("6H_MOVERS", {}).get(direction, [])
        if isinstance(basket_exclusions.get("6H_MOVERS", {}), dict) else []
    )
    adx_excluded = set(excluded) | set(
        basket_exclusions.get("6H_ADX_ER", {}).get(direction, [])
        if isinstance(basket_exclusions.get("6H_ADX_ER", {}), dict) else []
    )
    movers = []
    adx_er = []
    for symbol, values in metrics.items():
        if not isinstance(values, dict):
            continue
        change = _num(values.get("six_hour_change"))
        score = _num(values.get("score"))
        er = _num(values.get("er"))
        adx = _num(values.get("adx"))
        if symbol not in mover_excluded and change is not None:
            if direction == "BUY" and change > 0:
                movers.append((symbol, change, values))
            elif direction == "SELL" and change < 0:
                movers.append((symbol, change, values))
        if (symbol not in adx_excluded and values.get("direction") == direction
                and score is not None and er is not None and adx is not None):
            adx_er.append((symbol, score, values))
    movers.sort(key=lambda x: x[1], reverse=(direction == "BUY"))
    adx_er.sort(key=lambda x: x[1], reverse=True)
    return movers[:BASKET_SIZE], adx_er[:BASKET_SIZE]


def _basket_rows(ranked, source, direction):
    rows = []
    for rank, item in enumerate(ranked, 1):
        symbol, _, values = item
        rows.append({
            "rank": rank, "symbol": symbol, "direction": direction,
            "six_hour_change": values.get("six_hour_change"),
            "daily_change": values.get("daily_change"),
            "adx": values.get("adx"), "plus_di": values.get("plus_di"),
            "minus_di": values.get("minus_di"), "er": values.get("er"),
            "adx_er_score": values.get("score"),
            "basket_source": source,
        })
    return rows


def refresh_basket_snapshot(state, direction=None, cross_time_ms=None):
    """Refresh display-only basket lists from the last completed six-hour cache."""
    state = state if isinstance(state, dict) else {}
    lifecycle = state.get("btc_scan_lifecycle")
    lifecycle = lifecycle if isinstance(lifecycle, dict) else {}
    direction = direction or lifecycle.get("direction") or state.get("last_basket_direction")
    cross_time_ms = cross_time_ms or lifecycle.get("cross_time_ms") or state.get("last_basket_cross_time_ms")
    cache = state.get("six_hour_universe_cache")
    metrics = cache.get("metrics", {}) if isinstance(cache, dict) else {}
    if (direction not in ("BUY", "SELL") or not isinstance(cache, dict)
            or not cache.get("complete") or not isinstance(metrics, dict) or not metrics):
        return state
    excluded = set(state.get("excluded_symbols", []))
    basket_exclusions = state.get("basket_exclusions", {})
    movers, adx_er = _select_allowed_baskets(
        direction, metrics, excluded, basket_exclusions
    )
    state["last_baskets"] = {
        "direction": direction,
        "cross_time_ms": int(cross_time_ms or 0),
        "snapshot_at_ms": int(time.time() * 1000),
        "metrics_bucket_start_ms": int(cache.get("bucket_start_ms", 0) or 0),
        "movers": _basket_rows(movers, "6H_MOVERS", direction),
        "adx_er": _basket_rows(adx_er, "6H_ADX_ER", direction),
    }
    state["last_basket_direction"] = direction
    if cross_time_ms:
        state["last_basket_cross_time_ms"] = int(cross_time_ms)
    return state


def _new_cycle_result(symbol, metrics, entered_at_ms, direction, sources):
    return {
        "symbol": symbol, "direction": direction,
        "six_hour_change": metrics.get("six_hour_change"),
        "adx": metrics.get("adx"), "plus_di": metrics.get("plus_di"),
        "minus_di": metrics.get("minus_di"), "er": metrics.get("er"),
        "adx_er_score": metrics.get("score"),
        "basket_sources": list(sources),
        "basket_entered_at_ms": entered_at_ms,
        "filter_trace": {}, "confirmed": False,
    }

def _regular_macd_direction(candles):
    closes = [c.close for c in candles]
    if len(closes) < 40:
        return None
    fast, slow = sc.ema(closes, 12), sc.ema(closes, 26)
    line = [a-b for a, b in zip(fast, slow)]
    signal = sc.ema(line, 9)
    if line[-1] > signal[-1]:
        return "BUY"
    if line[-1] < signal[-1]:
        return "SELL"
    return None


def _linreg_endpoint(values):
    n = len(values)
    if n < 2:
        return None
    xmean = (n - 1) / 2.0
    ymean = sum(values) / n
    denom = sum((i-xmean)**2 for i in range(n))
    if denom == 0:
        return None
    slope = sum((i-xmean)*(values[i]-ymean) for i in range(n)) / denom
    return ymean + slope * ((n - 1) - xmean)


def _macd_signal_line_12_26_9(candles):
    """Return the standard MACD(12, 26, 9) signal line for closed candles."""
    closes = [float(c.close) for c in candles]
    if not closes:
        return []
    fast = sc.ema(closes, 12)
    slow = sc.ema(closes, 26)
    macd_line = [
        float(fast_value) - float(slow_value)
        for fast_value, slow_value in zip(fast, slow)
    ]
    return sc.ema(macd_line, 9)


def _latest_slope_direction(values):
    """Return +1 for rising, -1 for falling, and 0 for flat/insufficient data."""
    clean = [_num(value) for value in values if _num(value) is not None]
    if len(clean) < 2:
        return 0
    delta = clean[-1] - clean[-2]
    return 1 if delta > 0 else -1 if delta < 0 else 0


def _last_two_nonzero_slopes(values):
    """Return the last two non-flat slopes from the closed signal-line values."""
    clean = [_num(value) for value in values]
    clean = [value for value in clean if value is not None]
    slopes = []
    for left, right in zip(clean, clean[1:]):
        delta = right - left
        if delta > 0:
            slopes.append(1)
        elif delta < 0:
            slopes.append(-1)
    return slopes[-2:]


def _pivot_pattern(values, direction):
    """Confirm a completed valley-to-rise (BUY) or peak-to-fall (SELL)."""
    required = [-1, 1] if direction == "BUY" else [1, -1]
    return direction in ("BUY", "SELL") and _last_two_nonzero_slopes(values) == required


def _mixed_slope_pattern(values, direction, lookback=10):
    """Require mixed positive/negative slopes across the last N closed candles.

    N slopes require N+1 consecutive signal-line values. The newest slope
    must point in the requested signal direction.
    """
    if direction not in ("BUY", "SELL"):
        return False, {}
    required_values = lookback + 1
    recent = [_num(value) for value in values[-required_values:]]
    if len(recent) < required_values or any(value is None for value in recent):
        return False, {
            "lookback_candles": lookback,
            "required_signal_line_values": required_values,
            "available_signal_line_values": len(recent),
        }
    slopes = []
    for left, right in zip(recent, recent[1:]):
        delta = right - left
        slopes.append(1 if delta > 0 else -1 if delta < 0 else 0)
    latest = slopes[-1]
    expected = 1 if direction == "BUY" else -1
    has_positive, has_negative = 1 in slopes, -1 in slopes
    passed = has_positive and has_negative and latest == expected
    return bool(passed), {
        "lookback_candles": lookback,
        "required_signal_line_values": required_values,
        "signal_line_values": recent,
        "slopes_last_10_candles": slopes,
        "has_positive_slope": has_positive,
        "has_negative_slope": has_negative,
        "latest_slope_direction": latest,
        "required_latest_slope": expected,
    }




def _stage_record(result, name, passed, **details):
    result.setdefault("filter_trace", {})[name] = {
        "entered": True, "passed": bool(passed), **details
    }


def _btc_smc_confirmation(candles_15m, direction, cross_confirmed_ms=None):
    """Require the latest same-colour BTC 15m SMC box and live price beyond its directional edge."""
    if len(candles_15m) < 2 or direction not in ("BUY", "SELL"):
        return None
    from scanner5_display import (
        _smc_build_order_blocks, _smc_price_bounds,
        SMC_INTERNAL_LENGTH, SMC_SWING_LENGTH,
    )
    boxes = []
    boxes.extend(_smc_build_order_blocks(
        candles_15m, SMC_INTERNAL_LENGTH, "internal", return_latest=True
    ))
    boxes.extend(_smc_build_order_blocks(
        candles_15m, SMC_SWING_LENGTH, "swing", return_latest=True
    ))
    active = [(kind, ob) for kind, ob in boxes if ob is not None
              and 0 <= ob.created_index < len(candles_15m)]
    if not active:
        return None
    kind, ob = max(active, key=lambda pair: pair[1].created_index)
    expected_bias = 1 if direction == "BUY" else -1
    if int(ob.bias) != expected_bias:
        return None
    box_low, box_high = _smc_price_bounds(ob)
    try:
        ticker = sc.get_tickers("PF_XBTUSD").get("PF_XBTUSD", {})
        live_price = sc.last_trade_price(ticker)
    except Exception:
        return None
    if live_price is None:
        return None
    # Strictly outside the box: BUY above its upper edge; SELL below its lower edge.
    broken = live_price > float(box_high) if direction == "BUY" else live_price < float(box_low)
    if not broken:
        return None
    created_time = int(candles_15m[ob.created_index].time)
    return {
        "bias": int(ob.bias), "kind": kind,
        "created_time": created_time,
        "box_confirmed_ms": created_time + 15 * 60 * 1000,
        "box_low": float(box_low), "box_high": float(box_high),
        "live_price": float(live_price),
        "confirmation_type": "live_price_breakout",
    }



def _btc_latest_box_alignment(candles_15m, direction):
    """Return the latest BTC 15m SMC box only when its colour matches the window direction."""
    if len(candles_15m) < 2:
        return None
    from scanner5_display import (
        _smc_build_order_blocks, _smc_price_bounds,
        SMC_INTERNAL_LENGTH, SMC_SWING_LENGTH,
    )
    boxes = []
    boxes.extend(_smc_build_order_blocks(
        candles_15m, SMC_INTERNAL_LENGTH, "internal", return_latest=True
    ))
    boxes.extend(_smc_build_order_blocks(
        candles_15m, SMC_SWING_LENGTH, "swing", return_latest=True
    ))
    active = [(kind, ob) for kind, ob in boxes if ob is not None
              and 0 <= ob.created_index < len(candles_15m)]
    if not active:
        return None
    kind, ob = max(active, key=lambda pair: pair[1].created_index)
    expected_bias = 1 if direction == "BUY" else -1
    if int(ob.bias) != expected_bias:
        return None
    box_low, box_high = _smc_price_bounds(ob)
    created_time = int(candles_15m[ob.created_index].time)
    return {
        "bias": int(ob.bias), "kind": kind,
        "created_time": created_time,
        "box_confirmed_ms": created_time + 15 * 60 * 1000,
        "box_low": float(box_low), "box_high": float(box_high),
        "confirmation_type": "latest_box_colour_alignment",
    }

def _newest_reversal_cross(candles, original_time_ms, original_direction):
    """Return the newest closed opposite BTC cross after the window-opening cross."""
    md, signal = sc.impulse(candles)
    found = None
    for i in range(1, len(candles)):
        stamp = int(candles[i].time)
        if stamp <= int(original_time_ms):
            continue
        if None in (md[i - 1], signal[i - 1], md[i], signal[i]):
            continue
        previous = float(md[i - 1]) - float(signal[i - 1])
        current = float(md[i]) - float(signal[i])
        direction = ("BUY" if previous <= 0 < current else
                     "SELL" if previous >= 0 > current else None)
        if direction and direction != original_direction:
            found = {"direction": direction, "time": stamp, "index": i}
    return found


def _assign_window_number(state, lifecycle, now_ms):
    """Allocate a per-motor window number, resetting at Tehran midnight."""
    key = f"window_sequence_motor_{MOTOR_ID}"
    today = datetime.fromtimestamp(now_ms / 1000, sc.REPORT_TZ).date().isoformat()
    sequence = state.get(key)
    sequence = sequence if isinstance(sequence, dict) else {}
    if sequence.get("date_tehran") != today:
        number = 1
    else:
        number = int(sequence.get("number", 0) or 0) + 1
    state[key] = {"date_tehran": today, "number": number}
    lifecycle["window_number"] = number
    lifecycle["window_number_date_tehran"] = today
    return number


def _btc_gate(state=None, timeframe="1h", lifecycle_key=None, require_1h_alignment=False, no_window_scan=None):
    """BTC initial conditions open a fresh scan window; window clocks start at START delivery."""
    state = state if isinstance(state, dict) else {}
    if timeframe not in ("1h", "30m"):
        raise ValueError("BTC gate timeframe must be 1h or 30m")
    lifecycle_key = lifecycle_key or ("btc_scan_lifecycle" if timeframe == "1h" else "btc_scan_lifecycle_30m")
    interval_ms = 60 * 60 * 1000 if timeframe == "1h" else 30 * 60 * 1000
    now_ms = int(time.time() * 1000)
    lifecycle = state.get(lifecycle_key)
    if not isinstance(lifecycle, dict):
        lifecycle = {}

    def inactive(reason, **details):
        return None, {"active": False, "reason": reason, **details}

    # The explicit one-hour no-window mode bypasses only the BTC window lifecycle.
    # It still requires a current BTC cross and matching BTC 4h Technical Rating.
    if isinstance(no_window_scan, dict) and no_window_scan.get("active"):
        no_window_start_ms = int(no_window_scan.get("start_ms", 0) or 0)
        no_window_end_ms = int(no_window_scan.get("end_ms", 0) or 0)
        if not no_window_start_ms or not no_window_end_ms or now_ms >= no_window_end_ms:
            return inactive("no-window scan expired", mode="no_window",
                            scan_started_ms=no_window_start_ms or None,
                            scan_ends_ms=no_window_end_ms or None)
        try:
            no_window_candles = sc.fetch_candles("PF_XBTUSD", timeframe)
            no_window_cross = sc.last_closed_cross(no_window_candles)
        except Exception as exc:
            return inactive(f"BTC {timeframe} latest cross unavailable in no-window mode",
                            mode="no_window", error=str(exc),
                            scan_started_ms=no_window_start_ms, scan_ends_ms=no_window_end_ms)
        if not no_window_cross:
            return inactive(f"BTC {timeframe} latest MACD معمولی cross not found in no-window mode",
                            mode="no_window", scan_started_ms=no_window_start_ms,
                            scan_ends_ms=no_window_end_ms)
        no_window_direction = str(no_window_cross.get("direction", "")).upper()
        if no_window_direction not in ("BUY", "SELL"):
            return inactive("BTC latest cross direction is invalid in no-window mode",
                            mode="no_window", scan_started_ms=no_window_start_ms,
                            scan_ends_ms=no_window_end_ms)
        try:
            btc_4h = sc.fetch_candles("PF_XBTUSD", "4h")
            rating = sc.calculate_technical_rating(btc_4h)
        except Exception as exc:
            return inactive("BTC 4h Technical Rating unavailable in no-window mode",
                            mode="no_window", direction=no_window_direction, error=str(exc),
                            scan_started_ms=no_window_start_ms, scan_ends_ms=no_window_end_ms)
        if rating != no_window_direction:
            return inactive("waiting for BTC 4h Technical Rating alignment in no-window mode",
                            mode="no_window", direction=no_window_direction,
                            technical_rating=rating,
                            scan_started_ms=no_window_start_ms, scan_ends_ms=no_window_end_ms)
        cross_time = int(no_window_cross["time"])
        elapsed = max(0, now_ms - no_window_start_ms)
        gate = {
            "direction": no_window_direction,
            "cross": {"direction": no_window_direction, "time": cross_time},
            "cross_confirmed_ms": cross_time + interval_ms,
            "scan_started_ms": no_window_start_ms,
            "scan_ends_ms": no_window_end_ms,
            "scan_elapsed_ms": elapsed,
            "no_window": True,
        }
        return gate, {
            "active": True, "mode": "no_window", "no_window": True,
            "direction": no_window_direction, "cross_time_ms": cross_time,
            "elapsed_ms": elapsed, "remaining_ms": max(0, no_window_end_ms-now_ms),
            "scan_started_ms": no_window_start_ms, "scan_ends_ms": no_window_end_ms,
            "technical_rating": rating,
        }

    def start_message(direction, window_number):
        circle = "🟢" if direction == "BUY" else "🔴"
        bold_direction = "𝗕𝗨𝗬" if direction == "BUY" else "𝗦𝗘𝗟𝗟"
        motor_number = "𝟭" if MOTOR_ID == 1 else "𝟮"
        return (
            f"{circle}{circle} 𝗕𝗜𝗧𝗖𝗢𝗜𝗡 — {bold_direction} {circle}{circle}\n"
            f"🟦🟦 𝗦𝗧𝗔𝗥𝗧 𝗢𝗙 𝗪𝗜𝗡𝗗𝗢𝗪 | 𝗠𝗢𝗧𝗢𝗥 {motor_number} 🟦🟦\n"
            f"🔢 𝗪𝗜𝗡𝗗𝗢𝗪 #{window_number:02d}\n"
            f"BTC STARTED | MOTOR {MOTOR_ID} | WINDOW {window_number}"
        )

    def end_message(direction):
        circle = "🟢" if direction == "BUY" else "🔴"
        window_number = int(lifecycle.get("window_number", 0) or 0)
        return f"BTC ENDED | MOTOR {MOTOR_ID} | WINDOW {window_number}\n{circle} BITCOIN — {direction}"

    # Check opposite closed-candle crosses on every cycle, including while
    # waiting for the initial BTC confirmations. A pending candidate is replaced
    # immediately; an active window is closed by the active-window path below.
    status = lifecycle.get("status")
    if status in ("pending", "start_pending") and lifecycle.get("cross_time_ms"):
        try:
            pending_candles = sc.fetch_candles("PF_XBTUSD", timeframe)
            pending_reversal = _newest_reversal_cross(
                pending_candles, lifecycle.get("cross_time_ms", 0), lifecycle.get("direction"))
        except Exception as exc:
            state[lifecycle_key] = lifecycle
            return inactive("unable to check BTC reversal while waiting for initial confirmations", error=str(exc))
        if pending_reversal:
            lifecycle = {
                "status": "pending", "direction": pending_reversal["direction"],
                "cross_time_ms": int(pending_reversal["time"]),
                "cross_confirmed_ms": int(pending_reversal["time"]) + interval_ms,
                "replaced_by_reversal": True,
            }
            state[lifecycle_key] = lifecycle
            status = "pending"

    # Expire a waiting candidate even if the exchange no longer returns its
    # original cross in last_closed_cross(). A newer reversal above gets a
    # fresh independent ten-candle deadline first.
    if status in ("pending", "start_pending") and lifecycle.get("cross_confirmed_ms"):
        pending_deadline_ms = (int(lifecycle["cross_confirmed_ms"])
                               + BTC_CROSS_MAX_AGE_CANDLES * interval_ms)
        if now_ms > pending_deadline_ms:
            lifecycle["status"] = "expired"
            lifecycle["expired_at_ms"] = now_ms
            state[lifecycle_key] = lifecycle
            return inactive(f"BTC {timeframe} cross expired after {BTC_CROSS_MAX_AGE_CANDLES} closed candles",
                            direction=lifecycle.get("direction"),
                            cross_deadline_ms=pending_deadline_ms)

    # Reversal of the motor's own BTC trigger closes the active window.
    if status == "active":
        try:
            active_candles = sc.fetch_candles("PF_XBTUSD", timeframe)
            newest_cross = _newest_reversal_cross(
                active_candles, lifecycle.get("cross_time_ms", 0), lifecycle.get("direction"))
        except Exception as exc:
            return inactive("unable to check BTC reversal while window is active", error=str(exc))
        if (newest_cross
                and newest_cross["direction"] != lifecycle.get("direction")
                and int(newest_cross["time"]) > int(lifecycle.get("cross_time_ms", 0) or 0)):
            old_direction = lifecycle["direction"]
            lifecycle.update({"status": "end_pending", "ended_at_ms": now_ms,
                              "reversal_cross": newest_cross})
            state[lifecycle_key] = lifecycle
            if not sc.send_text(end_message(old_direction)):
                return inactive("BTC reversal detected; prior window close notification pending",
                                direction=old_direction, reversal_direction=newest_cross["direction"])
            lifecycle.update({"status": "ended", "end_message_sent_at_ms": int(time.time()*1000)})
            state[lifecycle_key] = lifecycle
            status = "ended"

    if status == "active":
        direction = lifecycle["direction"]
        start_ms = int(lifecycle["start_ms"])
        end_ms = int(lifecycle["end_ms"])
        if now_ms < end_ms:
            # Recheck BTC 4h Technical Rating at the beginning of every cycle.
            # An opposing/neutral rating pauses this cycle but does not close the window.
            try:
                btc_4h = sc.fetch_candles("PF_XBTUSD", "4h")
                current_rating = sc.calculate_technical_rating(btc_4h)
            except Exception as exc:
                state[lifecycle_key] = lifecycle
                return inactive("BTC 4h Technical Rating unavailable; cycle paused",
                                direction=direction, error=str(exc),
                                scan_started_ms=start_ms, scan_ends_ms=end_ms,
                                remaining_ms=max(0, end_ms-now_ms))
            if current_rating != direction:
                state[lifecycle_key] = lifecycle
                return inactive("BTC 4h Technical Rating opposes window direction; cycle paused",
                                direction=direction, technical_rating=current_rating,
                                scan_started_ms=start_ms, scan_ends_ms=end_ms,
                                remaining_ms=max(0, end_ms-now_ms))
            # SMC is informational only: it never pauses an already-open scan window.
            try:
                btc_15m = sc.fetch_candles("PF_XBTUSD", "15m")
                aligned_box = _btc_smc_confirmation(btc_15m, direction)
                lifecycle["btc_smc_status"] = (
                    "SMC برقرار است" if aligned_box is not None else "SMC برقرار نیست"
                )
            except Exception as exc:
                aligned_box = None
                lifecycle["btc_smc_status"] = "SMC برقرار نیست"
                lifecycle["btc_smc_error"] = str(exc)
            lifecycle["btc_smc"] = aligned_box
            state[lifecycle_key] = lifecycle
            elapsed = max(0, now_ms-start_ms)
            gate = {"direction": direction,
                    "cross": {"direction": direction, "time": int(lifecycle["cross_time_ms"])},
                    "cross_confirmed_ms": int(lifecycle["cross_confirmed_ms"]),
                    "elapsed_ms": max(0, now_ms-int(lifecycle["cross_confirmed_ms"])),
                    "btc_smc": aligned_box,
                    "scan_started_ms": start_ms, "scan_ends_ms": end_ms,
                    "scan_elapsed_ms": elapsed}
            return gate, {"active": True, "direction": direction, "elapsed_ms": elapsed,
                          "remaining_ms": max(0,end_ms-now_ms), "scan_started_ms": start_ms,
                          "scan_ends_ms": end_ms, "btc_smc": aligned_box}
        lifecycle.update({"status":"end_pending", "ended_at_ms":end_ms})
        state[lifecycle_key] = lifecycle
        status = "end_pending"

    if status == "end_pending":
        direction = lifecycle["direction"]
        if sc.send_text(end_message(direction)):
            lifecycle.update({"status":"ended", "end_message_sent_at_ms":int(time.time()*1000)})
            state[lifecycle_key] = lifecycle
            status = "ended"
        else:
            state[lifecycle_key] = lifecycle
            return inactive("BTC scan ended; end notification delivery pending",
                            direction=direction, scan_ends_ms=lifecycle.get("end_ms"))

    if status == "start_pending":
        direction = lifecycle["direction"]
        if "window_number" not in lifecycle:
            _assign_window_number(state, lifecycle, now_ms)
            state[lifecycle_key] = lifecycle
        if sc.send_text(start_message(direction, int(lifecycle["window_number"]))):
            started_ms = int(time.time()*1000)
            end_ms = started_ms + BTC_WINDOW_MS
            lifecycle.update({"status":"active", "start_ms":started_ms, "end_ms":end_ms})
            state[lifecycle_key] = lifecycle
            gate = {"direction":direction,
                    "cross":{"direction":direction,"time":int(lifecycle["cross_time_ms"])},
                    "cross_confirmed_ms":int(lifecycle["cross_confirmed_ms"]),
                    "elapsed_ms":max(0,started_ms-int(lifecycle["cross_confirmed_ms"])),
                    "btc_smc":lifecycle.get("btc_smc"), "scan_started_ms":started_ms,
                    "scan_ends_ms":end_ms, "scan_elapsed_ms":0}
            return gate, {"active":True,"direction":direction,"elapsed_ms":0,
                          "remaining_ms":max(0,end_ms-started_ms),
                          "scan_started_ms":started_ms,"scan_ends_ms":end_ms,
                          "btc_smc":lifecycle.get("btc_smc")}
        state[lifecycle_key] = lifecycle
        return inactive("BTC START notification delivery pending", direction=direction)

    # Evaluate the latest closed cross. A newer opposite cross replaces an
    # unstarted candidate; a processed cross is never armed twice.
    try:
        btc_trigger = sc.fetch_candles("PF_XBTUSD", timeframe)
        cross = sc.last_closed_cross(btc_trigger)
    except Exception as exc:
        state[lifecycle_key] = lifecycle
        return inactive(f"BTC {timeframe} cross data unavailable", error=str(exc))
    if not cross:
        state[lifecycle_key] = lifecycle
        return inactive(f"BTC {timeframe} MACD معمولی cross not found")
    cross_time_ms = int(cross["time"])
    if lifecycle.get("cross_time_ms") == cross_time_ms and lifecycle.get("status") in ("ended","expired"):
        return inactive("BTC cross already processed", direction=lifecycle.get("direction"))
    if lifecycle.get("cross_time_ms") != cross_time_ms:
        lifecycle = {"status":"pending","direction":cross["direction"],
                     "cross_time_ms":cross_time_ms,
                     "cross_confirmed_ms":cross_time_ms+interval_ms}
        state[lifecycle_key] = lifecycle
    direction = lifecycle["direction"]
    cross_confirmed_ms = int(lifecycle["cross_confirmed_ms"])

    # The opening cross has ten timeframe candles to collect all remaining
    # initial BTC conditions. This clock is independent from the scan window.
    cross_deadline_ms = cross_confirmed_ms + BTC_CROSS_MAX_AGE_CANDLES * interval_ms
    if now_ms > cross_deadline_ms:
        lifecycle["status"] = "expired"
        lifecycle["expired_at_ms"] = now_ms
        state[lifecycle_key] = lifecycle
        return inactive(f"BTC {timeframe} cross expired after {BTC_CROSS_MAX_AGE_CANDLES} closed candles",
                        direction=direction, cross_deadline_ms=cross_deadline_ms)

    # Both motors require BTC 4h Technical Rating to align with the opening cross.
    try:
        btc_4h = sc.fetch_candles("PF_XBTUSD","4h")
        rating = sc.calculate_technical_rating(btc_4h)
        rating_direction = rating if rating in ("BUY","SELL") else None
    except Exception as exc:
        state[lifecycle_key] = lifecycle
        return inactive("BTC 4h Technical Rating unavailable", direction=direction,error=str(exc))
    if rating_direction != direction:
        state[lifecycle_key] = lifecycle
        return inactive("waiting for BTC 4h Technical Rating alignment",
                        cross_direction=direction, technical_rating=rating)

    # Motor 2 additionally requires the latest closed 1h Impulse direction to align.
    if timeframe == "30m" and require_1h_alignment:
        try:
            btc_1h = sc.fetch_candles("PF_XBTUSD","1h")
            md, signal = sc.impulse(btc_1h)
            hourly_direction = ("BUY" if md and signal and md[-1] is not None
                                and signal[-1] is not None and md[-1] > signal[-1]
                                else "SELL" if md and signal and md[-1] is not None
                                and signal[-1] is not None and md[-1] < signal[-1]
                                else None)
        except Exception as exc:
            state[lifecycle_key] = lifecycle
            return inactive("BTC 1h MACD معمولی alignment unavailable",direction=direction,error=str(exc))
        if hourly_direction != direction:
            state[lifecycle_key] = lifecycle
            return inactive("waiting for BTC 1h MACD معمولی alignment",
                            cross_direction=direction,hourly_impulse_direction=hourly_direction or "NEUTRAL")

    # SMC is display-only: it must never block either motor's scan window.
    if now_ms < cross_confirmed_ms:
        state[lifecycle_key] = lifecycle
        return inactive(f"waiting for closed BTC {timeframe} cross candle", direction=direction)
    try:
        btc_15m = sc.fetch_candles("PF_XBTUSD", "15m")
        btc_box = _btc_smc_confirmation(btc_15m, direction)
    except Exception as exc:
        btc_box = None
        lifecycle["btc_smc_error"] = str(exc)
    lifecycle["btc_smc_status"] = (
        "SMC برقرار است" if btc_box is not None else "SMC برقرار نیست"
    )
    if btc_box is not None:
        lifecycle["btc_smc"] = btc_box

    lifecycle["status"] = "start_pending"
    _assign_window_number(state, lifecycle, now_ms)
    state[lifecycle_key] = lifecycle
    if not sc.send_text(start_message(direction, int(lifecycle["window_number"]))):
        return inactive("BTC START notification delivery pending",direction=direction)

    started_ms = int(time.time()*1000)
    end_ms = started_ms + BTC_WINDOW_MS
    lifecycle.update({"status":"active","start_ms":started_ms,"end_ms":end_ms})
    state[lifecycle_key] = lifecycle
    gate = {"direction":direction,
            "cross":{"direction":direction,"time":cross_time_ms},
            "cross_confirmed_ms":cross_confirmed_ms,
            "elapsed_ms":max(0,started_ms-cross_confirmed_ms),
            "btc_smc":lifecycle.get("btc_smc"),"scan_started_ms":started_ms,
            "scan_ends_ms":end_ms,"scan_elapsed_ms":0}
    return gate, {"active":True,"direction":direction,
                  "elapsed_ms":max(0,started_ms-cross_confirmed_ms),
                  "remaining_ms":max(0,end_ms-started_ms),
                  "scan_started_ms":started_ms,"scan_ends_ms":end_ms,
                  "btc_smc":lifecycle.get("btc_smc")}

def run_engine_cycle(state, tickers=None, shared_basket=None):
    """Run BTC gate, union of two six-hour baskets, and the four-stage funnel."""
    tickers = tickers if isinstance(tickers, dict) else sc.get_tickers()
    state = state if isinstance(state, dict) else {}
    # Basket lifecycle is independent from BTC confirmation and signal scanning.
    if isinstance(shared_basket, dict):
        state["shared_directional_baskets"] = shared_basket.get("directional_baskets", {})
        if isinstance(shared_basket.get("no_window_scan"), dict):
            state["no_window_scan"] = dict(shared_basket["no_window_scan"])
        state["shared_basket_updated_at_ms"] = int(time.time() * 1000)
        # Start each symbol's 30m final-filter clock at basket entry, even
        # while this motor's BTC gate is inactive.
        snapshot_at_ms = int(shared_basket.get("basket_snapshot_at_ms") or time.time() * 1000)
        entries_by_direction = state.get("basket_entries_by_direction", {})
        if not isinstance(entries_by_direction, dict):
            entries_by_direction = {}
        for basket_direction in ("BUY", "SELL"):
            side = state["shared_directional_baskets"].get(basket_direction, {})
            symbols = set()
            if isinstance(side, dict):
                for source in ("movers", "adx_er", "daily_movers"):
                    for item in side.get(source, []) or []:
                        if isinstance(item, dict) and item.get("symbol"):
                            symbols.add(str(item["symbol"]).upper())
                        elif isinstance(item, (list, tuple)) and item:
                            symbols.add(str(item[0]).upper())
            previous = entries_by_direction.get(basket_direction, {})
            if not isinstance(previous, dict):
                previous = {}
            entries_by_direction[basket_direction] = {
                symbol: {
                    "entered_at_ms": int(
                        previous.get(symbol, {}).get("entered_at_ms") or snapshot_at_ms
                    ),
                    "direction": basket_direction,
                    **(
                        {"macd_signal_slope_5m": previous[symbol]["macd_signal_slope_5m"]}
                        if isinstance(previous.get(symbol), dict)
                        and isinstance(previous[symbol].get("macd_signal_slope_5m"), dict)
                        and previous[symbol]["macd_signal_slope_5m"].get("checked")
                        else {}
                    ),
                }
                for symbol in symbols
            }
        state["basket_entries_by_direction"] = entries_by_direction
    engine_id = MOTOR_ID
    gate_timeframe = "1h"
    engine_version = ENGINE_VERSION
    lifecycle_key = "btc_scan_lifecycle"
    gate, gate_report = _btc_gate(state, timeframe=gate_timeframe, lifecycle_key=lifecycle_key, no_window_scan=shared_basket.get("no_window_scan") if isinstance(shared_basket, dict) else None)
    if gate is None:
        summary = {
            "report_version": f"scanner5-four-stage-v1-engine-1", "gate": gate_report,
            "basket_size": 0, "funnel": {name: {"entered": 0, "passed": 0, "rejected": 0}
                                        for name in STAGES},
            "final_pass": 0, "confirmed_signals": 0, "chain_valid": True,
        }
        state["last_filter_report"] = summary
        state["last_data_errors"] = 0
        state["last_symbols_scanned"] = 0
        state["last_signals_count"] = 0
        return state, [], [], summary, gate_report

    direction = gate["direction"]
    excluded = set(state.get("excluded_symbols", []))
    try:
        cache = (shared_basket.get("six_hour_universe_cache")
                 if isinstance(shared_basket, dict) else None)
        if not isinstance(cache, dict) or not cache.get("complete"):
            if not (isinstance(shared_basket, dict) and shared_basket.get("basket_refresh_done")):
                cache = _refresh_six_hour_universe(state, excluded)
                if isinstance(shared_basket, dict):
                    shared_basket["six_hour_universe_cache"] = cache
        # Both engines need the exact same cache for their basket display and ranking.
        state["six_hour_universe_cache"] = cache
    except Exception as exc:
        cache = {"complete": False, "metrics": {}, "pending": [],
                 "failed": [], "last_batch_errors": 1}
        state["six_hour_universe_cache"] = cache
        gate_report = {**gate_report, "basket_data_error": str(exc)}
    prepared = (shared_basket.get("directional_baskets", {}).get(direction)
                if isinstance(shared_basket, dict)
                and isinstance(shared_basket.get("directional_baskets"), dict) else None)
    prepared_has_members = (
        isinstance(prepared, dict)
        and bool(prepared.get("movers") or prepared.get("adx_er") or prepared.get("daily_movers"))
    )
    if not cache.get("complete") and not prepared_has_members:
        summary = {
            "report_version": f"scanner5-four-stage-v1-engine-1", "gate": gate_report,
            "basket_size": 0, "six_hour_cache_complete": False,
            "six_hour_pending": len(cache.get("pending", [])),
            "six_hour_failed": len(cache.get("failed", [])),
            "six_hour_refresh_errors": int(cache.get("last_batch_errors", 0) or 0),
            "mover_basket_size": 0, "adx_er_basket_size": 0,
            "funnel": {name: {"entered": 0, "passed": 0, "rejected": 0}
                       for name in STAGES},
            "final_pass": 0, "confirmed_signals": 0, "chain_valid": True,
            "market_data_refreshing": True,
        }
        state["last_filter_report"] = summary
        state["last_data_errors"] = int(cache.get("last_batch_errors", 0) or 0)
        state["last_symbols_scanned"] = 0
        state["last_signals_count"] = 0
        return state, [], [], summary, gate_report

    if isinstance(prepared, dict):
        mover_ranked = prepared.get("movers", [])
        adx_er_ranked = prepared.get("adx_er", [])
    else:
        mover_ranked, adx_er_ranked = _select_allowed_baskets(
            direction, cache.get("metrics", {}), excluded,
            state.get("basket_exclusions", {}),
        )
    union = {}
    for symbol, change, values in mover_ranked:
        union[symbol] = {
            "metrics": values,
            "sources": ["6H_MOVERS"],
        }
    for symbol, score, values in adx_er_ranked:
        if symbol in union:
            union[symbol]["sources"].append("6H_ADX_ER")
        else:
            union[symbol] = {
                "metrics": values,
                "sources": ["6H_ADX_ER"],
            }
    for symbol, change, values in prepared.get("daily_movers", []) if isinstance(prepared, dict) else []:
        if symbol in union:
            union[symbol]["sources"].append("24H_MOVERS")
        else:
            union[symbol] = {
                "metrics": values,
                "sources": ["24H_MOVERS"],
            }

    basket_now_ms = int(time.time() * 1000)
    entries_by_direction = state.get("basket_entries_by_direction", {})
    if not isinstance(entries_by_direction, dict):
        entries_by_direction = {}
    old_entries = entries_by_direction.get(direction, state.get("basket_entries", {}))
    if not isinstance(old_entries, dict):
        old_entries = {}
    new_entries = {}
    basket = []
    results = {}
    for symbol, selection in union.items():
        values = selection["metrics"]
        previous = old_entries.get(symbol, {})
        if previous.get("direction") == direction and previous.get("entered_at_ms"):
            entered_at = int(previous["entered_at_ms"])
        else:
            entered_at = basket_now_ms
        entry_state = {"entered_at_ms": entered_at, "direction": direction}
        previous_final_entry = previous.get("final_filter_entered_at_ms")
        if previous_final_entry:
            entry_state["final_filter_entered_at_ms"] = int(previous_final_entry)
        cached_5m = previous.get("macd_signal_slope_5m")
        if isinstance(cached_5m, dict) and cached_5m.get("checked"):
            entry_state["macd_signal_slope_5m"] = cached_5m
        new_entries[symbol] = entry_state
        entry = {
            "symbol": symbol,
            "six_hour_change": values.get("six_hour_change"),
            "adx": values.get("adx"),
            "er": values.get("er"),
            "adx_er_score": values.get("score"),
            "plus_di": values.get("plus_di"),
            "minus_di": values.get("minus_di"),
            "basket_sources": list(selection["sources"]),
            "entered_at_ms": entered_at,
            "elapsed_ms": max(0, basket_now_ms-entered_at),
        }
        basket.append(entry)
        results[symbol] = _new_cycle_result(
            symbol, values, entered_at, direction, selection["sources"]
        )
    state["basket_entries"] = new_entries
    entries_by_direction[direction] = new_entries
    state["basket_entries_by_direction"] = entries_by_direction
    cross_time_ms = int(gate["cross"]["time"])
    state["last_basket"] = basket
    state["last_basket_at_ms"] = basket_now_ms
    state["last_basket_direction"] = direction
    state["last_basket_cross_time_ms"] = cross_time_ms
    refresh_basket_snapshot(state, direction, cross_time_ms)
    counts = {name: {"entered": 0, "passed": 0, "rejected": 0} for name in STAGES}
    emitted_keys = set(state.get("emitted_cross_keys", []))
    cross_time_ms = int(gate["cross"]["time"])
    current = [
        symbol for symbol, item in results.items()
        if f"{engine_id}|{symbol}|{direction}|{item['basket_entered_at_ms']}|{cross_time_ms}|{engine_version}" not in emitted_keys
    ]
    already_signaled = len(results) - len(current)
    initial_filter_input = len(current)
    stage_data_errors = 0

    # Stage 1: the standard 15m MACD signal line must slope in the signal direction.
    next_symbols = []
    expected_slope = 1 if direction == "BUY" else -1
    for symbol in current:
        item = results[symbol]
        counts["macd_signal_slope_15m"]["entered"] += 1
        error = None
        try:
            candles = sc.fetch_candles(symbol, "15m")
            signal_line = _macd_signal_line_12_26_9(candles)
            slope_direction = _latest_slope_direction(signal_line)
            passed = slope_direction == expected_slope
            recent_values = signal_line[-3:] if len(signal_line) >= 3 else signal_line[:]
        except Exception as exc:
            passed = False
            slope_direction = 0
            recent_values = []
            error = str(exc)
        if error:
            stage_data_errors += 1
        _stage_record(
            item, "macd_signal_slope_15m", passed,
            latest_signal_line_values=recent_values,
            slope_direction=slope_direction,
            required_slope=expected_slope,
            error=error,
        )
        if passed:
            counts["macd_signal_slope_15m"]["passed"] += 1
            next_symbols.append(symbol)
    counts["macd_signal_slope_15m"]["rejected"] = (
        counts["macd_signal_slope_15m"]["entered"]
        - counts["macd_signal_slope_15m"]["passed"]
    )
    current = next_symbols

    # Stage 2: one closed-candle 5m standard-MACD mixed-slope check.
    # Ten slopes are measured from eleven consecutive signal-line values.
    next_symbols = []
    for symbol in current:
        item = results[symbol]
        counts["macd_signal_slope_5m"]["entered"] += 1
        cached_5m = new_entries[symbol].get("macd_signal_slope_5m")
        if isinstance(cached_5m, dict) and cached_5m.get("checked"):
            passed = bool(cached_5m.get("passed"))
            if passed:
                counts["macd_signal_slope_5m"]["passed"] += 1
                final_entered_at = int(new_entries[symbol].get("final_filter_entered_at_ms") or time.time() * 1000)
                new_entries[symbol]["final_filter_entered_at_ms"] = final_entered_at
                item["final_filter_entered_at_ms"] = final_entered_at
                next_symbols.append(symbol)
            _stage_record(
                item, "macd_signal_slope_5m", passed,
                **{key: value for key, value in cached_5m.items() if key not in ("checked", "passed", "check_mode")},
                check_mode="cached_single_snapshot",
            )
            continue
        error = None
        try:
            candles = sc.fetch_candles(symbol, "5m")
            line = _macd_signal_line_12_26_9(candles)
            pattern, pattern_details = _mixed_slope_pattern(line, direction, lookback=10)
            slopes = pattern_details.get("slopes_last_10_candles", [])
            recent_values = pattern_details.get("signal_line_values", [])
        except Exception as exc:
            pattern = False
            pattern_details = {"reason": "data_error"}
            slopes = []
            recent_values = []
            error = str(exc)
        if error:
            stage_data_errors += 1
        passed = pattern and not error
        check_details = {
            "passed": bool(passed),
            "checked_at_ms": int(basket_now_ms),
            "latest_nonzero_slopes": slopes,
            "recent_signal_line_values": recent_values,
            **pattern_details,
            "check_mode": "single_snapshot_no_deadline",
            "error": error,
            "reason": "data_error" if error else "confirmed" if pattern else "mixed_slopes_not_confirmed",
        }
        new_entries[symbol]["macd_signal_slope_5m"] = {
            "checked": True, **check_details
        }
        _stage_record(
            item, "macd_signal_slope_5m", passed,
            **{key: value for key, value in check_details.items() if key != "passed"},
        )
        if passed:
            counts["macd_signal_slope_5m"]["passed"] += 1
            final_entered_at = int(new_entries[symbol].get("final_filter_entered_at_ms") or time.time() * 1000)
            new_entries[symbol]["final_filter_entered_at_ms"] = final_entered_at
            item["final_filter_entered_at_ms"] = final_entered_at
            next_symbols.append(symbol)
    counts["macd_signal_slope_5m"]["rejected"] = counts["macd_signal_slope_5m"]["entered"]-counts["macd_signal_slope_5m"]["passed"]
    current = next_symbols

    # Stage 3: check the 1m standard-MACD mixed-slope pattern. The 30m clock starts
    # when the symbol enters this final-filter basket after passing stage 2.
    signals = []
    next_symbols = []
    for symbol in current:
        item = results[symbol]
        counts["macd_signal_slope_1m"]["entered"] += 1
        entered_at_ms = int(new_entries[symbol]["final_filter_entered_at_ms"])
        error = None
        try:
            candles = sc.fetch_candles(symbol, "1m")
            line = _macd_signal_line_12_26_9(candles)
            pattern, pattern_details = _mixed_slope_pattern(line, direction, lookback=10)
            slopes = pattern_details.get("slopes_last_10_candles", [])
            recent_values = pattern_details.get("signal_line_values", [])
        except Exception as exc:
            candles = []
            pattern = False
            pattern_details = {"reason": "data_error"}
            slopes = []
            recent_values = []
            error = str(exc)
        confirmation_time_ms = int(time.time() * 1000)
        elapsed = max(0, confirmation_time_ms-entered_at_ms)
        within_window = elapsed < FINAL_WINDOW_MS

        live_ticker = None
        signal_price = None
        price_error = None
        if within_window and pattern and not error:
            try:
                latest_tickers = sc.get_tickers(symbol)
                live_ticker = latest_tickers.get(symbol, {})
                signal_price = sc.last_trade_price(live_ticker)
                if signal_price is None:
                    price_error = "latest Futures last-trade price unavailable"
            except Exception as exc:
                price_error = str(exc)
            # Include the live ticker request in the 30m deadline.
            confirmation_time_ms = int(time.time() * 1000)
            elapsed = max(0, confirmation_time_ms-entered_at_ms)
            within_window = elapsed < FINAL_WINDOW_MS

        if error or price_error:
            stage_data_errors += 1
        passed = within_window and pattern and not error and signal_price is not None
        _stage_record(
            item, "macd_signal_slope_1m", passed,
            elapsed_ms=elapsed,
            remaining_ms=max(0, FINAL_WINDOW_MS-elapsed),
            latest_nonzero_slopes=slopes,
            recent_signal_line_values=recent_values,
            **pattern_details,
            error=error or price_error,
            reason=(
                "expired" if not within_window else
                "data_error" if error else
                "signal_price_unavailable" if price_error or (pattern and signal_price is None) else
                "mixed_slopes_not_confirmed" if not pattern else
                "confirmed"
            ),
        )
        if passed:
            counts["macd_signal_slope_1m"]["passed"] += 1
            item["confirmed"] = True
            item["price"] = signal_price
            item["signal_time_ms"] = confirmation_time_ms
            item["window_active_ms"] = max(
                0, confirmation_time_ms-int(gate.get("cross_confirmed_ms") or confirmation_time_ms)
            )
            item["signal_price"] = signal_price
            item["signal_price_last_time"] = live_ticker.get("lastTime")
            item["cross_time_ms"] = int(gate["cross"]["time"])
            item["btc_cross_confirmed_ms"] = gate["cross_confirmed_ms"]
            item["btc_smc"] = gate["btc_smc"]
            item["engine_version"] = engine_version
            signals.append(item)
        else:
            next_symbols.append(symbol)
    counts["macd_signal_slope_1m"]["rejected"] = counts["macd_signal_slope_1m"]["entered"]-counts["macd_signal_slope_1m"]["passed"]

    chain_valid = (
        initial_filter_input == counts["macd_signal_slope_15m"]["entered"]
        and counts["macd_signal_slope_15m"]["passed"] == counts["macd_signal_slope_5m"]["entered"]
        and counts["macd_signal_slope_5m"]["passed"] == counts["macd_signal_slope_1m"]["entered"]
    )
    summary = {
        "report_version": f"scanner5-four-stage-v1-engine-1",
        "gate": gate_report, "basket_size": len(basket),
        "mover_basket_size": len(mover_ranked),
        "adx_er_basket_size": len(adx_er_ranked),
        "six_hour_cache_complete": True,
        "six_hour_failed_symbols": len(cache.get("failed", [])),
        "ranking_errors": len(cache.get("failed", [])),
        "filter_data_errors": stage_data_errors,
        "data_errors": len(cache.get("failed", [])) + stage_data_errors,
        "eligible_filter_input": initial_filter_input,
        "already_signaled_in_basket": already_signaled,
        "funnel": counts,
        "final_pass": counts["macd_signal_slope_1m"]["passed"],
        "confirmed_signals": len(signals), "chain_valid": chain_valid,
        "data_error_symbols": sorted(
            symbol for symbol, item in results.items()
            if any(
                isinstance(stage, dict) and stage.get("error")
                for stage in (item.get("filter_trace", {}) or {}).values()
            )
        ),
        "chain_checks": {
            "basket_to_macd15m": counts["macd_signal_slope_15m"]["entered"] + already_signaled == len(basket),
            "macd15m_to_macd5m": counts["macd_signal_slope_15m"]["passed"] == counts["macd_signal_slope_5m"]["entered"],
            "macd5m_to_macd1m": counts["macd_signal_slope_5m"]["passed"] == counts["macd_signal_slope_1m"]["entered"],
            "last_stage_to_signals": counts["macd_signal_slope_1m"]["passed"] == len(signals),
        },
        "stage_labels": STAGE_LABELS,
        "direction": direction,
        "six_hour_bucket_start_ms": cache.get("bucket_start_ms"),
        "directional_adx_er_formula": "ADX(14) * abs(ER(14)); DI direction and signed ER must both align with BTC",
        "btc_cross_time_ms": int(gate["cross"]["time"]),
    }
    summary["chain_valid"] = all(summary["chain_checks"].values())
    state["last_filter_report"] = summary
    state["last_symbols_scanned"] = initial_filter_input
    state["last_data_errors"] = len(cache.get("failed", [])) + stage_data_errors
    state["last_signals_count"] = len(signals)
    state["last_cycle_at_ms"] = int(time.time() * 1000)
    state["last_basket"] = basket
    return state, signals, basket, summary, gate_report


def remove_from_basket(state, symbol, basket_source=None, direction=None):
    """Remove one member from one basket side; the next ranked member fills its slot.

    basket_source is '6H_MOVERS' or '6H_ADX_ER'; direction is BUY or SELL.
    The two-argument legacy form retains the old global-exclusion behavior.
    """
    symbol = str(symbol).upper()
    if basket_source in ("6H_MOVERS", "6H_ADX_ER", "24H_MOVERS") and direction in ("BUY", "SELL"):
        exclusions = state.get("basket_exclusions", {})
        if not isinstance(exclusions, dict):
            exclusions = {}
        source_map = exclusions.get(basket_source, {})
        if not isinstance(source_map, dict):
            source_map = {}
        removed = set(source_map.get(direction, []))
        removed.add(symbol)
        source_map[direction] = sorted(removed)
        exclusions[basket_source] = source_map
        state["basket_exclusions"] = exclusions

        if basket_source == "24H_MOVERS":
            directional = state.get("directional_baskets", {})
            if isinstance(directional, dict):
                side = directional.get(direction, {})
                if isinstance(side, dict):
                    side["daily_movers"] = [
                        row for row in side.get("daily_movers", [])
                        if str(row.get("symbol", "")).upper() != symbol
                    ]
                    directional[direction] = side
                    state["directional_baskets"] = directional
            snapshot = state.get("last_baskets", {})
            if isinstance(snapshot, dict):
                directions = snapshot.get("directions", {})
                if isinstance(directions, dict) and isinstance(directions.get(direction), dict):
                    directions[direction]["daily_movers"] = [
                        row for row in directions[direction].get("daily_movers", [])
                        if str(row.get("symbol", "")).upper() != symbol
                    ]
                    snapshot["directions"] = directions
                    state["last_baskets"] = snapshot
            return state

        # Replace the removed member immediately in this exact shared side.
        cache = state.get("six_hour_universe_cache")
        if isinstance(cache, dict) and cache.get("complete"):
            excluded = set(state.get("excluded_symbols", []))
            metrics = cache.get("metrics", {})
            directional = state.get("directional_baskets", {})
            if not isinstance(directional, dict):
                directional = {}
            # Rebuild both directions from the same complete cache so the
            # shared snapshot remains usable regardless of the next BTC cross.
            for side_direction in ("BUY", "SELL"):
                side_movers, side_adx = _select_allowed_baskets(
                    side_direction, metrics, excluded, exclusions
                )
                directional[side_direction] = {
                    "movers": _basket_rows(side_movers, "6H_MOVERS", side_direction),
                    "adx_er": _basket_rows(side_adx, "6H_ADX_ER", side_direction),
                    "daily_movers": list(
                        directional.get(side_direction, {}).get("daily_movers", [])
                    ),
                }
            state["directional_baskets"] = directional

            snapshot = state.get("last_baskets", {})
            if not isinstance(snapshot, dict):
                snapshot = {}
            directions = {
                side_direction: {
                    "movers": list(directional[side_direction]["movers"]),
                    "adx_er": list(directional[side_direction]["adx_er"]),
                    "daily_movers": list(directional[side_direction].get("daily_movers", [])),
                }
                for side_direction in ("BUY", "SELL")
            }
            snapshot.update({
                "directions": directions,
                "direction": "BOTH",
                "snapshot_at_ms": int(time.time() * 1000),
                # Legacy aliases remain aligned with the direction of this removal.
                "movers": list(directions[direction]["movers"]),
                "adx_er": list(directions[direction]["adx_er"]),
            })
            state["last_baskets"] = snapshot
        else:
            # Backward compatibility for legacy one-direction snapshots used by
            # older persisted states and report controls.
            lifecycle = state.get("btc_scan_lifecycle", {})
            refresh_basket_snapshot(
                state, direction,
                (lifecycle.get("cross_time_ms") if isinstance(lifecycle, dict) else None)
                or state.get("last_basket_cross_time_ms"),
            )
        return state

    # Backward-compatible legacy behavior for callers not specifying a basket side.
    excluded = set(state.get("excluded_symbols", []))
    excluded.add(symbol)
    state["excluded_symbols"] = sorted(excluded)
    times = state.get("excluded_symbols_at_ms", {})
    if not isinstance(times, dict):
        times = {}
    times[symbol] = int(time.time() * 1000)
    state["excluded_symbols_at_ms"] = times
    entries = state.get("basket_entries", {})
    if isinstance(entries, dict):
        entries.pop(symbol, None)
        state["basket_entries"] = entries
    state["last_basket"] = [x for x in state.get("last_basket", [])
                            if str(x.get("symbol", "")).upper() != symbol]
    baskets = state.get("last_baskets")
    if isinstance(baskets, dict):
        for key in ("movers", "adx_er"):
            baskets[key] = [
                x for x in baskets.get(key, [])
                if str(x.get("symbol", "")).upper() != symbol
            ]
        state["last_baskets"] = baskets
    return state
