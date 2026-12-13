# Scanner 5

Kraken Futures scanner with **two independent motors** and **one shared set of directional baskets**.

- **Motor 1 gate:** BTC 1h LazyBear Impulse MACD cross aligned with BTC 4h Impulse MACD direction, then confirmed by BTC 15m SMC.
- **Motor 2 gate:** BTC 30m LazyBear Impulse MACD cross aligned with BTC 1h Impulse MACD direction, then independently confirmed by BTC 15m SMC.
- Each motor owns its own five-hour BTC scan window, filter state, basket-entry clocks, signal history and deduplication.
- Both motors share the same four hourly refreshed directional lists: 10 six-hour movers and 10 directional ADX+ER symbols for BUY, and the same two lists for SELL. Each motor scans only the direction of its own active BTC gate.
- The allowed candidate set is the deduplicated union of the two lists for that direction.
- Asset filters run sequentially: own 1h regular MACD → 15m SQZMOM pivot → 5m Impulse MACD Signal slope → 1m Impulse MACD Signal pivot within 30 minutes of that symbol's basket entry.
- Automatic reports identify the motor and share one Tehran-local daily sequence. Manual reports and daily signal history remain motor-specific.
- The window report includes both BTC gates and the latest BTC 15m SMC box. The basket controls show BUY and SELL lists with scoped removal controls.
- Daily aggregate report: 23:50 Asia/Tehran. CLEAR TODAY'S SIGNALS preserves older history, dedupe keys and archived reports.
- One continuous GitHub Actions workflow validates before scanning, preserves active runs and queues the next session. No orders are placed.

See [SCANNER5_SPEC.md](SCANNER5_SPEC.md) for the full implementation contract.
