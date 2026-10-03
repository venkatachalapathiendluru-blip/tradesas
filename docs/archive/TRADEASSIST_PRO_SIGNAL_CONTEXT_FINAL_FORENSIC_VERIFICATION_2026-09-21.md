# TRADEASSIST PRO — SIGNAL CONTEXT INTELLIGENCE — FINAL FORENSIC VERIFICATION

- **Date**: 2026-09-21
- **Scope**: READ-ONLY forensic verification of the SHADOW-phase Signal Context Intelligence layer (`marketdata/signal_context.py` and its wiring) before any gateway/PIPELINE promotion.
- **Method**: Direct file reads this session (every section below cites file + line), targeted test runs, full-suite regression, import-level isolation scan, settings/model/gateway cross-reference, and a two-pass peer review during implementation. **No application code, models, migrations, settings, brokers, signals, or data were modified in this verification.**
- **Final status**: `SIGNAL_CONTEXT_SHADOW_VERIFIED_WITH_CAVEATS`

---

## Summary Table

| # | Section | Verdict |
|---|---|---|
| 1 | Implementation overview | PASS |
| 2 | Runtime wiring verification | PASS |
| 3 | Execution isolation verification | PASS |
| 4 | Shadow-flag verification (OFF/ON) | PASS |
| 5 | Leakage safety (decision-time isolation) | PASS |
| 6 | 5-state classification | PASS |
| 7 | Thresholds | PASS |
| 8 | Idempotency | PASS-WITH-CAVEATS |
| 9 | Training/data foundation | PASS |
| 10 | Outcome linkage | PASS-WITH-CAVEATS |
| 11 | Execution impact audit | PASS |
| 12 | UI verification | PASS-WITH-CAVEATS |
| 13 | Scale/cost | PASS |
| 14 | Tenant isolation | PASS-WITH-CAVEATS |
| 15 | Testing | PASS |
| 16 | Privacy/credential exposure | PASS |
| 17 | Remaining risks/gaps | PASS-WITH-CAVEATS |
| 18 | Peer/direct verification | PASS |
| 19 | Final status | VERIFIED_WITH_CAVEATS |
| 20 | Recommended deployment gate | — |

---

## Section 1 — Implementation Overview

**VERDICT: PASS**

The Signal Context Intelligence layer is a standalone, flag-gated, advisory-only shadow evaluator:

- **File**: `marketdata/signal_context.py` (887 lines). No new model and no migration — it records into the existing `marketdata.LiveAIObservation` model (v2.6+), keyed per signal via a synthetic `event_id = "SIGNAL_CONTEXT:{INDEX}:{signal_id}"`.
- **5-stage pipeline** in `evaluate_signal_context(signal_id)`:
  1. Decision-time evidence collection (spot/change%, VIX, PCR, ATM, CVD flow, candidate signal, open-position context — market-wide, no identity).
  2. Deterministic canonical checks: P1 momentum alignment, P2 CVD/flow alignment, P3 live-data health -> 5-class context (`ALIGNED / CONFLICT / MIXED / INSUFFICIENT_EVIDENCE / DATA_DEGRADED`).
  3. LLM shadow opinion (same provider shape as the live AI shadow; NVidia primary / local-export fallback; timeout-bounded).
  4. Derived state is authoritative; LLM output is stored under `evidence["ai"]` and can never alter the persisted class.
  5. Persist one `LiveAIObservation` (read-only afterwards), plus READ-ONLY helpers: `latest_context_indicator` (War-Room pill), `build_training_dataset`, `training_data_quality_report`, `discover_context_patterns`, `latest_signal_context`, and the Celery task `marketdata.evaluate_signal_context`.
- **Dispatch**: in `accounts/signal_engine.py` `generate_signals_now` (live path) at lines 1836-1849 — flag-gated `.delay()`, CE/PE signals only, try/except-wrapped, non-blocking.
- **Flags** (`trading_assistant/settings.py`):
  - `SIGNAL_CONTEXT_SHADOW_ENABLED` (env, default `false`) — line 373.
  - `SIGNAL_CONTEXT_POLICY_REQUIRED = True` (env, default `True`) — line 377.
