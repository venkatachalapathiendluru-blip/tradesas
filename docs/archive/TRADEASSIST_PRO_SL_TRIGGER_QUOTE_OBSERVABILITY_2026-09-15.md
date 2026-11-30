# TRADEASSIST PRO SL/TARGET TRIGGER QUOTE OBSERVABILITY — REPORT

**Status:** OBSERVABILITY_IMPLEMENTED_AND_VERIFIED
**Date:** 2026-09-15
**Scope:** Telemetry-only. No behavioral changes to SL/target/execution/DTE/CE-PE/signal/risk/P&L.

---

## 1. Summary

Persist the exact accepted trigger-quote and its provenance at every quote-driven
AutoTrade close so future forensic audits need no inference.  The feature adds
12 nullable telemetry fields to `AutoTrade`, a `_quote_from_paper_cache` / `_ltp_and_quote`
helper pair that mirrors the existing LTP sourcing path while carrying metadata,
and `max_favorable_ltp` / `max_adverse_ltp` move-extreme columns tracked each
monitor tick.  All fields are purely observational — they never influence the exit
decision.  The SL TRIGGER block is now visible in the portfolio trade-detail modal.

---

## 2. Schema (migration `0036_autotrade_exit_trigger_quote_observability.py`)

**12 new nullable columns on `AutoTrade`** (all `null=True, blank=True`):

| Column | Type | Purpose |
|---|---|---|
| `exit_trigger_ltp` | Decimal(10,2) | Accepted trigger LTP that caused the exit |
| `exit_trigger_bid` | Decimal(10,2) | Quote bid at trigger (NULL when feed has no bid/ask) |
| `exit_trigger_ask` | Decimal(10,2) | Quote ask at trigger (NULL when feed has no bid/ask) |
| `exit_trigger_mid` | Decimal(10,2) | `(bid+ask)/2` at trigger (NULL when bid/ask unavailable) |
| `exit_trigger_source` | Char(32) | Quote source (e.g. upstox, broker) |
| `exit_trigger_data_source` | Char(32) | Canonical provider label |
| `exit_trigger_instrument_key` | Char(64) | `exchange\|token` of the trigger quote |
| `exit_trigger_received_at` | Char(64) | Feed `received_at` stamp (verbatim) |
| `exit_trigger_age_s` | Float | Age (seconds) of the accepted trigger quote |
| `exit_trigger_provenance` | Char(32) | `REAL_LIVE` or `FRESH_CACHE` |
| `max_favorable_ltp` | Decimal(10,2) | Highest premium seen while position was open |
| `max_adverse_ltp` | Decimal(10,2) | Lowest premium seen while position was open |

Historical rows remain NULL — no backfill.

---

## 3. Quote Sourcing Chain (unchanged LTP, new metadata)

`_check_trade` now calls `_ltp_and_quote(trade)` which mirrors `_ltp_for_trade` exactly:

```
Paper → _quote_from_paper_cache(index, strike, ot)
  Tier 1: instrument_lookup + quote_gate.get_live_quote
    → (ltp, {source, data_source, instrument_key, received_at, age_s, provenance=REAL_LIVE, bid=None, ask=None, mid=None})
  Tier 2: optionchain.data_cache (fresh, non-synthetic only)
    → (ltp, {source, data_source, instrument_key="", received_at="", age_s, provenance=FRESH_CACHE, bid/ask/mid from row})

Live → adapter.get_ltp(instrument_token) first
  → (ltp, {source="broker", data_source="broker", instrument_key, received_at="", age_s=None, provenance=REAL_LIVE, bid=None, ask=None, mid=None})
  Fallback: _quote_from_paper_cache (same as paper)
```

**`_ltp_from_cache`** kept as backward-compatible float-only wrapper (no rename).
All existing callers (api_views, views, position_publisher, analytics, tests) continue working.

**Single read, no extra requests:** The metadata returned by `_ltp_and_quote` describes
the exact value that `_check_trade` used for the decision — the same tick that
would have triggered the close anyway.

---

## 4. Close Paths Audited

| Exit Reason | Close Function | Telemetry |
|---|---|---|
| SL | `_close_trade(trade, ltp, "SL", quote_meta=...)` | Persisted |
| TRAIL_SL | `_close_trade(trade, ltp, "TRAIL_SL", quote_meta=...)` | Persisted |
| TARGET | `_close_trade(trade, ltp, "TARGET", quote_meta=...)` | Persisted |
| TIMESTOP | `_close_trade(trade, ltp, "TIMESTOP", quote_meta=...)` | Persisted |
| DRAWDOWN | `_close_trade_market()` → `_ltp_and_quote` | Persisted |
| EOD | `_close_trade(trade, ltp, "EOD")` — no `quote_meta` | NULL |
| MANUAL | views.py — separate save block, no `_close_trade` | NULL |
| Reconciler | `position_reconciler._close_trade(trade, ep, reason)` | NULL |

