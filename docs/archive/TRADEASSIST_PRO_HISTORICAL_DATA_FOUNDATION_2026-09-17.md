# TradeAssist Pro — Historical Market Data Foundation
**Data-Collection Enablement + Research Dataset Hardening Audit**

- **Date**: 2026-09-17
- **Scope**: Build a trustworthy historical intraday research dataset (price/volume, option-chain LTP/OI/bid-ask/IV, order-flow/CVD, exact contract identity, provenance/freshness/completeness) so questions like "does liquidity-sweep behaviour predict anything?" can be answered honestly.
- **NOT in scope**: SLI implementation, strategy/execution changes, CE-PE/threshold/formula/slot changes, historical fabrication, SQLite repair.
- **Method**: read-only source + DB inspection. Zero broker, zero AI, zero DB-write, zero git mutation.

---

## 1. Executive Summary

TradeAssist Pro has a functional, guarded realtime tape-capture pipeline (upstream option-chain cache → `OrderFlowBar` + `OISnapshot` rows tagged `REAL_LIVE`, with synthetic-source rejection, 180 s producer-freshness ceiling, and same-minute bucket dedup), plus a 45-day retention policy. Both defects the task authorised to fix — the OISnapshot LTP field contract (Phase 6) and the CaptureSession timezone/375-minute coverage math (Phase 8/9) — are **already present as uncommitted WIP** from the 2026-09-17 forensic-remediation task, and the **20 forensic regression tests pass**.

However, the historical research dataset is **not yet trustworthy for multi-session analysis**:

- All 74,410 captured tape rows lack contract identity (`expiry` NULL, `instrument_key` blank) even though the upstream cache now carries both.
- All 32,658 `OISnapshot` rows have `call_ltp = put_ltp = 0` (captured before the WIP fix with no restart).
- All intraday `MarketRecord` volume (2,676 rows across 1h/30m/5m/2m) is NULL — the producer discards it.
- Tape history exists for **one session only** (2026-09-17).
- `HistoricalOptionSnapshot` covers one date; SENSEX can never appear (not in NSE F&O BHAV).
- Capture completeness today: 357–358 of 375 minutes (PARTIAL for all 3 indices).

**Status: DATA_COLLECTION_FOUNDATION_IN_PROGRESS · SLI_READINESS NOT_READY.**

---

## 2. Discovery: Data Paths

### 2.1 Realtime option-chain cache (canonical fallback on which tape capture depends)
`optionchain/data_cache.py` — in-process dict (L1) + Redis `optchain:*` (L2, 60 s TTL) with a 3-index round-robin producer thread (Daphne only), watchdog + health heartbeat (`optchain:health`, TTL 90 s). Provider order is health-driven via `optionchain.provider` (`MARKET_DATA_PRIMARY`/`SECONDARY`): Upstox v2 → Angel One → synthetic.

Chain-row contract (`chain_map`, `_refresh_one`), confirmed at `data_cache.py:581-605`:

| Key | Source field | Notes |
|---|---|---|
| `ce` / `pe` | Upstox `call_ltp` / `put_ltp` | **LTP lives at `ce`/`pe`, not `ce_ltp`/`pe_ltp`** |
| `ce_oi` / `pe_oi` | `call_oi` / `put_oi` | |
| `call_vol` / `put_vol` | `call_volume` / `put_volume` | |
| `ce_iv` / `put_iv` | `call_iv` / `put_iv` | |
| `call_bid`/`call_ask`/`put_bid`/`put_ask` | Upstox | |
| `expiry` | WIP: `row.get("expiry")` | added in WIP `upstox.py` |
| `call_instrument_key` / `put_instrument_key` | WIP | added in WIP `upstox.py` |
| `source` | `"upstox" \| "angelone" \| "synthetic"` | capture rejects `synthetic` |

### 2.2 Tape capture consumers
- `traps/cvd_engine.py:capture_orderflow(index)` → `OrderFlowBar`. Guards: synthetic-source rejection (line 67), feed-age ceiling 180 s (`OPTION_TAPE_MAX_FEED_AGE_SECONDS`, line 72), same-minute dedup (line 83), `provenance="REAL_LIVE"`. Persists `volume` (cumulative) + `volume_delta` + `aggression` + `delta` + `is_block` for ATM ± radius strikes.
- `traps/oi_flow.py:take_snapshot(index)` → `OISnapshot`. Guards: synthetic rejection (line 37), feed-age (line 42), same-5-minute-bucket dedup (line 56), `provenance="REAL_LIVE"`. Persists per-strike OI/volume/IV/LTP/bid/ask + `pcr_overall` + `max_pain`.
- Celery beat:
  - `traps-capture-orderflow` — every minute 9:00–15:00 Mon–Fri
  - `traps-snapshot-oi-flow` — every 5 minutes 9:00–15:00 Mon–Fri
  - `traps-record-session-coverage` — 15:40 Mon–Fri
  - `traps-cleanup-old-snapshots` — 01:30 daily (retention 45 d, `RETAIN_OPTION_TAPE_DAYS`)

