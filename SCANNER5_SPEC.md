# Scanner 5 — two independent motors with shared directional baskets

## Scope and safety
- Kraken Futures only. No spot market and no order execution.
- Motor 1 and Motor 2 are separate signal engines. They share only the completed market-data cache and the four published directional basket lists.
- Each motor owns its BTC gate lifecycle, scan window, basket-entry clocks, filter report, signal history, pending delivery and deduplication keys.
- BTC (`PF_XBTUSD`) and XAUT (`PF_XAUTUSD`) are permanent report-context symbols, not basket members or signal candidates.
- The active workflow is `.github/workflows/scanner5-live.yml`. It validates before scanning, preserves an in-progress scan, and queues the next continuous session.

## Shared basket construction
- Before either motor scans, one shared snapshot is built for both directions: BUY and SELL.
- Each direction contains two independently ranked lists:
  1. **6H movers:** top ten positive six-hour returns for BUY, or top ten most negative six-hour returns for SELL.
  2. **6H ADX+ER:** top ten contracts whose +DI/-DI dominance and signed Kaufman ER agree with the direction; rank by ADX(14) × abs(ER(14)). No extra ADX threshold is applied.
- The allowed candidate set for a direction is the deduplicated union of its two lists. A symbol in both lists is scanned once and retains both source labels.
- BTC and XAUT are excluded from both lists. Permanent exclusions and source/direction-scoped Telegram removals are honored.
- Six-hour candles are aggregated from six consecutive fully closed UTC 1h candles aligned to 00:00/06:00/12:00/18:00. Six-hour return compares the latest completed 6h close with the preceding completed 6h close.
- The four lists are refreshed together at each UTC hour. A partial refresh is never published. Existing complete lists remain available while a refresh is being built; on first startup, scanning waits until all four top-ten lists are complete.
- Universe candles are fetched in batches of six, failed symbols are retried up to three times, and final failures are recorded separately from filter rejections.
- Each motor preserves a symbol's entry time while it remains in that direction's union. Leaving the union and later re-entering starts a new entry clock. BUY and SELL clocks are separate.

## Motor activation gates

**Cross-source invariant:** the Motor 1 BTC 1h crossover and Motor 2 BTC 30m crossover are both detected only by LazyBear Impulse MACD line/signal crossings. If the current closed Impulse MACD value is exactly zero (neutral/dead zone), that candle cannot confirm a cross. Regular MACD is never a fallback or confirmation source for either BTC crossover.

## Motor activation gates

### Motor 1
1. Find the latest fully closed BTC 1h LazyBear Impulse MACD cross.
2. Require the latest fully closed BTC 4h Impulse MACD direction to agree with the 1h cross.
3. Require the newest surviving confirmed BTC 15m SMC order block (Internal or Swing) to agree with the cross. A box already closed at cross confirmation qualifies immediately; a later box must close and produce a 15m close breakout in the cross direction.
4. The confirmation deadline is five hours after the 1h cross candle closes. After the SMC confirmation and successful START notification, the Motor 1 scan window remains active only until that original deadline.

### Motor 2
1. Find the latest fully closed BTC 30m LazyBear Impulse MACD cross.
2. Require the latest fully closed BTC 1h Impulse MACD direction to agree with the 30m cross.
3. Apply the same BTC 15m SMC confirmation rule, independently for Motor 2.
4. The confirmation deadline is five hours after the 30m cross candle closes. The Motor 2 lifecycle is independent of Motor 1.

- A mismatch or unavailable higher-timeframe direction blocks activation; unavailable data is not treated as agreement.
- Each motor has its own lifecycle key and START/END notifications. A gate being inactive for one motor does not prevent the other motor from scanning.
- Both directional baskets are prepared independently of either BTC gate. Each active motor scans only the direction selected by its own BTC gate.

## Four sequential asset filters
Every stage receives only symbols passed by the previous stage. For each stage:
- input = previous stage output;
- rejected = input − output;
- output = passed.
- A symbol rejected at a stage is not sent to a later stage in that cycle.

1. **Own-asset 1h regular MACD:** MACD line must be above its signal for BUY or below for SELL.
2. **Own-asset 15m SQZMOM:** the last four closed histogram values must form a trough followed by two rising segments for BUY, or a peak followed by two falling segments for SELL.
3. **Own-asset 5m Impulse MACD Signal slope:** the latest closed Signal-line segment must slope in the BTC direction.
4. **Own-asset 1m Impulse MACD Signal pivot:** the last four closed Signal-line values must form the same directional trough/peak pattern. The deadline is 30 minutes from that symbol's own entry into the current directional union. When confirmed within the deadline, emit and persist the signal immediately.

- All signal calculations use fully closed candles.
- The Impulse MACD uses LazyBear ZLEMA, SMMA(34) high/low bands and SMA(9) signal; ZLEMA must not be replaced with DEMA.
- Latest traded Futures price is used for the signal price; mark/index price is not a substitute.
- Signal identity is motor-specific and includes symbol, direction, basket entry, BTC cross and engine version.

## Independence and shared-state contract
- The orchestrator creates separate deep-copied state documents for the two motors and runs them concurrently with separate HTTP sessions.
- The motors do not share BTC lifecycle, gate status, filter state, signal history, dedupe keys or basket-entry clocks.
- The motors receive the same immutable completed basket snapshot and ticker snapshot for a cycle.
- A failure in one motor is recorded for that motor and does not cancel the other motor's completed result.
- Shared exclusions and basket removals are merged under the state lock so an in-flight scan cannot permanently overwrite a Telegram change.

## Reports, controls and archives
- Automatic reports identify the owning motor and share one Tehran-local daily sequence across both motors, resetting at 00:00 Tehran.
- Each motor has its own manual report and daily signal history.
- The window report shows each motor's BTC timeframe, cross direction/time, closed candles since cross, SMC confirmation, remaining deadline and gate reason; it also sends the BTC chart and latest confirmed BTC 15m SMC box.
- The basket control displays both directions and both ranked lists. A removal applies only to the selected source and direction; the next eligible rank fills that slot.
- The daily aggregate report runs at **23:50 Asia/Tehran** and is marked delivered only after successful delivery.
- CLEAR TODAY'S SIGNALS removes only signals and pending signal payloads from the current Tehran calendar day. Older signal history, emitted-signal dedupe keys, motor state, exclusions and archived reports/charts remain intact.
- Reports and charts are stored in date-scoped archives and merged into the daily package without replacing existing reports.

## Continuous workflow
- Only one workflow file is used for Scanner 5.
- Cleanup runs before checkout: obsolete queued runs are cancelled, completed runs are deleted, and in-progress runs are preserved.
- Workflow-level and scan-job concurrency both use `cancel-in-progress: false`; an active scan is never cancelled merely because a newer run is queued.
- The scan session runs for 350 minutes, persists state and archives, then queues the next session from `main`.
- Validation includes Python syntax/import checks, the regression suite and smoke tests before the scan job can start.

## Required regression coverage
Tests cover complete UTC six-hour aggregation, directional ADX/ER rankings, all four shared basket lists, top-ten ranking and union deduplication, basket entry clocks, scoped removals, each motor's higher-timeframe gate alignment and independent lifecycle, the four sequential filters, the 30-minute final deadline, signal deduplication, state merges, daily clearing, report sequencing, archive merging and continuous workflow safety.