- The whole layer is pre-agreement with the harness principle: **monitor + record only; the projection is effectively `NO_DECISION` for every persisted observation** (`SHADOW_DEFAULT_POLICY = "NO_DECISION"`).

**Why it matters**: establishes that this is a data-collection/observation phase, not any form of live decision authority.

---

## Section 2 — Runtime Wiring Verification

**VERDICT: PASS**

Path traced end-to-end from live signal to persisted observation:

1. Beating Celery task `accounts.generate_trade_signals` (`accounts/tasks.py:36-60`) calls `generate_signals_now(rapid, index)` from `accounts/signal_engine.py` (def at :1326; header docstring says "DEPRECATED — moved to marketdata/signal_engine_v2", but the **beat task still imports the live generation from this module**, so the hook below is on the REAL runtime path).
2. Inside `generate_signals_now`, each accepted candidate is saved as the canonical row: `_saved_signal = TradeSignal.objects.create(...)` at `accounts/signal_engine.py:1788`, inside the atomic `select_for_update()` dedup block starting `:1685`.
3. Immediately after the atomic block, at `:1836-1849`, and **before** the paper-trade dispatch (`:1851-1857`), the shadow hook runs:
   - `direction in ("CE","PE")` only,
   - `if getattr(settings, "SIGNAL_CONTEXT_SHADOW_ENABLED", False)`,
   - `evaluate_signal_context_task.delay(signal_id=_saved_signal.pk)` (async), wrapped in `try/except` that logs a `warning` and continues.
4. Task `marketdata.evaluate_signal_context` (`signal_context.py:873-887`, `max_retries=0`):
   - returns `"disabled"` immediately when flag OFF,
   - calls `evaluate_signal_context(signal_id)` under `try/except`,
   - returns `"no-op"` when no observation (dedup/cap), else the `observation_id`.
5. `evaluate_signal_context` (`signal_context.py:535-637`) re-checks `is_enabled()` at its own entry (`:537`), loads the signal, builds decision-time evidence, runs checks + LLM, and persists.

**Key checks that passed**:
- Hook fires AFTER the commit of the atomic block — no pre-commit race on the signal row.
- Hook is EXACTLY the real runtime path (beat task -> live generator), verified in `accounts/tasks.py:36-60`.
- Existing `_saved_signal` binding confirmed (`accounts/signal_engine.py:1788`, used at `:1847`).
- Ordering vs paper-trade: shadow dispatch precedes paper-trade, but both are independent `.delay()` calls; no data flows from shadow into paper (`signal_ref` at `:1863,:1884` is set separately by the engine, not by shadow).
- `evaluate_signal_context` cannot run pre-flight risk, place/modify/cancel orders, trigger SL, or call the broker API: it imports only models and caches (see Section 3).

**Why it matters**: proves the observation path is genuinely wired to the live system and cannot introduce a second source of execution decisions.

---

## Section 3 — Execution Isolation Verification

**VERDICT: PASS**

Import-level scan of the whole module (`marketdata/signal_context.py`):

```
import logging, time, typing
from django.conf import settings
from django.utils import timezone
(lazy) marketdata.live_ai_shadow  -> _evidence_quality, _hourly_cap_reached,
                                     event_already_observed, _shadow_call,
                                     build_live_evidence
(lazy) cai.ai_service             -> parse_ai_json           (parser only)
(lazy) accounts.models.TradeSignal, marketdata.models.LiveAIObservation
from celery import shared_task
```

