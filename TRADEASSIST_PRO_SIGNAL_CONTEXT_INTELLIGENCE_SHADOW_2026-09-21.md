# TRADEASSIST PRO — Signal Context Intelligence (SHADOW)

**Status: `SIGNAL_CONTEXT_SHADOW_COMPLETE`**

Session scope: **SHADOW / ADVISORY ONLY** evidence-driven context layer that
evaluates whether the market context that existed AT DECISION TIME supports or
detracts from each candidate CE/PE `TradeSignal`, records a deterministic
5-state classification (ALIGNED / CONFLICT / MIXED / INSUFFICIENT_EVIDENCE /
DATA_DEGRADED) plus an advisory `policy_result`, and lays a leakage-safe
training-data foundation for future model fine-tuning. It never gates, blocks,
accelerates, or delays a signal, a TradeDecision, RiskBoundary, AutoTrade
profile, or an order. No new model, no migration, no production API modified.

---

## 1. What was built

| Component | Location | Purpose |
|---|---|---|
| Core shadow service | `marketdata/signal_context.py` (new, ~885 lines) | Evidence capture at decision time, deterministic checks (P1 price, P2 CVD, P3 feed), 5-state derivation, provider chain, strict contract, persistence, Celery task, indicator, leakage guard, training dataset + quality report + observed patterns |
| Dispatch hook | `accounts/signal_engine.py` (post-1788) | After `TradeSignal.objects.create`, flag-gated non-blocking `.delay()` of `marketdata.evaluate_signal_context` for CE/PE candidates |
| Flags | `trading_assistant/settings.py` (~362) | `SIGNAL_CONTEXT_SHADOW_ENABLED` (env, default **false**) + `SIGNAL_CONTEXT_POLICY_REQUIRED=True` (doc-only) |
| War Room indicator | `marketdata/views.py` `unified_daily_setup` + `unified_setup.html` | Compact `AI CONTEXT · {state}` hero badge (pill-ctx styles) with advisory + policy + time tooltip |
| CAI training view | `cai/views.py` + `cai/urls.py` + `cai/templates/cai/training_data.html` + sidebar nav | READ-ONLY `/cai/training-data/`: labelled rows, dataset-quality report, observed patterns |
| Tests | `tests/test_signal_context.py` (new, 25 tests) | Full RAIL matrix (below) |

### Flags & ops (settings.py)
```
SIGNAL_CONTEXT_SHADOW_ENABLED     = env "SIGNAL_CONTEXT_SHADOW_ENABLED", default false  (absolute no-op when off)
SIGNAL_CONTEXT_POLICY_REQUIRED    = True   (doc constant — no canonical gating policy is installed)
LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR = 12     (reused hourly cap — bounded blast radius, shared with the live shadow)
CAI_ALLOW_LOCAL_FALLBACK          = existing (NVIDIA → Ollama(local) → rules)
```
Celery task: `marketdata.evaluate_signal_context` (`@shared_task`, name-gated on
the flag; returns `"disabled"` / `"no-op"` / the observation dict; never raises).

### "Do not invent thresholds" compliance
- P1 price-direction: qualitative ± sign using the **canonical 0.05 dead-band**
  already used by the existing live-shadow rules and the UI — no new threshold.
- P2 order-flow: canonical `traps.cvd_engine.get_cvd` `BUY_CE`/`BUY_PE`/`NEUTRAL`
  verdict only; the canonical evidence builder omits the `cvd` block entirely
  when there is no data → `NOT_AVAILABLE` (never a made-up lean).
- P3 feed health: presence of the canonical live-feed `spot`; missing feed →
  `DATA_DEGRADED`.
- AI is never asked to invent facts, thresholds, or numbers; its `context_state`
  is advisory only and retained under `evidence["ai"]`, never as the class.

---

## 2. Design decisions (contract boundaries)

1. **`TradeDecision` and `RiskBoundary` are contracts, not classes.** TradeDecision
   is the dict returned by `marketdata.master_signal_engine.compute_master_signal`
   and persisted as `TradeSignal`; RiskBoundary is enforced by
   `autotrade.services.execution_guard.pre_trade_gate` + `AutoTradeProfile.can_trade()`.
   The shadow layer touches neither.
2. **No migration, no new model** (AGENTS.md schema gate). Observations reuse the
   existing `LiveAIObservation`; `policy_result` / `reason_codes` / `checks` are
   stored in the existing `evidence` JSON (`"detected"` block). `makemigrations
   --check` remains clean.
3. **`MIXED` is a derived, persisted state.** The `context_status` CharField is
   free-form; CAI grading already warns mixed/conflict rows via
   `review_action="REVIEW_SIGNAL"`. Deterministic checks are authoritative and
   recorded first; the AI output is advisory nuance only.
4. **`policy_result` is ALWAYS `NO_DECISION`.** No canonical gating policy is
   installed; both AI and rules paths force it.
5. **Future-leakage guard is strict.** `_FORBIDDEN_EVIDENCE_KEYS` (outcome,
   outcome_label, exit_price, pnl_pct, resolved_at, resolution_note, close_price,
   session_close); `assert_decision_time_safe()` raises `ValueError` on any
   occurrence (recursively) and is used by the dataset builder.
6. **Idempotency + bounded volume.** DB dedup via `event_id = SIGNAL_CONTEXT:{INDEX}:{pk}`
   (each candidate evaluated at most once) + the shared per-index/hour cap.
