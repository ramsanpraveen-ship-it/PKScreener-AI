# Intraday Historical Data Coverage

Coverage audit captured 14 December 2026 at 06:10 UTC.

| Measure | Available locally |
| --- | ---: |
| Archived WebSocket observation files | 15 |
| Stored 1/5/15-minute bars | 139,445 |
| Aggregation windows marked closed | 127,325 |
| Symbols | 495 |
| Exchange dates | 5 (7–14 December 2026) |
| Source label | Kite Connect WebSocket |
| Bar coverage label | `ticks_observed_only` |
| Eligible for historical backtesting | No |

The `complete` field on some observations means that the aggregation window ended. It does not prove that all trades were observed, so it cannot be interpreted as a complete candle. These bars also lack verified point-in-time Nifty 100 membership, adjusted historical prices, and regime-complete coverage. They are useful for future connectivity and collection diagnostics only.

All eight candidate families are `INSUFFICIENT_DATA`. Trade counts, expectancy, win rate, profit factor, drawdown, and out-of-sample values are deliberately blank. The current accepted strategy count is zero; intraday automatic entries remain disabled.

Regenerate the machine-readable report after collecting more data:

```sh
python scripts/audit_intraday_history.py
python scripts/audit_intraday_history.py --output /tmp/intraday_coverage.json
```

## Collecting future history

The read-only collector uses the protected local Kite API and the verified current Nifty 100 EQ snapshot. It resumes by merging candles on exchange-local timestamps. The collector writes `kite_historical_unverified` provenance and always sets `backtest_eligible` to false because today's universe cannot establish historical membership and price-action completeness still needs review. Keep the API token in the environment; it is never written into the archive.

```sh
export PKSCREENER_API_TOKEN='local API token'
python scripts/collect_intraday_history.py --start 2026-12-01 --end 2026-12-12 --interval 5minute
python scripts/collect_intraday_history.py --start 2026-12-01 --end 2026-12-12 --interval minute
```

Requests are limited to 14 calendar days and can be rerun safely. `--dry-run` prints the request count without contacting the API. A collected archive becomes research input only after independent coverage, point-in-time constituents, adjustment, liquidity, spread, and market-regime checks.

The report is an archive audit, not a performance evaluation. A research-ready bundle still needs complete 1-minute/5-minute OHLCV, point-in-time Nifty 100 membership, corporate-action/price-adjustment provenance, liquidity and spread history, benchmark/regime data, and chronological development/validation/out-of-sample periods.
