# TRADEASSIST PRO — Live NVIDIA + Ollama Market Intelligence Shadow

**Status: `LIVE_AI_SHADOW_IMPLEMENTATION_COMPLETE`**

Session scope: **SHADOW / ADVISORY ONLY** live AI layer. Parallel contextual
intelligence over the canonical deterministic trading system. Never places,
cancels or modifies orders; never alters SL/target/TradeDecision/RiskBoundary;
never activates or mutates AutoTrade; never reads broker tokens; blocking-free
of the market-data / signal / execution hot paths.

---

## 1. What was built

| Component | Location | Purpose |
|---|---|---|
| Event detection + canonical thresholds | `marketdata/events.py` (fixed) | Deterministic triggers + dedup (`make_event_id`, `is_event_deduplicated`); no LLM on ticks |
| Core shadow service | `marketdata/live_ai_shadow.py` | Evidence bundle (provenance-wrapped), provider chain, strict contract, persistence, scan + observe Celery tasks |
| Provider chain | reuses `cai.ai_service._call_provider` + `mbie.ai gateway` | NVIDIA NIM → Ollama(local) → deterministic rules; circuit breaker, timeout, EngineCallLog |
| Contract / rules | `validate_observation()`, `rules_analyze()` | Strict JSON contract; project vocabulary only; rules fallback always available |
| Post-market CAI grading | `cai/analytics.py::evaluate_live_observations` + `cai/tasks.py` + beat 15:55 | Deterministic USEFUL / PARTIALLY_USEFUL / FALSE_ALERT / MISSED_EVENT / INSUFFICIENT_EVIDENCE / DATA_DEGRADED |
| Call logging | `cai/models.py` + migration `0003` | New `LIVE_OBSERVATION` call type |
| Admin | `marketdata/admin.py` | Read-mostly `LiveAIObservation` admin |
| UI | `marketdata/live_shadow_views.py`, `urls.py`, `partials/live_ai_panel.html` | Flag-gated panel in War Room + `/marketdata/live-ai/*` endpoints + sidebar nav item |
| Navigation flag | `marketdata/context_processors.py::live_ai_shadow` | `live_ai_shadow_enabled` in every template |

### Flags & ops (settings.py)
```
LIVE_AI_SHADOW_ENABLED          = env "LIVE_AI_SHADOW_ENABLED", default false  (safe default)
LIVE_AI_SHADOW_TIMEOUT          = 30s
LIVE_AI_SHADOW_EVIDENCE_MAX_BYTES = 14000
LIVE_AI_SHADOW_MAX_PER_INDEX_HOUR = 12   (bounded blast radius)
```
Beat schedule:
- `marketdata.live_ai_shadow_scan` — every min, 9–15h, Mon–Fri (no-ops off-flag / off-hours)
- `cai.evaluate_live_observations` — 15:55 Mon–Fri (post-EOD grading)

### "Do not invent thresholds" compliance
- Rapid-move: reuses `marketdata.big_move_watchdog._MOVE_THRESHOLD_PCT` (0.35)
- OI-change: 5.0% (`marketdata.safety_calculations`)
- VIX level: 22.0 (canonical `optionchain.data_cache.IV_THRESHOLD` via `events.py`)
- CVD/VIX-delta remain owner-configurable infra-change constants (no canonical counterpart) — documented in `events.py`

---

## 2. Safety invariants (enforced + tested)

1. **No AI per tick** — analysis fires only on a meaningful deterministic event.
2. **Event idempotency** — DB-backed (`event_id` unique check) + in-memory cooldown; tested.
3. **Future-leakage** — evidence is built from data ≤ `now` only; the session outcome is attached later by CAI; tested `test_evidence_never_contains_outcome_or_instrument_session`.
4. **Qualitative confidence only** — contract uses `VERY_LOW..VERY_HIGH`; no invented numeric scores.
5. **Malformed AI fails safe** — any parse/validation failure falls to rules; never persisted raw.
6. **Boundary/broker safety** — no broker method reachable; tested `test_process_event_mutates_nothing_in_trading_layer`.
7. **Tenant isolation** — market-wide evidence carries no user identity/secrets; tested.
8. **Flag OFF is an absolute no-op** — tested (`test_disabled_is_absolute_noop`).

