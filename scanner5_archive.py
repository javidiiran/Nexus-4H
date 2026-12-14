"""Independent minimal archive of Scanner 5's recommended candidate assets.

Only symbol, recommendation timestamp, observed last-trade price and a compact
entry-setup label are stored. No ticker payload, indicators, candle data, motor
state, filter traces or market-wide universe data are written here.
"""
from __future__ import annotations

import gzip
import json
import math
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any

TEHRAN = ZoneInfo("Asia/Tehran")
ROOT = Path(__file__).resolve().parent
ARCHIVE_ROOT = ROOT / "reports" / "recommended-hourly"


def _now_tehran(now: datetime | None = None) -> datetime:
    value = now or datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(TEHRAN)


def hourly_archive_path(root: Path | str | None = None,
                        now: datetime | None = None) -> Path:
    base = Path(root) if root is not None else ARCHIVE_ROOT
    local = _now_tehran(now)
    return (base / local.strftime("%Y") / local.strftime("%m") /
            local.strftime("%d") / f"{local:%Y%m%dT%H00}.json.gz")


def hourly_archive_due(root: Path | str | None = None,
                       now: datetime | None = None) -> bool:
    return not hourly_archive_path(root, now).exists()


def _last_price(ticker: Any) -> float | None:
    if not isinstance(ticker, dict):
        return None
    for key in ("last", "lastPrice"):
        try:
            value = float(ticker.get(key))
            if math.isfinite(value) and value > 0:
                return value
        except (TypeError, ValueError, OverflowError):
            continue
    return None


def build_recommendation_rows(
    directional_baskets: dict[str, Any],
    tickers: dict[str, Any],
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    if not isinstance(directional_baskets, dict) or not isinstance(tickers, dict):
        return []
    local = _now_tehran(now)
    timestamp = local.isoformat()
    normalized_tickers = {str(k).strip().upper(): v for k, v in tickers.items()}
    collected: dict[tuple[str, str], dict[str, Any]] = {}
    source_labels = {
        "movers": "6H_MOVERS",
        "adx_er": "6H_ADX_ER",
        "daily_movers": "24H_MOVERS",
    }
    for direction in ("BUY", "SELL"):
        side = directional_baskets.get(direction, {})
        if not isinstance(side, dict):
            continue
        for source_key, setup_label in source_labels.items():
            rows = side.get(source_key, [])
            if not isinstance(rows, list):
                continue
            for row in rows:
                if not isinstance(row, dict) or not row.get("symbol"):
                    continue
                symbol = str(row["symbol"]).strip().upper()
                price = _last_price(normalized_tickers.get(symbol))
                if not symbol or price is None:
                    continue
                key = (symbol, direction)
                entry = collected.setdefault(key, {
                    "symbol": symbol,
                    "timestamp": timestamp,
                    "price": price,
                    "entry_setup": f"{direction} | {setup_label}",
                })
                existing = entry["entry_setup"]
                if setup_label not in existing:
                    entry["entry_setup"] = existing + " + " + setup_label
    return list(collected.values())


def archive_recommendations_hourly(
    directional_baskets: dict[str, Any],
    tickers: dict[str, Any],
    root: Path | str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    target = hourly_archive_path(root, now)
    if target.exists():
        return {"status": "already_saved", "path": str(target)}
    rows = build_recommendation_rows(directional_baskets, tickers, now)
    if not rows:
        return {"status": "deferred", "reason": "no_recommendations_with_valid_prices"}
    # Do not publish a partial hourly snapshot: every selected candidate must
    # have a timestamp, price and entry setup.
    expected = set()
    for direction in ("BUY", "SELL"):
        side = directional_baskets.get(direction, {}) if isinstance(directional_baskets, dict) else {}
        if isinstance(side, dict):
            for source in ("movers", "adx_er", "daily_movers"):
                for row in side.get(source, []) if isinstance(side.get(source, []), list) else []:
                    if isinstance(row, dict) and row.get("symbol"):
                        symbol = str(row["symbol"]).strip().upper()
                        if symbol in {str(k).strip().upper() for k in tickers}:
                            expected.add((symbol, direction))
    actual = {(row["symbol"], row["entry_setup"].split(" | ", 1)[0]) for row in rows}
    if expected and expected - actual:
        return {"status": "deferred", "reason": "candidate_price_missing",
                "missing_count": len(expected - actual)}
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".recommendations-", suffix=".tmp",
                                     dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9, mtime=0) as compressed:
                compressed.write(json.dumps(rows, ensure_ascii=False,
                                             separators=(",", ":"), allow_nan=False).encode("utf-8"))
        if target.exists():
            os.unlink(temp_name)
            return {"status": "already_saved", "path": str(target)}
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return {"status": "saved", "path": str(target),
            "recommendation_count": len(rows),
            "timestamp": rows[0]["timestamp"]}