7. **No model fine-tuning in this session.** Only collection of decision-time
   features + outcome labels (outcome is NEVER a feature) and read-only dataset
   quality reports (`synthetic_rows=0`, `mode=SHADOW`).

---

## 3. Safety invariants (enforced + tested)

1. **Flag OFF is an absolute no-op** — `evaluate_signal_context` and the Celery
   task both self-gate (`test_disabled_is_absolute_noop`).
2. **Never reaches the broker** — both broker gateways (`UpstoxOrderService`,
   `BrokerAdapter`) are stubbed to raise in the broker-safety test; zero calls
   (`test_evaluation_mutates_nothing_in_trading_layer`).
3. **Deterministic-first, always available** — checks run before any AI and are
   authoritative; a failed/malformed AI response falls safely to rules
   (`test_malformed_ai_falls_back_to_rules`, `test_provider_failover_nvidia_to_local`).
4. **Decision-time-safety** — evidence carries only data at evaluation time;
   forbidden outcome keys raise `ValueError` (`test_evidence_is_decision_time_safe`,
   `test_leakage_guard_raises_on_forbidden_keys`).
5. **Outcome is a LABEL, never a feature** — training dataset rows expose
   `outcome_label` separately from `features` (`test_training_dataset_outcome_is_label_not_feature`).
6. **Candidate idempotency** — same signal evaluated at most once, even across
   calls (`test_signal_evaluated_at_most_once`).
7. **Bounded blast radius** — reuses the hourly per-index cap (`test_hourly_cap_blocks_evaluation`).
8. **Only CE/PE candidates** — WAIT/NEUTRAL are never evaluated
   (`test_wait_candidate_not_evaluated`).
9. **No state leak / no invented class** — derivation is per-candidate and uses
   canonical data only; absent data → INSUFFICIENT_EVIDENCE, absent feed →
   DATA_DEGRADED (`test_aligned_again_after_mixed_does_not_leak`,
   `test_absent_canonical_data_yields_insufficient_evidence`).
10. **Independent of the Live AI Shadow flag** — Signal-Context can run while
    `LIVE_AI_SHADOW_ENABLED=false` (`test_works_with_live_ai_shadow_disabled`).
11. **Observed, not proven** — patterns are `OBSERVED correlation — not proven
    cause` cohorts (`test_discover_context_patterns_observed_wording`).

---

## 4. Test matrix results (all passing)

| Suite | Result |
|---|---|
| `tests/test_signal_context.py` (new, matrix A–T) | **25 passed** |
| Full regression (all other suites, excl. env-blocked `upstox_client`) | **1869 passed** |
| `venv/bin/python manage.py check` | No issues |
| `venv/bin/python manage.py makemigrations --check --dry-run` | No changes detected |

The 7 non-passing tests in the full run are **pre-existing / environment** and
were verified unrelated to this session (zero symbol references to the new code;
confirmed failing identically before stashing this session's files):
`test_security_phase0.py` (SECRET_KEY fail-closed env contract), one
`test_warroom_signal_ai_fixes.py` poll test, and one
`test_optionchain_producer_watchdog.py` bounded-frames test (passes in isolation
— timing-flaky). `tests/test_upstox_ws_v3_tick_path.py` cannot collect because
the `upstox_client` SDK is not installed in this environment.

### Manual HTTP smoke (Django client, HTTP_HOST override)
```
GET /cai/training-data/?days=90   → 200, SHADOW + NO_DECISION labels present
live-shadow provider persistence bundled under evidence["ai"]
War Room badge: static wiring verified (unified_setup.html:1573-1575, CSS pill-ctx)
```

---

## 5. Files changed

- `marketdata/signal_context.py` — **new** core service (authored this session)
- `accounts/signal_engine.py` — dispatch hook after `TradeSignal.objects.create`
- `trading_assistant/settings.py` — `SIGNAL_CONTEXT_SHADOW_ENABLED` + `SIGNAL_CONTEXT_POLICY_REQUIRED`
- `marketdata/views.py` — `unified_daily_setup` exposes `signal_context_indicator`
- `marketdata/templates/marketdata/unified_setup.html` — `AI CONTEXT` hero badge + pill-ctx CSS
- `cai/views.py` — read-only `training_data` view (+ settings import)
- `cai/urls.py` — `/cai/training-data/` route
- `cai/templates/cai/training_data.html` — **new** template
- `marketdata/templates/marketdata/base_trading.html` — CAI submenu "Training Data" nav
- `tests/test_signal_context.py` — **new** 25-test matrix

**No new model, no migration, no production API modified, no git commit.**

---

## 6. Known caveats

- Ships **OFF**; enable with `SIGNAL_CONTEXT_SHADOW_ENABLED=true` (and the usual
  Upstox OAuth daily auth) when readiness permits.
- Playwright/browser E2E is not present in this repo — template render verified
  via Django client smoke and static wiring checks (the heavy `daily_setup`
  view is not network-render-tested in pytest by design).
- A shared parser quirk (`parse_ai_json` prefers bare arrays and can truncate a
  response object to its inner `reason_codes` array) is handled inside this
  module via a strict-first parser `_parse_model_json`; the shared parser was
  NOT modified.
- `policy_result` is always `NO_DECISION` because no canonical gating policy is
  installed; installing one (e.g. threshold/checkbox in Settings → auto-action)
  is a follow-up decision point, not part of this shadow layer.