### 2.3 Session coverage ledger
`traps/session_coverage.py` + `CaptureSession` model. Expected 375 IST minutes (09:15–15:30, half-open). Observed counts **only** rows with non-SYNTHETIC/PLACEHOLDER provenance. `record_session_coverage` upserts the ledger EOD.

### 2.4 MarketRecord (index OHLC/VOLUME + FII/DII history)
- Daily: yfinance `fetch_index_history` / night/fallback synccers write volume (see §5 gap).
- Intraday (1h/30m/5m/2m): written by `fetch_index_history`; **volume dropped** (Phase 4). 5m rows also written by `marketdata/data_fetcher.py` and `strategy/futures_runner.py:631`.

### 2.5 Option history (BHAV)
`marketdata/backtest_engine.py:download_bhav_for_date` → NSE F&O BHAV zip (new `TckrSymb` format + legacy fallback), filters CE/PE for NIFTY/SENSEX/BANKNIFTY, upserts `HistoricalOptionSnapshot`. Celery: `download-nse-bhav-daily` 16:30 weekdays (walks back ≤7 days). Management command `backfill_bhav --days N`.

---

## 3. Data Source Matrix

| Source | Feed | Contract identity | Volume | Bid/Ask | Primary consumer |
|---|---|---|---|---|---|
| Upstox v2 | Real broker | `expiry` + `instrument_key` (WIP) | yes | yes | cache → tape → UI/autotrade |
| Angel One (fallback) | Real broker | absent | partial | partial | cache fallback |
| NSE BHAV | Daily EOD official | expiry, strike, type | OI only | no | `HistoricalOptionSnapshot` / backtest |
| yfinance | Third-party OHLCV/VIX | n/a | yes (daily) | no | `MarketRecord` history, VIX |
| Synthetic (BS) | Model | n/a | fabricated | n/a | cache fallback → **rejected at capture** |

Authoritative realtime route preserved: Upstox WS → tick normalization → Redis live state/PubSub → FastAPI WS → React. Research capture is consumer-of-the-cache, async-idempotent (dedup + freshness guards).

---

## 4. Contract Identity (Phase 2) — PARTIAL

- Model columns: `OISnapshot.expiry`, `OISnapshot.instrument_key`, `OrderFlowBar.expiry`, `OrderFlowBar.instrument_key` exist in the working tree (`traps/models.py`, WIP).
- **Migration gap**: `traps/migrations/0005_oisnapshot_expiry_oisnapshot_instrument_key_and_more.py` is **unapplied** per `showmigrations`, yet the columns are **already present physically** in SQLite (verified via `PRAGMA`) — schema drift from a direct `ALTER TABLE`. Per policy, no migration is applied against the corrupted dev SQLite; this must be coordinated with the PostgreSQL migration WIP.
- **Producers do not populate them**: neither `cvd_engine.capture_orderflow` nor `oi_flow.take_snapshot` writes `expiry`/`instrument_key`, despite the cache now carrying both. Measured: **100 % of 74,410 tape rows have NULL/blank identity**.
- Consequence: level-crossing evidence (T1/SL hit proof) cannot yet be proven same-contract from the capture dataset alone.

---

## 5. Phase 4 — Intraday MarketRecord Volume = NULL (root cause, traced)

Root cause is **producer discards volume**, not a missing yfinance column:

1. `marketdata/views.py:1412-1421` builds intraday `rec` dicts (1h/30m/5m/2m) **without** a `"volume"` key, although yfinance returns `Volume` for these bars.
2. `marketdata/views.py:1680` then forces `volume=r.get("volume") if is_daily else None` — so every non-daily row is written NULL.

Measured: 1d 3,705 rows (volume present; 357 zero from yfinance daily), 1h 107 / 30m 180 / 5m 681 / 2m 1,708 — **all NULL**. No repair/backfill performed (no historical fabrication; update belongs to the future producer change + collection going forward).

---

## 6. Phase 6 — OISnapshot CE/PE LTP Field Contract

