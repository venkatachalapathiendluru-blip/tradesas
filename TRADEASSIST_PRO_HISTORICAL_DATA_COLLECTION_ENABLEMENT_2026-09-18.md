# TRADEASSIST PRO — HISTORICAL DATA COLLECTION ENABLEMENT — 2026-09-18

> **Phase**: Historical-data collection enablement (authorized movement phase, successor to
> `TRADEASSIST_PRO_HISTORICAL_DATA_FOUNDATION_2026-09-17.md`).
> **Scope**: data-collection only. NO SLI enablement, NO strategy/signal/execution/CE-PE/
> threshold/AI changes.
> **Runtime baseline (before/after)**: 2026-09-18 pre-market, market closed (capture window
> 09:15–15:30 IST).

---

## 1. What was delivered

The audited gaps from the foundation report were **enabled at the capture layer** so that all
future tape writes carry exact-contract identity and genuine volume:

| # | Change | File | Status |
|---|---|---|---|
| 1 | Canonical cache → `date` expiry passthrough helper (never fabricated; absent → NULL) | `optionchain/data_cache.py` (`cache_expiry_date`) | ✅ Done |
| 2 | `OrderFlowBar` capture (1-min tape) now persists **expiry** + **per-side instrument_key** (CE → `call_instrument_key`, PE → `put_instrument_key`) | `traps/cvd_engine.py` (`capture_orderflow`) | ✅ Done |
| 3 | `OISnapshot` capture (5-min OI flow) now persists **expiry** + **per-side keys** (`call_instrument_key`/`put_instrument_key`); legacy singular `instrument_key` stays blank (a dual-sided row has no single honest key) | `traps/oi_flow.py` (`take_snapshot`) | ✅ Done (per-side key design completed in working tree) |
| 4 | Intraday `MarketRecord` volume: genuine provider `Volume` preserved; missing/NaN → `NULL` (never derived, never dropped) | `marketdata/views.py` (`fetch_index_history` + `run_update` persistence) | ✅ Done |
| 5 | Deterministic regression tests for 1–4 | `tests/test_historical_data_collection_enablement.py` | ✅ Done (7 new tests) |

### Existing WIP preserved (no rewrite)
- Cache contract WIP (payload identity, chain-map `expiry`/`call_instrument_key`/`put_instrument_key`,
  `observed_at`/`day_open/high/low`, `payload_age` freshness) — untouched.
- `OISnapshot` LTP fix `ce/pe` first, then legacy `ce_ltp/pe_ltp` fallback — untouched.
- 375-minute half-open session window `09:15 ≤ t < 15:30` — untouched.
- Migrations `traps/0005` (expiry + legacy `instrument_key` on OISnapshot/OrderFlowBar) and
  `traps/0006` (per-side `call_instrument_key`/`put_instrument_key` on OISnapshot) — preserved,
  **validated on PostgreSQL** (§4).

### Design decision superseded during the phase
The earlier recorded decision "OISnapshot `instrument_key` = call key (row anchor)" was superseded by
the per-side-key design already present in the working tree (`traps/0006` + model docstring + capture):
each OISnapshot row is dual-sided, so honest identity requires **one key per side**, with the legacy
singular field intentionally unpopulated. This is strictly more correct and is the design the code
now implements.

---

## 2. Before / After — contract identity at capture

### `OrderFlowBar` (every 1-min capture, ~continous tape)
| Field | Before (2026-09-17 tape) | After (code, activated at next restart) |
|---|---|---|
| `expiry` | NULL (all 41,752 rows) | populated from canonical cache row (formats: `%d-%b-%Y`, `%Y-%m-%d`; absent → NULL) |
| `instrument_key` | blank (all rows) | CE → `call_instrument_key`, PE → `put_instrument_key`; absent → blank |

### `OISnapshot` (every 5-min OI flow)
| Field | Before | After |
|---|---|---|
| `expiry` | NULL (all 32,658 rows) | populated from chain row `expiry` |
| `call_instrument_key` / `put_instrument_key` | blank | populated per side |
| `instrument_key` (legacy singular) | blank | stays blank by design (dual-sided row) |

No historical rows were rewritten; the enablement takes effect on **new captures only**.

---

## 3. Before / After — intraday MarketRecord volume

| Subject | Before | After |
|---|---|---|
| Intraday records (1h/30m/5m/2m) | `volume` forced `None` at persistence | genuine provider `Volume` preserved (`int`); missing/NaN → `NULL` |
| Daily records (1d) | int volume preserved | unchanged (`int(row.get("Volume", 0) or 0)`) |
| Provisional live daily candle | no volume | no volume → `NULL` (unchanged) |

The prior baseline "intraday **0 of X** rows had volume" is fixed at the source: from the first
post-restart market-hours sync onward, intraday rows carry real traded volume.

---

## 4. LTP / premium capture correctness (unchanged, re-verified)

`OISnapshot` premium fields continue to store the **actual cache premium** (`ce`/`pe` first,
legacy `ce_ltp`/`pe_ltp` only as fallback), never a value re-derived from OI/IV. Re-verified by
`test_oi_snapshot_stores_actual_cache_premiums_with_identity`. Synthetic chains remain rejected at
write time (`capture_orderflow`/`take_snapshot` return 0 for `source=synthetic`).

---

## 5. Migration reconciliation vs PostgreSQL — VALIDATED ✅

- Validation PostgreSQL in Docker: container `tradeassist-pg-test` (postgres:14), port 5432,
  dedicated DB `tradeassist_validation` (user `tradeassist`, CREATEDB). **Not** the production DB.
- `traps` migrations `0001…0006` all applied `[X]` (incl. `0005` expiry + legacy key,
  `0006` per-side keys).
