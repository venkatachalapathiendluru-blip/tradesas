# MBIE_TRADE_INTELLIGENCE_PHASE8_2026-09-11.md
# Trade Intelligence / Trade Memory — Phase 8

## 1. Purpose

Phase 8 adds a **deterministic, evidence-grounded trade-memory layer** (`mbie/trade_memory/`)
that records every executed trade (AutoTrade and CopiedTrade) at close time, then serves a
separation of **FACT / EVIDENCE / INTERPRETATION / UNKNOWN** so no summary, review, or
learning output can ever invent data. It rides the three-plane invariants established in
Phases 1–7:

| Plane | Owner | Live traffic | AI? |
|---|---|---|---|
| FAST MARKET-DATA | `optionchain/`, `fastapi_app` price/chain endpoints | per-tick | NO (never entered) |
| INTELLIGENCE | `mbie/trade_memory/` (this phase) | close-time writers + read API | YES (advisory only, via Phase 1 gateway) |
| EXECUTION | `autotrade/`, `copytrade/` task hooks | orders | NO (never entered) |

Guiding rules enforced by code + tests:

1. **Broker-confirmed facts win.** `apply_broker_confirmed_facts` may update P&L/exit fields
   only from confirmed sources; it never overwrites a genuine value with `None`, never
   downgrades a real `True` to `False`, and its whitelist excludes P&L fields entirely.
2. **No fabrication, ever.** Unknowable P&L persists as `NULL` (not `0`); win/loss stays
   `UNKNOWN` when it cannot be determined; the *"direction wrong but net positive"* edge must
   be classified from broker facts only and defaults to `UNKNOWN`.
3. **AI is advisory.** AI-generated review may only annotate INTERPRETATION; it can never
   alter facts (broker-derived) or evidence (spot series, trap association, contexts). On any
   AI/gateway failure the review degrades cleanly with an exact fallback block.
4. **No new signal/formula/execution changes.** No signal thresholds, entry/exit/SL/target,
   lot size, risk, or T1/T2/T3 semantics were modified in this phase.

## 2. Architecture Invariant: How Writers Hook In

Trade memory is **written by execution-side bridges at close time**, never by quote-cache or
per-tick paths. The only entry points are:

- `autotrade/tasks.py` → `_close_trade(...)` — after journaling, imports
  `autotrade.trade_memory_bridge.capture_autotrade(trade)` inside a try/except (fail-soft);
  the T1 partial-exit branch of `_check_trade(...)` records the T1 fill state the same way.
- `copytrade/tasks.py` → `_close_trade(...)` / T1 branch — imports
  `copytrade.trade_memory_bridge.capture_copied_trade(trade)` identically.

Bridges are **fail-soft + idempotent**: a memory failure never raises out of `_close_trade`
(the trade is already closed), and duplicate captures are deduped via the deterministic
source-linked `trade_id` (`source_system + source_trade_pk`) with a UNIQUE constraint.

## 3. Files Delivered

### Backend — `mbie/trade_memory/`
| File | Responsibility |
|---|---|
| `models.py` | `TradeMemory`: sources, trade params, non-synthetic spot base, broker-confirmed facts, residuals/T1 state, timelines, phases 3/9 (retention), `learning_phase1_auto_applied`; `gross_pnl/net_pnl/pnl_pct` are NULL-able (unknowable P&L stays NULL). |
| `services.py` | `create_trade_memory_from_execution` (deterministic `trade_id`, idempotent upsert, non-synthetic spot anchoring), `get_trade_memories_for_user` (tenant-scoped, restricted CPO kwargs), `apply_broker_confirmed_facts` (P&L-never whitelist + no-False-downgrade guard), `delete_trade_memory` (owner-only), retention helpers. |
| `timeline.py` | `build_trade_timeline` (entered/opened → T1 branch snapshot → resize → close) and `build_trade_timeline_summary` (`event_count`/`phase8`/`key_timestamps` contract). |
| `outcomes.py` | `summarize_outcome`: WIN / DIRECTION_WIN_LOSS / LOSS / UNKNOWN from broker facts; unknown stays `UNKNOWN`, direction mismatch alone cannot force a loss. |
| `review.py` | `create_trade_review`: FACT (broker) / EVIDENCE (market + historical + trap + signal) / INTERPRETATION (deterministic rules + MFE/MAE) / UNKNOWN separation; MFE/MAE from genuine-only spot series, clamped ≥ 0, `None` when < 2 observations; trap evidence is association, never causation. |
| `learning.py` | `create_learning_reflections`: deterministic reflections, `auto_applied=False`; journal integration writes an `accounts.TradeJournalEntry` only — never mutates strategy/profile. `TradeMemory.learning_phase1_auto_applied` defaults `False`; the 30-day auto-apply flip is gated behind `PHASE3` (Phase 9). |
| `ai_review.py` | `create_ai_trade_review`: the only AI path, via `mbie.ai.get_gateway` (Phase 1 gateway). Builds factual/limitation context, strict structured-output, success/failure both return clean dicts; never writes to the memory. |

