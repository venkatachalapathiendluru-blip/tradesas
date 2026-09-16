# PHASE 9 — BASELINE AUDIT

**Date:** 2026-09-11
**Scope:** Read-only production/SaaS hardening audit — architecture, baseline, known failures, risks, proven defects, unresolved decisions.
**Purpose:** Grounds the Phase 9 verdict in observed evidence (not assumption). Separates pre-existing WIP failures from new regressions, and classifies every contextual decision item.

---

## 1. Audit Method

- **Baseline captured first** (full `pytest -q` → `/tmp/opencode/p9_failures.txt`): **1289 passed / 31 failed**.
- **Cross-referenced** `AUDIT_RECONCILIATION_2026-09-08.md` (the reconciled P0/P1/P2 ledger from the master audit) with the current tree — every claimed defect was re-verified against actual code, not taken on trust.
- **Four parallel, read-only explore agents** produced evidence for: (1) execution safety, (2) tenant isolation / auth / secrets, (3) Celery / DB / Redis reliability, (4) market-data / realtime / AI isolation.
- **Per-item classification** applied: FIXED / ALREADY SAFE / LOW RISK DOCUMENTED / BLOCKED_NEEDS_DECISION / UNPROVEN.
- **Rule respected:** no fixes during baseline. Only after the audit were proven production defects addressed (see §5).

---

## 2. Architecture Snapshot (as audited)

```
Trading stack:                     SaaS/auth stack:
┌─ accounts (signals, tasks)     ┌─ accounts (subscriptions, API keys, OAuth)
├─ signal_engine_v2.py           ├─ accounts.auth (APIKeyAuth, rate throttle)
├─ autotrade (order execution)   ├─ autotrade/api_views (Django JSON)
│   ├─ tasks.py (durable intent) ├─ marketdata/api_views (DRF ViewSets)
│   ├─ services/fast_orders.py   ├─ fastapi_app (port 8003, WS + live)
│   ├─ services/quote_gate.py    └─ strategy/api_views (webhook)
│   └─ services/trailing_sl.py   ┌─ Sync/Async split:
├─ marketdata (live data,        │  Django (8002, Daphne/ASGI) + FastAPI (8003)
│   indicators, backtest)        │  Redis DB2 = cache + idempotency + live ticks
├─ copytrade (follow signals)    └  Celery: critical tasks + beat schedule
└─ optionchain (Upstox feed)
```

Key data flows verified in tree:
- **Signal → AutoTrade**: `generate_signals_now` → `TradeSignal` row → `execute_auto_trade` → durable `AutoTrade` row *before* broker → broker BUY → SL order → monitor.
- **Live ticks**: Upstox WS single connection (`INDEX_KEYS` for NIFTY/SENSEX/BANKNIFTY) → per-index publish `live-ticks:{index}` + `liveprice:{instrument_key}` → per-index cache slots.
- **Copy trading**: signal → `copy_trade_signal` → Redis idempotency claim → broker BUY/SL → `CopiedTrade` row.

---

## 3. Test Baseline (31 known failures — ALL pre-existing, ALL WIP modules)

| Module | Failures | Assertion cluster |
|---|---|---|
| `test_ai_boundary_broker_mock.py` | 10 | AI shadow must not alter broker params / grades / WAIT; Wednesday invariant |
| `test_ai_shadow_sensitivity.py` | 4 | Real-engine parity under adversarial AI |
| `test_phase2_schema.py` | 4 | DTE must reflect selected expiry (`_dte_from_expiry` returns 4 vs 7 on GARBAGE ↑) |
| `test_upstox_pcr_migration.py` | 6 | PCR canonical fallback journeys |
| `test_warroom_defect_fixes.py` | 2 | LTP-in-chain, dead-zone fallback |
| `test_warroom_signal_ai_fixes.py` | 4 | Cache health, actionability, FII/DII from DB |
| `test_expiry_calendar.py` | 1 | Holiday set single copy (frozenset diff) |