- Whole project `manage.py migrate --check` (run with `DATABASE_URL` override against the
  validation DB) → **exit 0, no unapplied migrations, no drift**.
- Physical columns confirmed present in `traps_oisnapshot`:
  `expiry`, `instrument_key`, `call_instrument_key`, `put_instrument_key`.
- Production `DATABASE_URL` untouched; SQLite was **not** migrated (its schema already carries the
  columns; the recorded orders are the migration graph only).

---

## 6. BHAV pipeline verification — OPERATIONAL ✅

- Nightly task wired: `download-nse-bhav-daily` (16:30 IST weekdays) → `marketdata.tasks.download_nse_bhav`.
- Ingestion is **idempotent**: `bulk_create(update_conflicts=True)` on
  `(date, index, expiry, strike, option_type)`, both old (`SYMBOL`) and new (`TckrSymb`) NSE formats.
- Verified single-trading-day fetch: `download_bhav_for_date(2026-09-17)` **stored 2,625 official
  NSE F&O rows** → NIFTY 1,698 + BANKNIFTY 927.
- **SENSEX is NOT available from NSE F&O BHAV** (BSE index) and was NOT sourced elsewhere
  (no invented provider). NIFTY/BANKNIFTY official history can now accumulate day-over-day.
- No large historical backfill was run (not auto-authorized); cumulative collection begins 2026-09-17.

---

## 7. Startup path + producer restart verification — DONE ✅

- Startup path confirmed: Daphne = `venv/bin/daphne -b 0.0.0.0 -p 8002`, Celery =
  `python -m celery -A trading_assistant worker -B` (single embedded beat),
  FastAPI = `run_fastapi.py`, Redis port 6379.
- Controlled pre-market restart executed via the project's own `bash start_trading.sh`
  (market closed, the documented safe window; 2 OPEN positions at the time were **paper trades**,
  unaffected).
- Post-restart: Daphne (8002) / FastAPI (8003) / Redis / Celery all healthy, **exactly one
  embedded Celery beat**, new PIDs holding the new code.
- Live-path probe with new code (pre-market, `source=synthetic` in cache): `capture_orderflow`→0,
  `take_snapshot`→0 (synthetic-reject guard active), row counts unchanged (41,752 / 32,658).

---

## 8. Tests

| Suite | Result |
|---|---|
| `test_historical_data_collection_enablement.py` (new, 7 tests) | 7 passed |
| `test_forensic_collection_fixes.py` (20 tests) | 20 passed |
| `test_cai_data_collection_foundation.py` (19 tests) | 19 passed |
| `test_realtime_startup_context.py` | passed |
| `test_optionchain_producer_watchdog.py` | passed |
| `test_reliability.py` | passed |
| **Targeted sweep total** | **113 passed, 0 failed** |

Full-repo suite not executed in this phase (would touch unrelated legacy suites); the targeted
sweep covers every path changed by this phase plus the collection/startup foundations.

---

## 9. Live capture check (Phase 7) — PARTIAL (window-gated)

Pre-market, full live capture with identity cannot yet be exercised (cache is `synthetic` off-hours
and the real Upstox feed only runs 09:15–15:30 IST). The guard behavior was verified live (§7).
Identity capture is covered deterministically by the unit tests against the canonical payload
format. Re-verify the first REAL_LIVE tape at the next market open.

---

## 10. Safety accounting

| Rule | Status |
|---|---|
| `REAL_BROKER_CALLS` | **0** (no order placement/modification/cancel attempted anywhere) |
| `AI_CALLS` | **0** (no LLM/AI invocation) |
| Strategy / signal / entry / SL / T1-T3 / CE-PE / threshold / execution-rule changes | none |
| Historical `MarketRecord` / `OISnapshot` / `OrderFlowBar` rows rewritten | none (counts unchanged; only BHAV **addition** of new official rows for 2026-09-17) |
| SQLite schema migration | none (SQLite untouched; migration graph validated on PG only) |
| Production `DATABASE_URL` | unchanged |
| Git staging / commit / reset / restore / checkout / clean / stash / revert | none |

---

## 11. Remaining gaps (out of scope for this phase)

1. **Off-hours synthetic feed unchanged** — cache still returns a `synthetic` BS chain outside
   market hours; capture correctly rejects it. Optionally: label tape rows with
   `SyntheticRejected` provenance in a future phase (requires an owner decision on provenance
   semantics — genuine guard behavior is already correct).
2. **SENSEX official history** — unavailable from NSE F&O BHAV; no BSE ingestion path exists yet.
3. **Multi-session tape** — `OrderFlowBar`/`OISnapshot` still hold a single 45-day session
   (retention `RETAIN_OPTION_TAPE_DAYS=45` with cleanup). Multi-session accumulation/research is
   **NOT** enabled and would require its own phase (and an owner decision on retention).
4. **Pre-2026-09-18 identity** — historical identity-less rows are untouched (by design, no rewrite).
5. **Live REAL_LIVE identity capture** — to be re-verified at the next market open (§9).

---

## 12. Final status

| Item | Status |
|---|---|
| Phase 0 precheck | ✅ |
| Phase 1 identity at capture | ✅ |
| Phase 2 intraday volume | ✅ |
| Phase 3 PG migration reconciliation | ✅ VALIDATED |
| Phase 4 BHAV pipeline | ✅ OPERATIONAL |
| Phase 5 producer restart | ✅ VERIFIED |
| Phase 6 tests | ✅ 113/113 targeted |
| Phase 7 live capture | ⏳ PARTIAL (window-gated, guards verified) |
| Phase 8 report | ✅ this document |

**SLI readiness: NOT claimed.** Data-collection enablement is complete; any SLI-building research
on the newly identity-bearing multi-session tape is a separate, future phase.