---

## 3. Test matrix results (all passing)

| Suite | Count |
|---|---|
| `tests/test_live_ai_shadow.py` (new, matrix A–P) | 22 passed |
| `tests/test_cai_pipeline.py` (baseline preserved) | +56 total with validation+foundation |
| `tests/test_cai_validation.py` + `test_cai_data_collection_foundation.py` | (in 56) |
| `tests/test_event_path.py` | 21 passed |
| `tests/test_ai_shadow_sensitivity.py` | 47 passed |
| `tests/test_execution_guard.py` | 45 passed |
| `tests/test_market_hours.py` | (in 199) |
| **Total relevant** | **199 passed** |

### Final verification commands
```
venv/bin/python manage.py check                      → No issues
venv/bin/python manage.py makemigrations --check     → No changes detected
venv/bin/python manage.py makemigrations cai         → 0003_alter_enginecalllog_call_type (choice-only) ✔ applied
venv/bin/python manage.py migrate cai                → OK
```

### Manual HTTP smoke (Django client, HTTP_HOST override)
```
GET /marketdata/live-ai/panel/NIFTY/   → 200, panel markup present   (flag ON)
GET /marketdata/live-ai/api/?index=NIFTY → 200, JSON observations    (flag ON)
GET /marketdata/live-ai/api/            → 404                        (flag OFF)
```
Live shadow views self-gate on the flag; URLs are always registered so the
panel is overridable/testable.

---

## 4. Files changed

- `marketdata/events.py` — fixed broken `IST` import; wired canonical thresholds
- `marketdata/live_ai_shadow.py` — **new** core service (scan/observe tasks, evidence, chain, dedup)
- `marketdata/live_shadow_views.py` — **new** read-only views
- `marketdata/templates/marketdata/partials/live_ai_panel.html` — **new** panel
- `marketdata/templates/marketdata/unified_setup.html` — panel embed (when flag on)
- `marketdata/templates/marketdata/base_trading.html` — sidebar "Live AI Shadow" nav (flag-gated)
- `marketdata/context_processors.py` — `live_ai_shadow` flag processor
- `marketdata/urls.py` — `/marketdata/live-ai/*` routes
- `marketdata/admin.py` — `LiveAIObservation` admin
- `marketdata/views.py` — `unified_daily_setup` exposes observations to the War Room context
- `cai/models.py` — `LIVE_OBSERVATION` call type
- `cai/migrations/0003_alter_enginecalllog_call_type.py` — **new** choice-only migration (applied)
- `cai/analytics.py` — `evaluate_live_observations` + helpers
- `cai/tasks.py` — `cai.evaluate_live_observations` task
- `trading_assistant/settings.py` — flags, context processor, 2 beat entries
- `tests/test_live_ai_shadow.py` — **new** 22-test matrix

No schema created for new models (`LiveAIObservation` already existed from
migration `0067`), no production APIs modified.

---

## 5. Known caveats

- Feature ships **OFF**; enable with `LIVE_AI_SHADOW_ENABLED=true` in `.env` when
  NVIDIA/Upstox readiness permits (Upstox OAuth daily-auth is a separate,
  pre-existing dependency blocker).
- Playerwright/browser E2E harness is **not present** in this repo — UI render
  verified via Django client template/fragment smoke instead.
- CAI baseline preserved (56 existing tests unmodified and passing); the repo's
  older `TRADEASSIST_PRO_PHASE1_CAI_FINAL_VERIFICATION` doc claimed 72/72 —
  actual collected baseline is 56, confirmed green.