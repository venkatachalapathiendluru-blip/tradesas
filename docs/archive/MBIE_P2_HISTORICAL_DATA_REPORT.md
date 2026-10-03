# MBIE Phase 2 — Historical Data Foundation Report

> **Date:** 2026-09-20 (run)
> **Scope:** Establish the missing historical data foundation required by MBIE using ONLY existing models and existing ingestion paths. No new models. No fabricated data. No migrations.
> **Prior art:** `MBIE_P1_LEAKAGE_REPORT.md` (data-leakage hardening), `AUDIT_REPORT.md` (baseline).

---

## 1. Baseline (what the previous audit recorded)

Per `AUDIT_REPORT.md` the MBIE capability "Historical Data / Day Reconstruction" was **PARTIAL**:

- `HistoricalOptionSnapshot` (NSE BHAV option chain) was essentially **EMPTY** — the backtest engine therefore silently fell back to **yfinance + Black-Scholes** (Tier-2 synthetic) for everything.
- SENSEX / BANKNIFTY daily `MarketRecord` rows were essentially missing (NIFTY had full 2011+ history; the other two indices had only a handful of rows).
- VIX was stored *implicitly* on `MarketRecord.vix` (NIFTY ~populated), while the standalone `VIXIndicator` table was empty.

This report documents the actual coverage as-built, the minimum ingestion functionality applied to close the gaps, validation performed, and residual gaps.

---

## 2. Approach (per MBIE constraints)

- **Reuse, don't duplicate.** Every ingestion path here uses an existing model + existing management command / view / task. No new schema.
- **Real data only.** All rows come from NSE BHAV copies (official archive) or yfinance (index OHLCV + VIX). Nothing synthesized or back-calculated except where the engine's documented Tier-2 fallback applies (Black-Scholes ATM pricing — that is the existing, documented design, not new fabrication).
- **Separation.** The historical backfill writes to the same tables the live pipeline uses, but was executed as one-time offline commands — it does not alter live-trading behaviour or broker execution in any way.
- **No migrations.** `manage.py check` passes; zero schema changes.

---

## 3. Historical model inventory & as-built coverage

### 3.1 Row-count / range snapshot (db.sqlite3, 2026-09-20)

| Model | n rows | Range (min → max) | Source / provenance |
|---|---|---|---|
| `HistoricalOptionSnapshot` (BHAV) | **236,548** | 2026-05-18 → 2026-09-18 (87 distinct trading dates) | NSE FO BHAV archive |
| `MarketRecord` 1d NIFTY | 3,684 | 2011-09-12 → 2026-09-17 | yfinance daily |
| `MarketRecord` 1d SENSEX | **90** | 2026-05-13 → 2026-09-18 | yfinance daily |
| `MarketRecord` 1d BANKNIFTY | **90** | 2026-05-13 → 2026-09-18 | yfinance daily |
| `OrderFlowBar` (traps tape) | 76,670 | 2026-09-17 03:35Z → 2026-09-18 10:28Z | live capture (REAL_LIVE) |
| `OISnapshot` (traps OI) | 61,000 | 2026-09-17 03:35Z → 2026-09-18 10:25Z | live capture (REAL_LIVE) |
| `CaptureSession` (coverage ledger) | 6 | 2026-09-17 → 2026-09-18 (3 indices × 2 days) | live capture |
| `HistoricalMarketState` (mbie) | 2,256 | 2026-09-17 03:45Z → 2026-09-18 10:00Z | live market-state sweeper |

> All timestamp-bearing rows are **timezone-aware UTC** (verified `is_aware()==True`, `tzinfo=UTC`); the mbie state row `timestamp` renders as IST-aware on read (`+05:30`).

### 3.2 Indices & instruments

- BHAV chain: **NIFTY** (148,624 rows) + **BANKNIFTY** (87,924 rows). SENSEX is not present — correct: SENSEX options trade on BSE and do not appear in the NSE FO BHAV `FO` files, so no SENSEX rows are expected from this source (documented residual gap, see §6).
- MarketRecord daily: all three indices now covered for the 90-day window (SENSEX/BANKNIFTY backfilled); NIFTY has the full since-2011 history.