### Wiring
- `fastapi_app/routers/trade_intelligence.py` — synced (non-async) FastAPI endpoints:
  `GET /api/v2/trade-memory/`, `GET /api/v2/trade-memory/{trade_id}/`, `DELETE`, `GET /api/v2/trade-memory/{trade_id}/summary`, `GET .../review?with_ai=&`; all auth via `X-API-Key` → `APIToken` (`require_user`), tenant-scoped (cross-user → 404/empty, never leak).
- `fastapi_app/main.py` — router registration.
- `mbie/apps.py` — `ready()` imports `from . import models` so `TradeMemory` is registered for Django Framework management.
- Executor hooks in `autotrade/tasks.py` + `copytrade/tasks.py` (fail-soft, no per-tick paths).

### Schema
- `mbie/migrations/0003_tradememory.py` — creates `TradeMemory`.
- `mbie/migrations/0004_alter_tradememory_gross_pnl_and_more.py` — `gross_pnl`, `net_pnl`, `pnl_pct` become nullable (`Null=True`, no data rewrite).

## 4. Evidence Hierarchy (authoritative)

Broker-confirmed facts > deterministic trade records > `MarketState` snapshots > historical
context (genuine observations only, never fabricated) > temporal evidence > trap evidence
(association only) > AI interpretation. `UNKNOWN` stays `UNKNOWN` unless a higher tier
resolves it. AI never rewrites facts or evidence.

## 5. Tenant Isolation & API Auth

- Every service query is owner-scoped; cross-user `trade_id` access returns 404 (not empty
  enumeration). API list returns only the caller's memories.
- `X-API-Key` → `APIToken` (token + user lookup, fuzzy-match fetch) via `require_user`;
  no session/CSRF bypass; unauthenticated → 401.
- Bridge dedupe keys include `source_system + source_trade_pk`; tenant isolation is enforced
  at query time by owner FK, not by trust in generated keys.

## 6. Safety & Isolation Guarantees (test-verified)

- `mbie/trade_memory` **never imports** `autotrade`, `copytrade`, broker, upstox, or signal
  modules (AST + identifier scans). `ai_review.py` imports no provider SDK (`openai`,
  `anthropic`, `langchain`, `nvidia`, `providers`).
- Trade-memory hook points exist **only** in `autotrade/tasks.py` and `copytrade/tasks.py`;
  `rg -l trade_memory` across `autotrade/ copytrade/ optionchain/ marketdata/` matches only
  those tasks + the two bridges.
- Bridges import only `mbie` + their own model contracts (no execution-engine leakage).
- No generated text contains entry/strike/SL/target/quantity guidance; `review`/`summary`
  are post-hoc descriptions, never signals.
- AI failures degrade the review block, never raise, never touch the DB record.

## 7. Bugs Found & Fixed During Verification

1. `create_trade_memory_from_execution` omitted the computed `trade_id` from `prepared_data`
   → rows inserted with `trade_id=''` → UNIQUE violations on idempotent retries. Fixed (now
   passed in `prepared_data`).
2. `apply_broker_confirmed_facts` whitelist `_ALLOWED` included P&L fields despite the
   "never touches P&L" contract → removed `exit_value`/`gross_pnl`/`net_pnl`/`pnl_pct`.
3. Boolean downgrade: a later unconfirmed `False` could overwrite a genuine `True` — guarded.
4. Phase 8 router endpoints were `async def` calling the ORM from an async context
   (`SynchronousOnlyOperation`) → converted to sync `def`.
5. MFE/MAE returned negative excursions when the base was already the extreme →
   clamped ≥ 0; `None` when only one genuine observation.
6. Direct-call test footgun: bare `Query(default=…)` objects are truthy/non-strings when
   endpoints are called directly (skipping FastAPI) → explicit `index=""` / `with_ai=False`
   in tests; route behavior unchanged.
7. Synthetic spot states were excluded from MFE/MAE series via `ltp.is_synthetic` /
   `provenance.is_synthetic` — regression-tested.
8. Test-side: `max_favourable_excursion`→`max_favorable_excursion` spelling; Decimal-vs-float
   comparisons (`float(mem.pnl_pct) == 7.69`); `_make_copy_subscription` uses
   `leader=`/`follower=` (no `trader`/`is_active`); two duplicate-memory fixtures now vary
   symbol/timestamp (deterministic `trade_id`); hook tests patch
   `autotrade.trade_memory_bridge.capture_autotrade` (the local-import target), not
   `autotrade.tasks.capture_autotrade`.

## 8. Tests

`tests/test_trade_memory_phase8.py` — **88 tests, all passing**, fully offline (mocked
gateway `_FakeGateway`, DB fixtures, AST scans). Coverage per the file header:
1. deterministic creation + idempotency (worker-retry safe via source-linked IDs)
2. tenant isolation (services + API both 404/empty cross-user)
3. broker-confirmed facts updater (never overwrites genuine facts with None/False)
4. timeline / summary determinism
5. outcome classification (WIN / DIRECTION_WIN_LOSS / LOSS / UNKNOWN; direction-wrong-
   but-net-positive stays UNKNOWN)