---

## 5. Move-Extremes Tracking

`_check_trade` runs `_track_move_extremes(trade, ltp)` on every 60s monitor tick:

- `max_favorable_ltp`: highest LTP seen while position was open
- `max_adverse_ltp`: lowest LTP seen while position was open
- Saved via `trade.save(update_fields=[...])` only on a new extreme (no DB churn on unchanged values)

Historical rows: NULL (not tracked before 2026-09-15).

---

## 6. Trade-296 Regression Test

```python
test_accepted_trigger_ltp_frozen_at_close_not_overwritten:
  - Trade opens at 129.15, SL=116.24
  - Tick 1: ltp=115.75 (liveprice broker tick) → SL triggers → trade closes
  - exit_trigger_ltp = 115.75 (persisted, REAL_LIVE)
  - Tick 2: ltp=118.00 (later snapshot, above SL)
  - _check_trade exits early on status != OPEN → telemetry frozen at 115.75
```

The accepted trigger LTP is the FIRST value that crossed SL, byte-identical
to the decision LTP.  A later snapshot cannot overwrite it.

---

## 7. UI: SL TRIGGER Block (`showTd` modal)

The trade-detail modal now renders a teal-bordered "SL Trigger Quote" block when
`trigger_quote` is non-null:

- **Trigger LTP** — the accepted price that caused the exit
- **Quote Source** / **Data Quality** (REAL_LIVE green / FRESH_CACHE amber)
- **Bid** / **Ask** / **Mid** — when available
- **Quote Age** — seconds since the feed tick
- **Quote Time** — `received_at` stamp
- **Instrument** — `exchange|token`
- **Max Favorable Move** / **Max Adverse Move** — peak extremes shown above the block

The `trade_detail` API (`/autotrade/api/trade/<id>/detail/`) now includes:
```json
"trigger_quote": { "ltp", "bid", "ask", "mid", "source", "data_source",
                   "instrument_key", "received_at", "age_s", "provenance" },
"max_favorable_ltp": 120.00,
"max_adverse_ltp": 104.00
```

`trigger_quote` is `null` when the close had no accepted quote (EOD, MANUAL, reconciler).

---

## 8. Test Results

| Suite | Before | After |
|---|---|---|
| `test_sl_scenarios.py` (20 tests) | 20 passed | 20 passed |
| `tests/test_quote_gate.py` (5 tests) | 5 passed | 5 passed |
| `autotrade/tests.py` (57 tests) | 57 passed | 57 passed |
| `test_sl_trigger_quote_observability.py` (21 tests) | — | 21 passed |
| **Total relevant** | **82 passed** | **103 passed** |
| Full repo (excl. pre-existing flaky) | 1586 passed, 1 failed (pre-existing) | 1586 passed, 1 failed (same pre-existing) |

One pre-existing failure: `test_conf55_signal_is_actionable_in_poll` — unrelated
to this feature; fails on clean checkout too.

---

## 9. Real Broker Calls

`REAL_BROKER_CALLS = 0`.  All telemetry is captured from the same in-memory cache /
Redis quote that `_check_trade` already reads for its decision.  No additional
market-data request, broker call, or realtime subscription was introduced.

---

## 10. Historical Rewrites

Zero historical AutoTrade/TradeSignal rows were modified by this feature.
All new fields are `null=True, blank=True` — existing rows default to NULL/blank.

---

## 11. WIP Preserved

All files in the pre-existing WIP state remain untouched by this feature.
The secondary-signal execution boundary work (tests, views) is unaffected.

---

## 12. Areas for Future Improvement

- **`_close_trade` update_fields**: When telemetry is present, the `trade.save()`
  call now writes all 12 new fields + 2 extremes on every close.  For 50+ open
  positions this is negligible (one save per 60s tick, 2 fields on a new extreme);
  worth monitoring if position counts grow significantly.

- **EOD / MANUAL telemetry**: Currently NULL per spec.  If forensic audits need
  the LTP that EOD used, the same `_quote_from_paper_cache` / broker adapter
  pattern could be wired in.

- **`received_at` for data_cache tier**: The data_cache payload carries a display
  `ts` ("HH:MM:SS") but not a feed stamp.  If the Upstox WS feed adds a per-tick
  `received_at` at the chain-row level, `exit_trigger_received_at` would benefit
  from it (currently blank for tier-2 hits).

- **Midpoint formula**: Currently `(bid+ask)/2` — standard mid.  If the platform
  adopts a weighted mid (e.g. based on depth ratios), the `_quote_from_paper_cache`
  tier-2 path is the only place to change.
