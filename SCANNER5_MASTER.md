# Scanner 5 — Master Source Baseline

This file is the permanent reference for the Scanner 5 source structure and the baseline to compare against before any future edit.

## Frozen baseline

- Repository: `javidiiran/scanner-5`
- Baseline commit: `92d1cfa24b1b0e9b11671e71d55e527531c43422`
- Baseline date: 2026-12-13
- Baseline validation: Regression suite (73 tests) and new-engine smoke tests passed in Actions run #459. The live scan was started by that run.
- Baseline commit URL: https://github.com/javidiiran/scanner-5/commit/92d1cfa24b1b0e9b11671e71d55e527531c43422

The exact source files at this baseline remain recoverable from the commit above. Their blob IDs are recorded below to identify the precise versions.

## Master source files

| File | Baseline blob SHA | Responsibility |
|---|---|---|
| `scanner.py` | `2d92445d2a8d6ddfb087a3908ba40d0fd59a8ed8` | Shared Scanner 5 functions: exchange/API access, candles and indicators, state persistence, shared baskets, parallel engine cycle runner, Telegram messaging, market metrics, technical ratings, market phase, report formatting/numbering, daily packages, and main run entry point. |
| `scanner5_engine_1.py` | `9b284d7962a03ea61dcc36077dae75a7666f218a` | Scanner 5 Motor 1: basket selection, BTC gate/lifecycle, SMC informational status, four-stage signal pipeline, and basket removal. |
| `scanner5_engine_2.py` | `a6e65ef78c7ff15f96630587def9d3e7bd27bbd8` | Scanner 5 Motor 2: its own timeframe/gate lifecycle and four-stage signal pipeline, with shared basket architecture. |
| `scanner5_continuous.py` | `1fa19ae9a7474f17ee05c6cb121a0a1097c81f7e` | Continuous runtime, Telegram control panel, daily report scheduling, state persistence, and session lifecycle. |
| `.github/workflows/scanner5-live.yml` | `31f32dd2587d2f6dbc528caa518f11cc16758b2d` | The single active live workflow and its latest-run cleanup/serial continuation behavior. |
| `tests/test_scanner5.py` | baseline commit above | Regression tests for the shared functions, both motors, reports, timing, workflow continuity, and state. |

## Permanent change boundary

1. This baseline is the reference source for Scanner 5. Do not redesign, rewrite, reorganize, or replace its architecture.
2. Every future request must be implemented only in the exact function/block/file that the requested behavior requires.
3. Do not alter the other motor, shared basket logic, workflow, reports, state format, filters, or unrelated functions unless the request explicitly requires that exact area.
4. Before editing, compare the target section with this baseline and the current `main`; preserve all unrelated code.
5. After editing, inspect the diff and verify that only the requested section changed. Run the relevant tests and the Scanner 5 regression/smoke checks before reporting success.
6. Keep work on `main`; do not create test branches or duplicate engine/workflow structures.
7. Preserve the existing one-live-workflow/latest-run cleanup behavior. Do not weaken or rewrite it during unrelated fixes.
8. Permanent Actions history retention: in `.github/workflows/scanner5-live.yml`, after a successful scan and before queuing the next continuous session, delete only completed runs of this same workflow whose `created_at` is earlier than the current successful run. Keep the current run; never delete queued or in-progress runs. Keep this rule and its regression test in every future workflow edit. This cleanup affects Actions run history only; it must not delete repository reports, signal archives, or scanner state.

## Crypto Futures universe and shared basket invariants

- get_instruments() is the single authoritative allow-listed crypto Futures universe for all three shared baskets.
- Scanner 5 is Futures-only: instrument discovery uses only the Kraken Futures instruments endpoint; market prices and 24h changes use only the Kraken Futures tickers endpoint. Never call Kraken Spot endpoints or use Spot asset metadata in basket formation.
- Identify eligible crypto contracts using the maintained FUTURES_CRYPTO_BASES allow-list against the normalized Futures underlying, with contract-symbol fallback. Do not admit a contract solely from PF_/FF_ prefixes; non-crypto Futures (FX, tokenized equities, indices, equities, and commodities) remain excluded.
- Preserve accepted Futures contract types, tradeable checks, and suspension checks for all baskets.
- All three shared directional sources (movers, adx_er, daily_movers) must be independently ranked and validated to the same BASKET_SIZE target for BUY and SELL, then passed to both engines through the same shared-basket object.
- Any future edit to the crypto-universe resolver must retain tests for BTC/XBT aliases, symbol fallback, non-crypto exclusion, and all-three-source propagation to both engines.

## How to restore the exact master source

Use commit `92d1cfa24b1b0e9b11671e71d55e527531c43422` as the pinned source baseline (canonical full SHA is listed in the Frozen baseline section). Retrieve the required file at that commit; do not restore the whole repository when only one function needs correction.


## BTC Impulse MACD cross confirmation rule (2026-12-13)

- The BTC 1h cross for Motor 1 and BTC 30m cross for Motor 2 must be discovered exclusively from the shared LazyBear Impulse MACD line-versus-signal crossover function `last_closed_cross`.
- An Impulse MACD value of exactly zero is the neutral/dead-zone state and cannot confirm a crossover on that candle. A neutral current bar must return no confirmed cross, even if a conventional MACD would show a crossover.
- Do not replace or supplement the BTC cross-discovery source with regular MACD. Keep this rule shared by both motors.
- The separate regular-MACD asset filter, where present in the signal pipeline, is not a BTC 1h/30m cross detector and must not be used as one.

## Signal-line pivot filter rule (2026-12-13)

- In both motors, the 5m Impulse MACD signal-line stage uses the same completed pivot/reversal condition as the 1m stage: BUY requires the last two non-flat slopes to be falling then rising; SELL requires rising then falling.
- The 5m stage is checked exactly once per symbol per basket entry. Its pass/fail result is persisted in the engine state and reused on later cycles, so a failed symbol is not repeatedly rechecked and a passed symbol proceeds to the 1m stage without another 5m fetch. It has no waiting/retry timer or 30-minute deadline and does not require a separate 5m MACD cross.
- The 1m Impulse MACD pivot remains the final confirmation stage. Its 30-minute deadline starts separately for each symbol at the moment it enters the final-filter basket, immediately after passing the 5m stage; it is not measured from initial basket entry. Persist `final_filter_entered_at_ms` per symbol and preserve it across cycles.