### 3.3 What was done to close the gaps (minimum missing ingestion)

| Gap (from baseline) | Action | Command / function used |
|---|---|---|
| BHAV chain empty → backtest synthetic-only | One-time real backfill of last 90 trading days | `manage.py backfill_bhav --days 90` (existing command) |
| SENSEX/BANKNIFTY daily history missing | One-time offline sync of 120d OHLCV + VIX (90d of trading days stored) | `marketdata.views.run_update(auto=False, index=…, _days_override=120)` |

No new endpoints, tasks, models, or management commands were created.

---

## 4. Validation

### 4.1 Duplicate detection (SQL)

| Model | Duplicate key | Duplicate groups |
|---|---|---|
| `HistoricalOptionSnapshot` | `(date, index, expiry, strike, option_type)` — also enforced as `unique_together` | 0 |
| `OrderFlowBar` | `(timestamp, index, expiry, instrument_key, strike, side)` | 0 |
| `OISnapshot` | `(timestamp, index, expiry, instrument_key, strike)` | 0 |
| `MarketRecord` intraday | `(index, interval, date, hour)` | 0 |
| `MarketRecord` daily | `(index, date)` on `interval='1d'` | 0 |

> Note: an initial per-day duplicate report on `(index, interval, date)` flagged ~536 groups for intraday rows — that was an **artifact of the check key** (intraday rows share the same calendar `date` but differ by `hour`). Using the true composite key `(index, interval, date, hour)` there are **zero** duplicates.

### 4.2 Timezone & cadence

- Tape rows (`OrderFlowBar`, `OISnapshot`): UTC-aware; capture session spans consistent with NSE F&O session (09:15–15:30 IST = 03:45–10:00 UTC).
- mbie `HistoricalMarketState` cadence on a full session day: **376 snapshots, median gap 60s, max gap 61s** (i.e., the 60-second realtime sweeper is running end-to-end as designed; `CaptureSession` markers confirm ~305–358 observed of 375 expected minutes).
- `HistoricalMarketState.state_json` schema keys observed: `identity, price, market_structure, vwap_profile, options, orderflow, traps, institutional, signal_context, data_quality` — matches expectations, and each `price/options` block carries `instrument_key` + `expiry` (contract identity fix from the Sep-18 traps work carries through).

### 4.3 Provenance

- BHAV rows: official NSE archive (`nsearchives.nindia.com` FO BhavCopy). Idempotency verified: re-running the daily store for an already-present date **skips** (`already in DB`); 404s only on genuine market holidays (e.g., 2026-09-14, 2026-05-28).
- MarketRecord: yfinance (documented source for `run_update`).
- traps tape/mbie: `REAL_LIVE` provenance; live capture only (no backfill written into tape tables).
- The 2026-09-17 tape rows pre-date the contract-identity (expiry/instrument_key) capture fix and carry NULLs on those columns — flagged as a known legacy-format caveat, not corruption.

### 4.4 Tests

- `manage.py check` → **no issues**.
- Targeted test run (all pass): `test_backtest_leak_guard.py` (5) · `test_traps_contract_identity.py` · `test_historical_data_collection_enablement.py` → **18 passed**.
- Related forensic/mbie/institutional groups → **159 passed** (including `test_mbie_market_state`, `test_forensic_collection_fixes`, `test_cai_data_collection_foundation`).
- Full suite collection: **1761 tests collectible**; `tests/test_upstox_ws_v3_tick_path.py` fails to collect with `ModuleNotFoundError: No module named 'upstox_client'` — **pre-existing, unrelated to P2** (missing optional dependency, not a P2 change).

### 4.5 End-to-end proof that the gap is closed