6. review separation (FACT / EVIDENCE / INTERPRETATION / UNKNOWN) + genuine-only market &
   historical context, MFE/MAE, trap association-not-causation
7. learning reflections (deterministic, `auto_applied=False`) + journal integration
8. AI trade review through the gateway boundary (fakes only), clean fallback, facts
   untouched
9. FastAPI retrieval API auth (`X-API-Key` → `APIToken`) + tenant scoping
10. execution-side writer bridges fail-soft + idempotent (close hook fires, memory failure
    never breaks close)
11. static AST isolation proofs (no execution/broker imports; hooks only in task modules)
12. field-surface completeness (Phase-8 fields: T1 state, residuals, reconciliation).

Verified after the change:
- `pytest tests/test_trade_memory_phase8.py` → **88 passed**.
- `pytest tests/test_humanized_realtime_ai.py` → **94 passed** (Phase 7, no regression).
- `pytest tests/test_langgraph_orchestration.py` → **71 passed** (Phase 6, no regression).
- `pytest tests/test_copytrade_live_exit_safety.py tests/test_execution_guard.py
  tests/test_unified_signal_engine.py` → **111 passed** (execution-safety / Phase 7 engines,
  no regression).
- Full `pytest -q` → **1289 passed / 31 failed** — the 31-failure baseline is identical to
  the pre-Phase-8 baseline (1201 passed / 31 failed + 88 new tests); **zero regressions**.
- `manage.py check` → no issues.
- `manage.py makemigrations --check --dry-run` → "No changes detected".
- Frontend `tsc -b` → clean (no frontend change in this phase).

## 9. Configuration Map

| Item | Value | Where |
|---|---|---|
| `trade_id` uniqueness | `source_system + source_trade_pk` (UNIQUE) | `models.py` |
| P&L fields | nullable (`NULL`, never invented) | `models.py` / `0004` |
| `_ALLOWED` facts whitelist | no P&L / exit-value; no False-downgrade | `services.py` |
| review section keys | `fact/evidence/interpretation/unknown`; `mfe_mae.max_favorable_excursion` | `review.py` |
| timeline summary keys | `timeline_events` (count) + `key_timestamps` | `timeline.py` |
| AI path | `mbie.ai.get_gateway` (Phase 1), advisory only | `ai_review.py` |
| `learning_phase1_auto_applied` | default `False`; Phase 3 gate | `learning.py` / `models.py` |
| API auth | `X-API-Key` → `APIToken` → `require_user` | `router` |

## 10. Baseline Failure Disclosure (unchanged, pre-existing)

The 31-failing baseline is identical to pre-Phase-8 and belongs to known WIP suites
(e.g. `test_upstox_pcr_migration.py`, `test_warroom_defect_fixes.py`,
`test_warroom_signal_ai_fixes.py`); none involve trade memory. No production API, signal
formula, or execution gate was modified in this phase.

## 11. 16-Item Report

1. **Deterministic creation** — `create_trade_memory_from_execution` builds a stable
   `trade_id` from source + PK; idempotent upsert. ✅
2. **Retry-safety** — worker retries cannot double-insert (UNIQUE on source-linked ID). ✅
3. **Tenant isolation** — services and API owner-scoped; cross-user access 404/none. ✅
4. **Broker facts** — confirmed-facts updater; never overwrites facts with None; P&L fields
   excluded from whitelist. ✅
5. **No-false-downgrade** — genuine `True` can't be rebased by later unconfirmed `False`. ✅
6. **Timeline determinism** — `build_trade_timeline` + summary with stable keys. ✅
7. **Outcome classification** — WIN / DIRECTION_WIN_LOSS / LOSS / UNKNOWN; no invention. ✅
8. **Review separation** — FACT/EVIDENCE/INTERPRETATION/UNKNOWN surfaces are disjoint. ✅
9. **MFE/MAE** — genuine-only spot series, ≥ 0 clamp, None when under-observed. ✅
10. **Trap association** — evidence only, never causation. ✅
11. **Learning** — deterministic reflections, `auto_applied=False`, journal-only write. ✅
12. **AI advisory** — gateway-bound review; success and clean fallback; facts untouched. ✅
13. **API auth + scoping** — `X-API-Key`→`APIToken`, owner-scoped reads/deletes. ✅
14. **Writer bridges** — fail-soft capture on close; break-close failures prevented. ✅
15. **Isolation proofs** — no execution/broker imports; hooks only in task modules. ✅
16. **Schema** — `0003` + `0004` (nullable P&L) applied; `makemigrations --check` clean. ✅

## 12. Verdict

**VERDICT: ✅ COMPLETE — go to Phase 9.**

`tests/test_trade_memory_phase8.py` is fully green (88/88) and the full test matrix shows
**1289 passed / 31 failed** with the identical 31-failure pre-existing baseline — zero
regressions. All evidence-hierarchy, tenant-isolation, fail-soft, and isolation guarantees
are test-verified. Schema is settled (2 migrations, `makemigrations --check` clean) and no
signal/formula/execution semantics were altered. Phase 9 (Production / SaaS Hardening) is
unblocked.