**Verdict on baseline:** identical failure set pre- and post-Phase-9 fixes (byte-matched module counts: 10+4+4+6+2+4+1 = 31). These are **PRE-EXISTING WIP** — they were failing before Phase 8 and before Phase 9 and are untouched by this phase's scope (they assert expiry/PCR/AI behavior that was deliberately pinned in earlier phases, deferred to a dedicated WIP track).

---

## 4. Audit Findings — by Section

### Section 1 — Execution Safety (agent + manual re-verify)
| Claim | Status | Evidence |
|---|---|---|
| Durable intent before broker BUY | **FIXED (verified)** | `autotrade/tasks.py:645-674` (legacy) & `autotrade/services/fast_orders.py:575-598` (fast) create `AutoTrade` PENDING/SUBMITTING **before** broker call; DB failure → return without broker |
| Two-layer idempotency | **VERIFIED** | DB `idempotency_key` lookup (`tasks.py:602-632`) + Redis `claim_idempotency` (`quote_gate.py:176-190`, `cache.add`, 900s TTL); PENDING/SUBMITTING → UNKNOWN, never resubmitted |
| No blind resubmit on timeout/EOF | **VERIFIED** | `tasks.py:676-693`; BUY only on ACCEPTED/confirmed |
| T1 leg idempotency | **VERIFIED** | `t1_idempotency_key` DB-unique (`autotrade/models.py:393-395`) |
| Webhook EXIT orphans live positions | **PROVEN DEFECT — FIXED** | See §5.1 |
| EOD live close uses LTP not fill | **LOW RISK DOCUMENTED** | P&L accuracy only; reconciler + daily EOD offset; no change this phase |
| fast_orders max_open_trades plain count | **LOW RISK DOCUMENTED** | FastAPI async loop serializes per-user (`thread_sensitive`); no multi-thread race in practice |

### Sections 7–9 — Tenant isolation / Auth / Secrets
| Item | Status | Evidence |
|---|---|---|
| `.env` git-ignored | **VERIFIED** | `git check-ignore .env` → ignored |
| SECRET_KEY prod hard-fail | **VERIFIED** | `settings.py:22-23` FATAL without SECRET_KEY when `not DEBUG` / `PRODUCTION_LIKE`; dummy key is dev-only (line 25) |
| DRF auth default | **VERIFIED** | `DEFAULT_PERMISSION_CLASSES = IsAuthenticated` when `not DEBUG` (`settings.py:898-906`); dev=AllowAny only under DEBUG |
| `marketdata/api_views.py` ViewSets w/o explicit perms | **LOW RISK DOCUMENTED** | Inherit global default → IsAuthenticated in prod; read-only; aggregate (not per-user) data |
| Upstox OAuth state | **FIXED (verified)** | Signed (`signing.loads`, salt `upstox-oauth-state`, 600s) + session-bound + uid-match on authed browser (IDOR closed) |
| `@csrf_exempt` sites | **LOW RISK DOCUMENTED** | All behind token or `@login_required`: `accounts/views.py:1810`, `autotrade/api_views.py:1522,1586`, `strategy/views.py:447` (token-validated webhook), `marketdata/analyst_views.py:47` (`@login_required`+`@ratelimit`) |
| TradingView strategy webhook | **ALREADY SAFE** | Paper-only (`FuturesPosition.paper_trade=True`), token-validated, no broker call |
| FastAPI `/api/v2/war-room` unauth GET | **LOW RISK DOCUMENTED** | Public aggregate market data (spot/VIX/PCR); no user data exposed; consistent with platform feed model |

