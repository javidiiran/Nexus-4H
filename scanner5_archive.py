"""Permanent hourly raw-market archive for every active Scanner 5 Futures symbol.

This module is deliberately independent of signal generation and basket selection.
It stores the complete Kraken ticker payload for the full active crypto-Futures
universe once per Tehran calendar hour. Incomplete universe snapshots are retried
by the next scanner cycle instead of being marked complete.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TEHRAN = ZoneInfo("Asia/Tehran")
ROOT = Path(__file__).resolve().parent
ARCHIVE_ROOT = ROOT / "reports" / "universe-hourly"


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


def _git_archive_state(target: Path) -> tuple[bool, bool]:
    """Return (is_committed, has_uncommitted_changes) for a repo archive."""
    try:
        relative = target.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        # Temporary roots used by unit tests are outside the live Git checkout.
        return target.is_file(), False
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", relative],
        cwd=ROOT, capture_output=True, text=True,
    ).returncode == 0
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", relative],
        cwd=ROOT, capture_output=True, text=True,
    ).stdout.strip() != ""
    committed = tracked and not dirty
    return committed, dirty or not tracked


def persist_hourly_archive(target: Path) -> dict[str, str]:
    """Commit the binary snapshot to main immediately; retry transient push races."""
    try:
        relative = target.resolve().relative_to(ROOT.resolve()).as_posix()
    except ValueError:
        return {"status": "local_test_only"}
    if not target.is_file():
        raise FileNotFoundError(target)
    env = os.environ.copy()
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    subprocess.run(["git", "config", "user.name", "github-actions[bot]"],
                   cwd=ROOT, check=True, capture_output=True, text=True)
    subprocess.run(["git", "config", "user.email",
                    "41898282+github-actions[bot]@users.noreply.github.com"],
                   cwd=ROOT, check=True, capture_output=True, text=True)
    subprocess.run(["git", "add", "--", relative], cwd=ROOT, check=True,
                   capture_output=True, text=True)
    staged = subprocess.run(["git", "diff", "--cached", "--quiet"],
                            cwd=ROOT, capture_output=True)
    if staged.returncode == 0:
        return {"status": "already_committed"}
    for attempt in range(1, 4):
        commit = subprocess.run(
            ["git", "commit", "-m", f"Archive Scanner 5 full market universe {target.stem}"],
            cwd=ROOT, capture_output=True, text=True,
        )
        if commit.returncode != 0 and "nothing to commit" not in (commit.stdout + commit.stderr).lower():
            raise RuntimeError(f"Git archive commit failed: {(commit.stderr or commit.stdout)[-1200:]}")
        push = subprocess.run(["git", "push", "origin", "HEAD:main"],
                              cwd=ROOT, capture_output=True, text=True)
        if push.returncode == 0:
            return {"status": "committed_to_main", "attempt": str(attempt)}
        if attempt == 3:
            raise RuntimeError(f"Git archive push failed after 3 attempts: {(push.stderr or push.stdout)[-1200:]}")
        subprocess.run(["git", "fetch", "origin", "main"], cwd=ROOT,
                       check=True, capture_output=True, text=True)
        rebase = subprocess.run(["git", "rebase", "origin/main"], cwd=ROOT,
                                capture_output=True, text=True)
        if rebase.returncode != 0:
            subprocess.run(["git", "rebase", "--abort"], cwd=ROOT,
                           capture_output=True, text=True)
            raise RuntimeError(f"Git archive rebase failed: {(rebase.stderr or rebase.stdout)[-1200:]}")
    raise RuntimeError("Git archive persistence failed unexpectedly")


def hourly_archive_due(root: Path | str | None = None,
                       now: datetime | None = None) -> bool:
    """True until this hour's snapshot is committed to the permanent main branch."""
    target = hourly_archive_path(root, now)
    if not target.exists():
        return True
    committed, _ = _git_archive_state(target)
    return not committed


def archive_hourly_universe_snapshot(
    tickers: dict[str, Any],
    instruments: list[str],
    market_context: dict[str, Any] | None = None,
    root: Path | str | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    if not isinstance(tickers, dict) or not tickers:
        return {"status": "deferred", "reason": "ticker_snapshot_empty"}
    symbols = sorted({str(item).strip().upper() for item in instruments
                      if str(item).strip()})
    if not symbols:
        return {"status": "deferred", "reason": "instrument_universe_empty"}
    normalized = {str(key).strip().upper(): value for key, value in tickers.items()
                  if str(key).strip()}
    missing = sorted(set(symbols) - set(normalized))
    if missing:
        return {
            "status": "deferred",
            "reason": "ticker_data_missing_for_active_symbols",
            "missing_count": len(missing),
            "missing_symbols": missing,
        }

    local = _now_tehran(now)
    utc = local.astimezone(timezone.utc)
    target = hourly_archive_path(root, local)
    if target.exists():
        persistence = persist_hourly_archive(target)
        return {"status": "already_saved", "path": str(target),
                "symbol_count": len(symbols), "persistence": persistence["status"]}
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "scanner5.hourly-full-universe.v1",
        "snapshot_at_tehran": local.isoformat(),
        "snapshot_at_utc": utc.isoformat(),
        "hour_bucket_tehran": local.strftime("%Y-%m-%d %H:00:00"),
        "exchange": "Kraken Futures",
        "universe_type": "active_crypto_futures",
        "universe_count": len(symbols),
        "ticker_count": len(normalized),
        "symbols": symbols,
        "tickers": {symbol: normalized[symbol] for symbol in symbols},
        "market_context": market_context or {},
        "retention_policy": "permanent_until_repository_owner_deletes",
    }
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    fd, temp_name = tempfile.mkstemp(prefix=".hourly-universe-", suffix=".tmp",
                                     dir=str(target.parent))
    try:
        with os.fdopen(fd, "wb") as raw:
            with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=9,
                               mtime=0) as compressed:
                compressed.write(encoded)
        # Atomic publication prevents the persistence job from committing a
        # partially written archive if the runner is interrupted.
        if target.exists():
            os.unlink(temp_name)
            return {"status": "already_saved", "path": str(target),
                    "symbol_count": len(symbols)}
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    persistence = persist_hourly_archive(target)
    return {"status": "saved", "path": str(target),
            "symbol_count": len(symbols), "ticker_count": len(normalized),
            "snapshot_at_tehran": local.isoformat(),
            "persistence": persistence["status"]}