- Cache contract supplies LTP at `ce`/`pe`; capture previously read `ce_ltp`/`pe_ltp` (always 0 → stored 0).
- **WIP fix present** (`traps/oi_flow.py:87-88`): `row.get("ce", row.get("ce_ltp", 0))` / `row.get("pe", row.get("pe_ltp", 0))`.
- Regression test `test_oi_capture_preserves_actual_cache_premiums` passes.
- **Stored history remains broken**: 100 % of 32,658 `OISnapshot` rows have `call_ltp=put_ltp=0` (captured by the old code; no restart since). These rows are **not rewritten** (no fabrication/repair).

---

## 7. Phase 8/9 — CaptureSession Timezone + Completeness

- Timezone defect: naive IST wall-clock datetimes were mis-localised with pytz `.replace(tzinfo=IST)` (`session_coverage.py`). **WIP fix**: `IST.localize(tsp)` for naive inputs; true UTC instants convert correctly.
- Window defect: session window was declared 15:31 and the minute matrix ran `range(0, 31)` → **376-minute** denominator. **WIP fix**: half-open 09:15–15:30, 375 minutes; MISSING-gap label now `09:15–15:29`.
- Regression tests `test_coverage_uses_375_real_ist_minutes` (window/denominator) pass.
- Live ledger today (all `PARTIAL`, expected 375): NIFTY 357, BANKNIFTY 357, SENSEX 358 → ~18 missing minutes/session; coverage `record_session_coverage` writes definitive rows at 15:40 EOD.

---

## 8. Phase 12 — BHAV / HistoricalOptionSnapshot Pipeline

- Producer + Celery schedule + `backfill_bhav` command all present and functional (verified code path; new + legacy CSV formats handled).
- **Coverage today**: 2,621 rows, single date 2026-09-16 (NIFTY 1,694, BANKNIFTY 927). **SENSEX can never appear** — SENSEX is a BSE index and is not in the NSE F&O BHAV copy; its PCR/max-pain must come from a BSE provider if ever required.
- Backtest data quality is still `yfinance+BS` (latest run: NIFTY 90d, 72 trades, 43.1 %, 2026-09-17 01:06 UTC) — actual NSE OI history accumulation requires the BHAV producer to run daily (16:30) or a one-off `backfill_bhav --days N`.

---

## 9. Provenance, Freshness, Retention, Clock Discipline (Phases 10/11/17)

- **Provenance** — closed 9-value vocabulary reused as-is: `REAL_LIVE, FRESH_CACHE, STALE_CACHE, HISTORICAL, THEORETICAL, ESTIMATED, SYNTHETIC, PLACEHOLDER, UNKNOWN`. Both tape tables today are 100 % `REAL_LIVE`. Note: `REAL_LIVE` = provider-cache accepted at capture, **not** a broker-tick timestamp verification.
- **Freshness** — producer ceiling `OPTION_TAPE_MAX_FEED_AGE_SECONDS = 180`; L2 Redis stamps (`optchain:*:ts`, TTL 70 s) let out-of-process workers see the same age as Daphne.
- **Retention** — `RETAIN_OPTION_TAPE_DAYS = 45`; nightly 01:30 purge of OI snapshots + bars. Market memory is now 45 days (policy `DATA_RETENTION_POLICY_2026-09-11`), not 3.
- **Clock discipline** — `USE_TZ=True`, `TIME_ZONE=Asia/Kolkata`; persisted instants are UTC (`+00:00` verified in DB); IST display via `pytz.timezone("Asia/Kolkata")`. Cache feeds write `observed_at` UTC ISO for quote provenance.

---

## 10. Duplicate Protection & Data Quality (Phase 19)

- Dedup: same-minute guard for `OrderFlowBar`, same-5-min-bucket guard for `OISnapshot`; a redelivered beat run cannot double-write. Verified rows are single-capture per bucket.
- Quality summary (read-only measurements):

| Dataset | Fed by | Amazing | Broken / missing |
|---|---|---|---|
| OrderFlowBar (41,752) | cache | volume 100 % non-zero, provenance clean | identity 0 % |
| OISnapshot (32,658) | cache | provenance clean | LTP 100 % zero (old code), identity 0 % |
| CaptureSession (3) | ledger | UTC timestamps correct | all PARTIAL (missing ~18 min) |
| MarketRecord intraday (2,676) | yfinance | OHLC present | volume 100 % NULL |
| HistoricalOptionSnapshot (2,621) | NSE BHAV | 1 full date | 1 date only; no SENSEX |

- No uniqueness on tape tables beyond dedup-at-write (documented); no fabrication anywhere (synthetic rejected at capture).

---

## 11. Infrastructure (Phase 25)