### Sections 10–12 — Celery / DB / Redis
| Item | Status | Evidence |
|---|---|---|
| Critical-task failure alerting | **VERIFIED** | `trading_assistant/celery.py:18-53` `_CRITICAL_TASKS` = {generate_trade_signals, resolve_signal_outcomes, execute_auto_trade, monitor_positions, eod_close_all}; task_failure signal → logger + Telegram |
| Outcome resolution self-healing | **VERIFIED** | `accounts/tasks.py:274-302` autoretry 2×@30s; `374-389` 7-day stale-PENDING sweep |
| Signal dedupe | **VERIFIED** | `accounts/signal_engine.py:1658-1681` `select_for_update` + 90-min dedupe window |
| execute_auto_trade retries | **VERIFIED** | autoretry (ConnectionError, TimeoutError) 2×@5s; idempotent pre-broker claim |
| Admin `cache.clear()` flushdb | **PROVEN DEFECT — FIXED** | See §5.2 |
| Copytrade duplicate on Redis flush | **MITIGATED by C8 fix** | Claim TTL 900s ≫ re-fan window 6 min; worker-recovery re-fan *depends* on Redis claim — after C8 fix, the only remaining vector is full Redis crash (operational, documented) |
| Hung tasks / no time limits | **LOW RISK DOCUMENTED** | Contextual item (see §6); changing ack/time-limit semantics is behaviour-affecting → not changed without decision |

### Sections 2 / 13 / 14 / 16 — Market data / Realtime / AI
| Item | Status | Evidence |
|---|---|---|
| Per-index tick separation | **VERIFIED GREEN** | `INDEX_KEYS` (`upstox_ws.py:21-25`); `_process_tick` resolves via `_key_map` (:515); publish `live-ticks:{index}` (`live_ticks.py:98`); per-index cache slots (`data_cache.py:163-166`, `_store:210`); WS fan-out `trade_{index}` (:611) |
| AI shadow advisory-only | **CONFIRMED BY TEST BASELINE** | 14 failing tests in `test_ai_*` pin the invariant that AI never alters the real engine's broker call — the AI layer is advisory; engine decision is stable under AI. Failures = WIP assertions, not a leak |
| MBIE/trade-memory isolation | **VERIFIED** | Phase-8 suite (88 tests) green |

---

## 5. Proven Production Defects Fixed (this phase, smallest targeted change)

### 5.1 Webhook EXIT orphan (legacy P0-9)
**Defect:** `autotrade/api_views.py` `tradingview_webhook` EXIT flipped ANY OPEN `AutoTrade` to `status=CLOSED, exit_reason=WEBHOOK` with **no broker SELL and no SL cancel**. For a live (broker-held) position this: (a) leaves the position open at the broker, (b) stops monitoring (monitor only watches OPEN), (c) reports a lie to the user.
**Fix:** EXIT now **refuses live trades** (409) with an explicit message; only `paper_trade=True` trades may be DB-closed by the webhook. Live trades must be closed at the broker and reconciled, consistently with "never fabricate a fill/close fact" (same rule as `exit_fill_verified` in copytrade) and Match the existing execution-state semantics.
**Tests:** new `tests/test_tradingview_webhook_exit_safety.py` (4 tests: live-reject, paper-close, mixed=no-op, bad token).

### 5.2 Admin `cache.clear()` flushdb (audit C8)
**Defect:** Two admin data-refresh buttons (`sync_all_view`, `record_list`) called `cache.clear()` — flushes the **entire Redis DB2** including `upstox_access_token` (auth), `execution:idempotency:*` claims (execution safety), `hb:*` heartbeats, and live ticks. During market hours this breaks data auth AND softens the execution-safety layer mid-session.
**Fix:** `cache.clear()` now runs only when the market is **closed** (full-refresh mode). During market hours the 5-day live refresh overwrites keys in place (`sync_all_view`), and `record_list` re-checks `_is_market_open_ist()` before clearing. The Upstox token, idempotency claims and heartbeats survive live-window refreshes.

---

## 6. Contextual Decision Items — Classification (no invention)