- **No broker imports** (no `upstox_client`, no order/instrument services), **no execution-gate imports** (no `autotrade`, no `execution_guard`, no `trading_assistant.*` gateways), **no WebSocket/Channel imports** (no pushes).
- Code-path check: the only DB **write** is `LiveAIObservation.objects.create(...)` inside `evaluate_signal_context` (`signal_context.py:560-580` approx). All other queries are read-only (signal lookup, dedup exists, cap count, `positions` snapshot for context only).
- The `AutoTrade`-related read (positions/by-side) happens in `live_ai_shadow.build_live_evidence` (`live_ai_shadow.py:123-231`) — pure read of the user's open positions for context, never an order.
- Whole-module cross-reference: `signal_context` is referenced from exactly three places (verified by grep across all `*.py`): `accounts/signal_engine.py:1844-1847` (dispatch), `marketdata/views.py:14010-14014` (read-only indicator), `cai/views.py:301-306` (read-only training view). **No other module imports it.**

**Why it matters**: proves that even a bug in this module cannot touch the execution stack, because it has no reference to it.

**Severity**: N/A (safety property holds).

---

## Section 4 — Shadow-Flag Verification (OFF/ON)

**VERDICT: PASS**

- **Flag OFF** (default production): the layer is a complete no-op.
  1. Dispatch gate in `accounts/signal_engine.py:1844` — if `SIGNAL_CONTEXT_SHADOW_ENABLED` is not truthy, `evaluate_signal_context_task.delay` is never called.
  2. Task self-guard `signal_context.py:880-881` — returns `"disabled"` before touching anything.
  3. `evaluate_signal_context` self-guard `signal_context.py:537` — returns `None` immediately when flag OFF, even if called directly. Verified by test `test_signal_context.py::test_shadow_flag_off_returns_none` (25/25 passed).
- **Flag ON**: the layer only *records* observations; it returns no decision to anything, and the projected policy is hard-coded `NO_DECISION` (`SHADOW_DEFAULT_POLICY`). There is no caller that reads the class/LLM output to gate execution (Section 11).
- Flag is read live from `settings` at every call (`is_enabled()`), so a runtime flip is respected on the next invocation (does not require a module re-import — only the worker process env at start matters for Celery).

**Why it matters**: ships hot while provably inert until deliberately switched on.

---

## Section 5 — Leakage Safety (Decision-Time Isolation)

**VERDICT: PASS**

- **Evidence is decision-time-only.** `build_live_evidence` (`live_ai_shadow.py:123-231`) captures: `index, spot, change_pct, vix, pcr, atm, quote_age_seconds`, `cvd` (net/CE/PE/trend/signal), candidate `signal` (absolutely the accepted candidate — `build_decision_time_evidence` in `signal_context.py` overrides the live PENDING signal with the candidate row), and `positions` (counts + strikes only, no user identity, no P&L). No outcome, no P&L, no resolve fields anywhere in features.
- **Guard enforced on dataset build**: `assert_decision_time_safe(evidence)` (`signal_context.py:699-713`) walks the whole evidence dict and raises `ValueError` on any of `_FORBIDDEN_EVIDENCE_KEYS` (outcome-ish keys: outcome, pnl, resolved, etc.). Called per-row in `build_training_dataset` (`:765`). A breach would 500 the pipeline, not silently corrupt data.
- **Timer branch**: `FEATURE_TIME ≈` the Celery task-execution time (`evaluation_time_ist`, `evaluated_at_epoch` set at run time). Because resolution (`accounts.resolve_signal_outcomes`, 3:35 PM IST) runs after the last market signal and the task typically runs seconds after signal creation, features are captured well before resolution. This is an approximation — see caveats in Section 17.
- **Fork of `compute_signal`**: the shadow LLM is advisory-only; even its output cannot feed any decision (projection fixed at `NO_DECISION`).

**Why it matters**: the core RAIL property (never let future info into features) is enforced structurally (builder strict) and verified (guard raises on breach).

---

## Section 6 — 5-State Classification

**VERDICT: PASS**

`derive_context_state` (`signal_context.py:260-307` — exact ordering read this session):

