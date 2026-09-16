# TRADEASSIST PRO — CAI DATA-COLLECTION FOUNDATION

**Date:** 2026-09-16 · **Status:** `DATA_COLLECTION_FOUNDATION_COMPLETE`
**Scope:** One-line verdict expected by the mission. No CAI/detector/state-machine/scoring/signal/trading logic was implemented. No broker calls, no orders, no synthetic rows, no Git mutation.

## Verdict

> **DATA_COLLECTION_FOUNDATION_COMPLETE**

The historical 1-minute option tape (NIFTY + SENSEX) is now captured under guarantees that make the data suitable as a research corpus: every written tape row is tagged with a closed-set provenance value, synthetic/duplicate/stale writes are prevented at both capture entry points, retention is settings-driven instead of a hardcoded 3-day purge, and a session-coverage ledger records expected-vs-observed tape minutes per (index, session-date) so silent capture holes are detectable after every close.

## What Was Changed

| File | Change |
|---|---|
| `trading_assistant/settings.py` | Added `RETAIN_OPTION_TAPE_DAYS=45`, `OPTION_TAPE_MAX_FEED_AGE_SECONDS=180`; added `traps-record-session-coverage` beat (15:40 Mon–Fri) |
| `traps/models.py` | `provenance` CharField (9-value vocabulary, default `UNKNOWN`) on `OISnapshot` + `OrderFlowBar`; new `CaptureSession` ledger model with `uniq_capture_session_index_date` |
| `traps/cvd_engine.py` | Producer-freshness guard (`data_cache.get_age` > ceiling → skip), same-minute dedup, `provenance="REAL_LIVE"` on bars; restored `_empty_cvd()` |
| `traps/oi_flow.py` | Synthetic-chain rejection, freshness guard, 5-min-bucket dedup, `provenance="REAL_LIVE"`; restored `_empty_flow()` |
| `traps/tasks.py` | `_capture_with_retry` (non-DB errors isolated per index, DB blips retried), `_heartbeat` Redis keys `hb:traps:*` (600s TTL), settings-driven cleanup, new `traps.record_session_coverage` EOD task |
| `traps/session_coverage.py` | NEW — expected/observed/missing minutes, completeness %, gap list, `compute_coverage` / `upsert_coverage` / `coverage_report` |
| `traps/admin.py` | NEW — registers OISnapshot, OrderFlowBar, TrapSignal, SmartMoneyLevel, CaptureSession |
| `traps/migrations/0004_capturesession_oisnapshot_provenance_and_more.py` | Applied via `manage.py migrate traps` |

## Data Guarantees Now Enforced

1. **No synthetic data in history** — both capture paths reject chains with `source == "synthetic"` (CVD engine already had the guard; OI snapshots now too).
2. **No duplicate writes** — same-minute dedup for OrderFlowBars, 5-minute-bucket dedup for OI snapshots.
3. **No stale/absent feed** — captures skip when the selected-index cache age exceeds `OPTION_TAPE_MAX_FEED_AGE_SECONDS` (180s).
4. **Provenance on every row** — capture writes `REAL_LIVE`; closed vocabulary; backward compatible (existing rows `UNKNOWN`).
5. **Retention is configurable** — nightly purge honors `RETAIN_OPTION_TAPE_DAYS` (45) instead of hardcoded 3 days.
6. **Failure isolation** — a capture error in one index never stops the others; the EOD ledger still records.
7. **Session coverage is auditable** — 15:40 ledger task records expected (375 min) vs observed, with contiguous gap ranges.

## Verification Evidence

- `manage.py check` — **0 issues**. Migration 0004 applied (`rollback plan: [0001,0003,0002]`).
- New suite `tests/test_cai_data_collection_foundation.py` — **16/16 pass** (retention, dedup both paths, synthetic rejection both paths, stale-feed skip, REAL_LIVE provenance, SENSEX independence + task failure isolation, coverage math incl. a 375-min gap grid, non-trading-day = 0, delta = volume_delta·aggression — not the greek, UTC-aware timestamps, closed provenance vocabulary, no broker calls).
- Regression `test_reliability.py test_live_ticks.py test_provider_abstraction.py test_realtime_startup_context.py` — **81/81 pass**.
- Full suite — **1630/1639 pass**. The 9 failures are pre-existing AI-mock tests under untouched files (`test_warroom_signal_ai_fixes.py`, `test_ai_boundary_broker_mock.py`, `test_ai_shadow_sensitivity.py`) that assert exact LLM-mock `conf_pct` values driven by `marketdata/master_signal_engine.py` — outside this mission's files, unrelated to the tape foundation.
- Ledger sanity (backfilled from real observed rows, no fabrication): **2026-09-15** NIFTY 272/375 = 72.5%, SENSEX 271/375 = 72.3%, BANKNIFTY 260/375 = 69.3% (all PARTIAL with computed gap ranges).
- Live infra (2026-09-16 ~09:05 IST): Daphne on :8002 serving; Redis PONG; Celery worker+beat restarted and picking up the new schedule (tasks fired 09:05/09:06); feed fresh (NIFTY cache age ~14s, SENSEX ~10s); 0 rows pre-open is expected (spot=0 / synthetic source before 09:15). Real capture resumes at 09:15 and today's EOD ledger will record at 15:40.

## Not Done (by design)

- **No CAI logic.** The plan doc `TRADEASSIST_PRO_LATE_SESSION_ACCELERATION_INTELLIGENCE_IMPLEMENTATION_PLAN.docx` remains `PLANNED — DO NOT IMPLEMENT YET`.
- **No backfill of historical rows** beyond tagging them (they stay `UNKNOWN`); ledger coverage was computed only from genuinely observed rows.
- **No changes to raw producer APIs** (`optionchain.data_cache`, `optionchain.upstox`, `optionchain/upstox_ws.py`, `fastapi_app` untouched for feed logic).

## Follow-Ups for Future Sessions
- Confirm first real capture session EOD row at 15:40 IST today (`traps.record_session_coverage`).
- Verify `hb:traps:capture_orderflow` / `hb:traps:snapshot_oi_flow` heartbeats during live hours.
- When CAI work begins, treat `provenance != REAL_LIVE` tape rows and `gaps`-marked sessions as cold-spots in any model.