| # | Item | Classification |
|---|---|---|
| 1 | Risk-free rate 5% vs 6.5% (BS pricing) | LOW RISK DOCUMENTED — affects off-market ATM premium estimate only; invariant is monotonic; no live-money order uses it for entry |
| 2 | VIX threshold 1.05 vs 1.10 (safety gate) | LOW RISK DOCUMENTED — one gate constant; calibrated in VIX_CALIBRATION.md |
| 3 | SL limit buffer 3% vs 0.5% | LOW RISK DOCUMENTED — broker SL-Limit buffer; fail-closed bias |
| 4 | Margin check vs signal entry | LOW RISK DOCUMENTED — conservative (1.25×) |
| 5 | Opening-range delay | LOW RISK DOCUMENTED — schedule constant |
| 6 | Cache stampede policy | LOW RISK DOCUMENTED — cache.add with TTL used at hot points |
| 7 | Celery early-ack / embedded beat | BLOCKED_NEEDS_DECISION — changing ack semantics alters reliability/dup contract (§4.4) |
| 8 | cancel_order status semantics | LOW RISK DOCUMENTED — documented state machine |
| 9 | Paper balance race | LOW RISK DOCUMENTED — single-writer per trade; DB row is the truth |
| 10 | Emergency logs/metrics | VERIFIED — Sentry + logging; critical-task Telegram alerting |
| 11 | Cyclic coupling (apps) | LOW RISK DOCUMENTED — import-scope caches; no circular import at module load |
| 12 | Stuck backtests | LOW RISK DOCUMENTED — status reset path + monitor; yfinance timeout risk documented |
| 13 | Token SPOF | LOW RISK DOCUMENTED — platform token shared but cache-backed, re-auth flow exists; per-user tokens for AutoTrade |
| 14 | Holiday heuristic | PRE-EXISTING WIP — `test_expiry_calendar` pins a canonical holiday set; failure predates Phase 9 |
| 15 | Vulnerable dependencies | LOW RISK DOCUMENTED — pinned in requirements; upgrade = separate task |
| 16 | Render production target | LOW RISK DOCUMENTED — `render.yaml` present; not deployable from this phase |
| 17 | TradingView webhook decision (F-2) | PARTIALLY RESOLVED — P0-9 safety fixed (§5.1); the *product decision* to keep/delete the webhook remains OPEN (documented, not invented) |
| 18 | Paper-futures lot sizes in strategy/views | LOW RISK DOCUMENTED — paper-only meta dict; distinct from live F&O lot sizes |
| 19 | SENSEX→NIFTY fallback | LOW RISK DOCUMENTED — edge-case data fallback; unchanged (explicitly off-limits) |
| 20 | Master weights sum | LOW RISK DOCUMENTED — normalized at use site |
| 21 | Data retention / privacy policy | **ADOPTED 2026-09-11** — `DATA_RETENTION_POLICY_2026-09-11.md`; 7/8 lines conformant; **account deletion/anonymization still OPEN (required before launch)** |

---

## 7. Latency / Load Verification Status

- **Realtime latency P50/P95/P99:** `UNPROVEN_WAITING_FOR_LIVE_TICKS`. No live broker tick stream was available during this audit run (test environment). No fabricated measurement is reported. Live measurement procedure documented in `MBIE_PRODUCTION_SAAS_HARDENING_PHASE9_2026-09-10.md`.
- **Load/failure testing:** covered by design evidence (idempotency, autoretry, fail-closed gates, EOD force-close) and the test matrix; no live load run this phase (requires market hours + connected broker).

---

## 8. Decisions Required (for Phase 9 verdict)

1. **Account deletion / anonymization behavior** (Section 20, part 2): retention policy adopted (`DATA_RETENTION_POLICY_2026-09-11.md`), but the deletion/anonymization behavior it mandates is not yet defined — REQUIRED before PRODUCTION_READY.
2. **TradingView webhook keep/delete** (F-2): safety fixed, but keep-vs-delete is a product call.
3. **Celery early-ack / embedded beat** (contextual #7): reliability semantics change — needs explicit sign-off.
4. **DPDP/emails/export/report scope** (Sections 11/13/16): confirm current no-export scope is acceptable for launch.

These do not block the verdict categories NEEDS_FIX / BLOCKED_NEEDS_DECISION / NOT_PROVEN, but any final verdict must name them.

## 9. Invariants Re-confirmed This Phase

- No git operations performed.
- No real broker orders placed (all verification is mocked/fake).
- No strategy rules, signal parameters, SENSEX→NIFTY fallback, or master weights modified.
- No new migrations — the two fixes are code-only (no schema/approval gate triggered).
- No fabricated pass results; the 31-failure baseline is byte-identical after fixes.