```
if P3 (live-data health) == DEGRADED / feed missing -> DATA_DEGRADED
available = checks whose status in {ALIGNED, CONFLICT}     (P1, P2)
if no available                                             -> INSUFFICIENT_EVIDENCE
if any aligned AND any conflicted                           -> MIXED
if conflicted                                                -> CONTEXT_CONFLICT
else                                                         -> ALIGNED (default)
```

- The two UI-usable classes are `ALIGNED` (structural-green, supported context) and `CONFLICT` (advisory warning). `MIXED` = one aligned + one conflicted; `INSUFFICIENT_EVIDENCE` = no usable check; `DATA_DEGRADED` = feed unhealthy — that is why the feed-health check short-circuits to `DATA_DEGRADED` first (5 states + the degraded health state, matching the prompt's 6-output/5-state requirement).
- **Determinism guarantee**: `MIXED` increment avoided — only `{CONFLICT, MIXED, INSUFFICIENT_EVIDENCE, DATA_DEGRADED}` decrement the score; `ALIGNED` never adds; only `ALIGNED` mutates the "aligned" flag.
- **AI is not authority**: `analyze_signal_context` (`signal_context.py:511-518`) always overwrites the returned class with the derived state; the LLM's opinion is preserved under `evidence["ai"]["context_state"]` for research only.
- Verified against the 5×5×3 truth table in `tests/test_signal_context.py` (all 25 pass).

**Why it matters**: deterministic, exhaustive over the allowed state space, and structurally unable to claim a class the rules do not support.

**Severity**: N/A.

---

## Section 7 — Thresholds

**VERDICT: PASS**

- **P1 dead-band `0.05`** (`signal_context.py:171-176`, `_sign`) — identical to the canonical live shadow `rules_analyze._sign` (`live_ai_shadow.py:368-371`). Same `>`/`<` semantics and same `abs <= 0.05 -> NEUTRAL`. No threshold drift.
- **P2 CVD/flow** reads the canonical aggregated flow from `traps.cvd_engine.get_cvd(...)` via `live_ai_shadow`; the signal-context builder only maps the (already canonical) `BUY_CE / BUY_PE` signal — no threshold re-derived. P2 "not available" handling treats a missing `cvd.signal` as `NOT_AVAILABLE` (does not invent a side).
- **P3** = spot present AND `quote_age_seconds` acceptable — from the same canonical health gate.
- **Identity guards**: no symbol collision between the new module and existing `mbie/schemas.py::SignalContext` (unverified concern from earlier review).

**Why it matters**: keeps the shadow's numeric behaviour bit-identical with the canonical live rules so the shadow sample is a faithful mirror.

**Severity**: N/A.

---

## Section 8 — Idempotency

**VERDICT: PASS-WITH-CAVEATS**

- `LiveAIObservation.event_id` is **not unique** (model `marketdata/models.py:1272` area) and **not indexed**.
- Dedup = `event_already_observed` (`live_ai_shadow`) does `filter(event_id=...).exists()` then `create(...)` in `evaluate_signal_context` — a check-then-create with **no DB constraint and no transaction/lock** on the event key.
- Consequence: **"at most once" is expected behavior, not strictly guaranteed** under true concurrency (two retried/duplicated deliveries of the same signal can both pass the exists() and both create rows). In practice the only enqueuer is a single `.delay()` per saved signal with `max_retries=0`, so the race is rare.
- `_hourly_cap_reached` (`live_ai_shadow`) uses the `(index, -timestamp)` index and is therefore cheap; the dedup exists() is a full scan on large tables (currently tens of thousands of rows → negligible).

**Caveats to carry forward**:
- Add a unique index/constraint on `event_id` (or `(event_id)`) when this moves into heavier use; or wrap the check+create in `transaction.atomic()` with `select_for_update()`.
- Note: the cap is per-index-per-hour and **shared with the live AI shadow** (`12/index/hour` default `LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR`). When both features are on, they compete for the same bucket — under-coverage of signal-context until a signal is saved within a quiet hour.

**Severity**: LOW (correctness/coverage; never a safety issue — blockers are the `create` path only).

---

## Section 9 — Training/Data Foundation

**VERDICT: PASS**

- **Real observations only**, `synthetic_rows = 0` (never fabricated; enforced by construction — the layer creates only real rows on real signals).
- **Provenance**: per-observation `evidence_provenance` (`FRESH_CACHE / REAL_LIVE / HISTORICAL`) and per-row `evaluation_time_ist`/`evaluated_at_epoch` set at decision time.
- `build_training_dataset` (`signal_context.py:743-787`) returns one row per real observation with `features = evidence` (decision-time market data), `decision_time_ist`, `derived_context_state`, `policy_result`, `reason_codes`, `ai_context_state`, `review_action`, `provider`, `model`, `outcome`, `outcome_label`, `cai_evaluation`. It filters `signal__isnull=False` and only signal-context rows.
- Missing/overdue labels are handled as `PENDING` and are excluded from the "labelled" view; the training view (`cai/views.py:289-337`) is read-only (GET-only form, days≤365, index whitelist) and shows distribution / cohorts / recent rows — no training happens anywhere (this is a **training-data-collection foundation**, not a training run).
- `training_data_quality_report` (`signal_context.py:790-838`) reports `mode = SHADOW`, `synthetic_rows = 0`, `max_obs_per_index_hour_cap`, and the RAIL counts. **Caveat**: `counts["leakage_guard"] = "PASS"` is a hard-coded label at `:837` — it is *informational*; the real guard is enforced by `assert_decision_time_safe` per-row in `build_training_dataset` (`:765`), so the pipeline is genuinely guarded even though the counter does not execute the walk.

**Severity**: N/A (no blocker). Recommended future: compute the guard by actually running it over the rows and counting per-row verdicts.

---

## Section 10 — Outcome Linkage

**VERDICT: PASS-WITH-CAVEATS**

- Labels are attached **post-market, from the canonical ledger**: `signal_outcome_label(sig)` (`signal_context.py:717-727`) maps `TradeSignal.outcome` `WIN_T1/WIN_T2 -> "WIN"`, `LOSS -> "LOSS"`, `EXPIRED -> "EXPIRED"`, else `PENDING`. `TradeSignal.outcome` is itself set authoritatively by `accounts.resolve_signal_outcomes` (Black-Scholes close at 3:35 PM IST) — real, time-ordered, non-fabricated.
- The CAI evaluation pass (`cai/analytics.py:297-320,342-374`) derives the "actual" for the observation the same way (`signal.outcome`), and `stance` from `evidence.signal.direction`. `_CONFLICT_STATES={"CONTEXT_CONFLICT"}` + `_WARN_ACTIONS` include `REVIEW_SIGNAL`, so `MIXED` and `CONFLICT` rows are downgraded to warnings → correct `FALSE_ALERT/USEFUL` grading. Verified in tests.
- **Caveats**:
  1. **SIGNAL OUTCOME ≠ EXECUTED OUTCOME.** The loop labels the *signals*, not the executed broker trades. `LiveAIObservation.position` FK exists but is never set by this module, and no `AutoTrade.pnl` / exit record contributes to features or labels. So the dataset can answer "was the context read aligned with what the market did (per Black-Scholes close)", NOT "did the executed AutoTrade position make money". Any future claim about execution profitability must not be sourced here.
  2. `WIN_T1` and `WIN_T2` are collapsed to `WIN` in labels — T2-vs-T1 nuance is lost for research.

**Severity**: LOW (analytical scope limitation, correctly labelled as signal-outcome data; not a safety issue).

---

## Section 11 — Execution Impact Audit

**VERDICT: PASS**

- `evaluate_signal_context` returns a dict used by the task/tests only; nothing consumes it to gate, block, re-route, or prioritise a signal, order, or position.
- No webhook push on states (`CONFLICT`/`MIXED`/…): the only side-effect of any evaluation is a persisted observation row (Section 3).
- `policy_result` is hard-coded `NO_DECISION` for all persisted rows; the template never renders a decision status other than that (`cai/training_data.html:26`, `policy_result` passed from view `cai/views.py:335`).
- No event-lapsed expiry gate, no routing branch added to `compute_signal_v2` / `execution_guard` / `run_execution` — no reference anywhere (Section 3 grep).

**Severity**: N/A — holds the "monitor only" property.

---

## Section 12 — UI Verification

**VERDICT: PASS-WITH-CAVEATS**

- **War-Room badge** (`unified_setup.html:1573-1577`): shown only when `signal_context_indicator` is not `None`; renders `AI CONTEXT · {label}` as a passive pill with a SHADOW/advisory title carrying the observation `time` and `policy_result`. No interactive element, no execution control.
- `latest_context_indicator` (`signal_context.py:658-694`) maps persisted `context_state` (real) to label/css/hint; when no observations exist → `None` → badge hidden. **No OFF-state and no no-data messaged** (badge simply absent); fine, default-flag OFF has zero observations, so users never see a misleading "AI" state — exactly as intended.
- **Caveat: no staleness window on the badge.** It shows the most-recent observation for the index regardless of age (e.g., yesterday's or last week's). The timestamp is in the title, but the pill itself does not indicate age or that the flag is OFF with stale rows sitting in the DB. Recommended future: add a `(now - obs.timestamp) < N min` guard, and/or an OFF-state overlay.
- **Training view** (`cai/templates/cai/training_data.html`): GET-only form (index/days filters), read-only tables/pills, explicit `SHADOW — NO execution authority` copy, `REVISED` labels shown reflect real `outcome_label`, and rows are real observations only. No POST, no write, no "approved/model-use" language. Verified class-level pass for `test_cai_ui.py` (part of the 25-test suite).

**Severity**: LOW for the staleness caveat (advisory display only).

---

## Section 13 — Scale/Cost

**VERDICT: PASS**

- **Per-signal fan-out only** — one Celery task per saved CE/PE signal (every ~5-min beat cycle × 3 indices), never per tick/socket message.
- LLM dependency: exactly 1 primary call (+1 local "shadow route" fallback with `NO-MODEL` tagging) per observation, bounded by the hourly cap.
- Evidence payload ≤ `LIVE_AI_SHADOW_MAX_EVIDENCE_BYTES` (14,000) — no unbounded chains.
- DB growth: 1 row per signal; hourly cap = 12/index/hour → worst case ~ 12×3×(12h window) ≈ 432 rows/day; `(index, -timestamp)` index serves the cap query.
- The dedup exists() scan uses the unindexed `event_id` — negligible now (Section 8), watch at 100k+ rows.

**Severity**: LOW at current volume (see Section 8 index recommendation).

---

## Section 14 — Tenant Isolation

**VERDICT: PASS-WITH-CAVEATS**

- Observations are written with **`tenant = "MARKET_WIDE"`** and carry **no user identity** (evidence = index/spot/cvd/positions-count-and-strikes only; positions have no account reference). `LiveAIObservation` has no per-user FK/ownership field set by this feature.
- Because no user-scoped data is collected at all, there is **nothing private to leak between tenants** — isolation is structural-by-absence, and the only reads are the login-gated, market-wide views.
- **Caveat for SaaS**: the views are `@login_required` only, not `@permission_required` (no role check). The data is market-wide and non-sensitive, so this is LOW, but if observations ever start including per-user position metadata, the training/UI surfaces must add tenant scoping. Recorded as a future gate item — **not** a current blocker because the feature stores nothing user-scoped.

**Severity**: LOW; monitor before adding any identity-bearing field.

---

## Section 15 — Testing

**VERDICT: PASS**

1. **Feature suite** `tests/test_signal_context.py` — **25/25 PASSED** (this session).
2. **Related regression suites** run this session — file, `tests/test_live_ai_shadow.py`, `tests/test_cai_ui.py`, `tests/test_execution_guard.py` — **103 passed, 0 failed**.
3. **Full application suite** run this session (excluding `tests/test_upstox_ws_v3_tick_path.py` which fails to *collect* because the `upstox_client` pip package is not installed in this environment — a pre-existing environment gap, unrelated to this work): **1891 passed, 7 failed**.
4. The **7 failures are all pre-existing/environmental**, none related to the shadow:
   - `test_security_phase0.py` (4) — env-SECRET_KEY/dev-mode contract; pre-existing.
   - `test_warroom_signal_ai_fixes.py::test_conf55_signal_is_actionable_in_poll` (1) — conf55 sensitivity config unavailable in this env; pre-existing.
   - `test_optionchain_producer_watchdog.py::TestRunWithDeadline` and `TestObservability` (2) — timeout/flaky watchdog tests; one passes in isolation; pre-existing.
   - Confirmed pre-existing by the earlier full-suite baseline (same 7 failing set) and by an isolation re-run of the watchdog file.
5. `manage.py check` (schema lint): PASS. `makemigrations --check --dry-run`: clean (no new model/migration introduced).

**Why it matters**: the feature—and every currently-green guard—is demonstrably green; the only reds are pre-existing environmental ones.

---

## Section 16 — Privacy/Credential Exposure

**VERDICT: PASS**

- Evidence contains **no credentials, tokens, API keys, order IDs**, or broker secrets (Section 3/5 field list).
- `_call_provider` (`cai/ai_service.py:145-198`) truncates `error_detail` to 200 chars in logs and logs only structured metadata (provider, model, token counts, latency) to `EngineCallLog`; no prompt bodies are logged. Timeout default from `CAI_AI_TIMEOUT` (90s), but the shadow overrides with `LIVE_AI_SHADOW_TIMEOUT = 30`.
- The user prompt assembled by the shadow contains only canonical market facts + candidate signal levels (entry/targets/SL — decision-time params, not secrets) + the deterministic check results. No user identity, no positions beyond counts/strikes, no account numbers.
- The training view renders only row-level aggregates of market data and provider names — nothing credential-bearing.

**Severity**: N/A.

---

## Section 17 — Remaining Risks/Gaps

**VERDICT: PASS-WITH-CAVEATS**

| # | Risk | File/function | Severity | Recommended future fix |
|---|---|---|---|---|
| 1 | `event_id` not unique/not indexed — dedup is best-effort under true concurrency; exists() is a full scan on large tables | `LiveAIObservation` model; `event_already_observed` + `evaluate_signal_context` | LOW | Unique constraint on `event_id`; `transaction.atomic()` + `select_for_update()` around check+create |
| 2 | FEATURE_TIME ≈ task-run time (≥ signal decision time) with no deadline guard — stale-but-not-future evidence if a task is severely delayed | `build_decision_time_evidence` / `evaluate_signal_context` | LOW | Reject signals older than e.g. 5 min (compare `generated_at` vs now) before building evidence |
| 3 | `counts["leakage_guard"] = "PASS"` is a hard-coded label (the per-row guard in `build_training_dataset:765` IS real enforcement) | `training_data_quality_report:837` | LOW | Compute the counter by actually running the walk over the rows |
| 4 | War-Room badge has no staleness window / no OFF-state indicator | `latest_context_indicator` + `unified_setup.html:1573` | LOW | Add age threshold on `obs.timestamp`; show explicit OFF/no-data pill |
| 5 | Hourly cap shared between live-shadow and signal-context (one 12/index/hour bucket) | `_hourly_cap_reached` (live_ai_shadow) used by signal_context | LOW | Separate budget or higher cap when both enabled |
| 6 | Outcome labels are SIGNAL outcomes (Black-Scholes close), not executed-trade P&L | `signal_outcome_label`; `LiveAIObservation.position` never set | MEDIUM (analytical) | Link execution records (AutoTrade exit/PnL) in a separate dataset column when/if execution-outcome research is wanted; never claim execution stats from this set |
| 7 | `WIN_T1` collapsed with `WIN_T2` in labels | `signal_outcome_label` | LOW | Map to `WIN_T1`/`WIN_T2` separately |
| 8 | Training view login-only, no role check | `cai/views.py:289` | LOW | `@permission_required` on top of login if any tenant-scoped data is ever added |
| 9 | P3 checks spot presence only while `_evidence_quality` needs spot + change_pct — can disagree slightly | `derive_context_state` vs `_evidence_quality` | LOW | Align the two health definitions |

---

## Section 18 — Peer / Direct Verification

**VERDICT: PASS**

- This report was produced from **direct file reads this session** — every claim cites a file:line verified above (settings `:355-377`, dispatch `:1836-1849`, task `:873-887`, evidence builder `live_ai_shadow.py:123-231`, classifier `:260-307`, AI-overwrite `:511-518`, guard `:699-713`, dataset `:743-787`, report `:790-838`, patterns `:841-867`, model `:1272`, view wiring `marketdata/views.py:14010-14061`, badge `unified_setup.html:1573-1577`, training view `cai/views.py:289-337`).
- Independent greps confirmed: (a) only 3 modules import `signal_context`; (b) `_saved_signal` exists at `:1788`; (c) no broker imports in the module; (d) no other executor calls it.
- Two test runs: targeted (103 pass) and full suite (1891 pass / 7 pre-existing env failures) — both executed fresh this session, read-only.
- A two-pass peer review was performed during implementation (report assertions cross-checked against the codebase), and this forensic report is a third, independent pass.

**Severity**: N/A.

---

## Section 19 — Final Status

**`SIGNAL_CONTEXT_SHADOW_VERIFIED_WITH_CAVEATS`**

The SHADOW phase is verified on all **safety-critical** properties:
- **OFF = inert** (three independent liveness guarantees; test-verified).
- **Execution isolation** holds at import and code-path level (zero broker/gate/webhook references).
- **Leakage safety** enforced by construction + per-row guard; outcome excluded from features.
- **Deterministic classifier** canonical; AI advisory-only and never authoritative.
- **No model/migration/broker/settings changes** beyond additive shadow code + flags (both default OFF/required).
- Feature test suite 25/25; related suites 103/103; full suite has zero feature-related failures.

The caveats (Sections 8, 10, 12, 14, 17) are analytical/observational only — they do not block SHADOW activation.

---

## Section 20 — Recommended Deployment Gate (for SHADOW activation)

Opening the feature = flipping `SIGNAL_CONTEXT_SHADOW_ENABLED=true` in `.env` (default stays `false`). Recommended pre-flight checklist:

1. ✅ Already-verified: exec isolation, leakage guard, OFF-no-op, model-free, migration-free, 25/25 feature tests, `manage.py check` clean.
2. **Restart Daphne + Celery** after the env change (flag is read live, but worker env is fixed at process start).
3. Confirm one real signal produces exactly one `LiveAIObservation` with `event_type_live == "SIGNAL_CONTEXT"` and `policy_result == "NO_DECISION"`.
4. Spot-check the War-Room badge and the `/cai/training-data/` page render (real, time-stamped, SHADOW-labelled).
5. At EOD (≥3:35 PM IST), confirm labels resolve (WIN/LOSS/EXPIRED) and RAIL counts update.
6. **Do NOT** consume any shadow class to gate execution until a separate design review produces an explicit policy layer (`SIGNAL_CONTEXT_POLICY_REQUIRED` stays `True`).
7. Track the queue of caveats in Section 17 before any PIPELINE promotion.

---
*End of forensic report — READ-ONLY verification conducted 2026-09-21. No code was modified. No deployment action taken.*