- Default DB: SQLite (`db.sqlite3`), **not PostgreSQL**. `psql`/`pg_isready` absent → PostgreSQL validation unavailable.
- Django cache: `django_redis` → `redis://localhost:6379/2`, key prefix `ta`, zlib, tolerates Redis down (`IGNORE_EXCEPTIONS=True`).
- **Phase 25 = BLOCKED_INFRASTRUCTURE.** No production DB migrations were run; the WIP `traps/0005` migration must be reconciled on PostgreSQL (its columns already exist physically in SQLite via drift).

---

## 12. Safety Verification

- REAL_BROKER_CALLS: 0 · AI_CALLS: 0 (no network to providers/models; source + DB inspection only).
- No SQLite repair/rewrite; no migration run; no `DATABASE_URL` change; no strategy/CE-PE/execution/SL/T1/T2/quantity/expiry/strike change; no SLI implementation.
- Git: prior WIP (incl. forensic-remediation fixes) left exactly as found — no reset/stage/commit/clean.

---

## 13. What Data-Collection Enablement Still Needs (NOT implemented — report-only per direction)

1. Populate `expiry` + `instrument_key` in `cvd_engine.capture_orderflow` and `oi_flow.take_snapshot` (cache already supplies them) → contract identity on every tape row.
2. Persist yfinance intraday `Volume` in `MarketRecord` (add key at `views.py:1412` and drop the `is_daily` guard at `views.py:1680`).
3. Reconcile `traps/0005` migration on PostgreSQL (not SQLite) — closes the schema-drift gap.
4. Let the BHAV producer run daily (16:30) and/or `backfill_bhav` so Tier-1 (real OI) history accumulates.
5. Apply the OISnapshot LTP fix to a **restarted** producer so future captures store real premiums (history stays as-found).

---

## Final Status

```
STATUS: DATA_COLLECTION_FOUNDATION_IN_PROGRESS
DATA_COLLECTION: FUNCTIONAL_SINGLE_SESSION (guards+dedup+retention verified; identity unpopulated)
POSTGRESQL: BLOCKED_INFRASTRUCTURE (default engine sqlite3; no psql/pg_isready)
HISTORICAL_DATA: INSUFFICIENT (tape = 2026-09-17 only; BHAV = 2026-09-16 only)
INTRADAY_DATA: PARTIAL (OHLC ok; volume NULL on all 2,676 intraday MarketRecord rows)
OPTION_HISTORY: PARTIAL (2,621 BHAV rows, 1 date; no SENSEX)
ORDERFLOW_HISTORY: PARTIAL (41,752 bars, 1 session, identity 0%)
CONTRACT_IDENTITY: PARTIAL (columns exist; producers do not populate; migration 0005 unapplied + schema drift)
PROVENANCE: CLEAN (100% REAL_LIVE on both tape tables)
TIMESTAMP_QUALITY: FIXED_IN_WIP (UTC correct; localize() not replace(); 375-min half-open window)
CAPTURE_COMPLETENESS: 357-358/375 min (PARTIAL) — ledger + 375-math fixed in WIP
DUPLICATE_PROTECTION: PRESENT (same-minute/same-bucket dedup + freshness ceiling 180 s)
REAL_BROKER_CALLS: 0
AI_CALLS: 0
STRATEGY_CHANGED: NO
EXECUTION_CHANGED: NO
SLI_IMPLEMENTED: NO
SQLITE_REPAIRED: NO
PRODUCTION_DB_CHANGED: NO
GIT_STAGED: NO
GIT_COMMITTED: NO
TESTS: 20/20 PASSED (tests/test_forensic_collection_fixes.py; + traps/tests.py coverage exists)
FULL_SUITE: NOT_RUN (targeted regression suite only, this session)
FILES_CHANGED: 1 (this report; no app code touched this session)
FILES_UNCHANGED: oi_flow.py, session_coverage.py, cvd_engine.py, upstox.py, data_cache.py,
                 traps/models.py (pre-existing uncommitted WIP preserved verbatim)
BLOCKERS: PostgreSQL absent (Phase 25 blocked); tape dataset single-session; identity producers incomplete
NEEDS_DECISION: (1) authorise producer identity+volume enablement; (2) BHAV backfill run;
                (3) traps/0005 reconciliation on PG; (4) whether to restart tape producer with WIP fix active
SLI_READINESS: NOT_READY (no measurable multi-session intraday dataset yet)
NEXT_PHASE: With direction, implement capture-time expiry/instrument_key + intraday volume persistence,
            verify on next live session, then re-run SLI feasibility against multi-session data
```

> STOP — waiting for direction per report-only instruction. No further autonomous changes.