```python
run_backtest("NIFTY", days=60)
# index: NIFTY | trades: 46 | data_quality: bhav+BS
# data_source mix: Counter({'bhav': 46})   <- was yfinance+BS before backfill
```

The backtest engine now consumes **real NSE option-chain data** (Tier-1, `bhav+BS`) for the stored window instead of pure synthetic Tier-2.

---

## 5. Governance compliance

- ✅ No new models, no migrations, no schema change (approval gate untouched).
- ✅ No fabricated/synthesized historical rows; BHAV is official NSE archive data.
- ✅ No duplicate historical models created; only existing tables reused.
- ✅ Historical ingestion performed via one-time offline commands; no change to live capture or trading.
- ✅ Backfill skips already-present dates (idempotent) — re-running is safe.

---

## 6. Residual gaps / intentional non-actions (things we explicitly did NOT do)

1. **SENSEX BHAV chain absent** — SENSEX F&O data lives on BSE; NSE BHAV cannot supply it. Backtest for SENSEX continues on the documented Tier-2 yfinance+BS path. Adding a BSE bhavcopy loader is a future, separately-approved change (out of "minimum" scope).
2. **BHAV window = 90 trading days (May 18 → Sep 18 2026).** The archive is available further back; extending beyond 90d is `backfill_bhav --days N` — deliberately left at 90 days to match the standard 90-day backtest window and keep the first backfill bounded.
3. **Intraday `MarketRecord` depth** is limited to yfinance's recent window (~4-6 trading days per index for 5m/2m/30m). This is unchanged by design — the *authoritative* intraday history for day-reconstruction is the traps tape + mbie states (which are being captured daily going forward, not backfilled).
4. **`MarketSnapshot` (legacy 20-min model) remains empty** — superseded by `OISnapshot` + `HistoricalMarketState`. Not populated to avoid duplicating existing richer captures.
5. **`VIXIndicator` (indicator table) still empty** — VIX history is already carried on `MarketRecord.vix` (NIFTY 3,660/3,684 rows; SENSEX/BANKNIFTY populated by the sync). Populating the indicator table would duplicate already-stored data; not done.
6. **`LiveAIObservation` model** (uncommitted WIP found during P2) has **no migration and no DB table** and is unreferenced elsewhere. P2 fixed a pre-existing import-time `NameError` in this model's `default=` (helper `_new_request_id` resolved) so `manage.py` commands can run, but did **not** migrate or wire the model. Flagged for a future decision — do not enable blindly.
7. **2026-09-17 tape rows** lack `expiry`/`instrument_key` (pre contract-identity fix). Recognised legacy rows; back-dating them would be fabrication — left as-is, documented.

---

## 7. Re-running & operations

```bash
# Extend BHAV history (idempotent; skips dates already stored)
.venv/bin/python manage.py backfill_bhav --days 180

# Refresh SENSEX/BANKNIFTY (or NIFTY) daily OHLCV + VIX offline
.venv/bin/python manage.py shell -c "from marketdata.views import run_update; print(run_update(auto=False, index='SENSEX', _days_override=120))"

# Weekly BHAV refresh already scheduled: marketdata.tasks.download_nse_bhav (4:30 PM Mon-Fri, Celery beat)
# Weekly backtest refresh: marketdata.tasks.run_all_backtests (Sunday 6 AM)
```

---

## 8. Conclusion

The historical-data foundation previously flagged as PARTIAL/EMPTY is now in place with **only real data**:

- Option-chain history (OI + close) for the last 90 trading days across NIFTY/BANKNIFTY — `HistoricalOptionSnapshot`.
- Daily OHLCV + VIX for all three tracked indices — `MarketRecord`.
- 60-second realtime state sweeps + orderflow/tape capture running and recorded with contract identity — `HistoricalMarketState`, `OrderFlowBar`, `OISnapshot`, `CaptureSession`.

Phase 2 deliverables complete. **Stopping after Phase 2 per the combined plan — awaiting go-ahead for Phase 3 (day reconstruction).**