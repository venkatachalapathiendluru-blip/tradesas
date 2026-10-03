# TradeAssist Pro — Live Realtime Validation

**Date:** 2026-09-15  
**Timezone:** Asia/Kolkata  
**Status:** `LIVE_REALTIME_VALIDATION_INCOMPLETE_DIAGNOSTICS_BLOCKED`

## LIVE VALIDATION RETRY

This was an observation-only validation. No broker order, cancellation, modification, position action, AutoTrade, CopyTrade, FastExec, or paper-execution path was invoked. No strategy, risk, execution, reconciliation, or historical record behavior was changed during the live observation.

## Session and Runtime

- Market state: **MEASURED — OPEN**, checked at 09:15:38 IST.
- Upstox authentication: **MEASURED — AUTHENTICATED** through the existing `is_authenticated()` path.
- Redis: **MEASURED — PONG**.
- Django `:8002`: **MEASURED — listening/healthy**.
- FastAPI `:8003`: **MEASURED — `/health` returned `{"ok":true,"redis":true}`**.
- Process inspection: one Daphne listener, one FastAPI listener, and one Redis listener; duplicate producer/stream processes were not observed.
- Celery/Celery Beat: **NOT_TESTED**; no task was manually triggered.
- Frontend build: **NOT_TESTED — `frontend/` is preserved user WIP deletion**.

## Protected Diagnostics Diagnosis

The route is registered by `fastapi_app/main.py` through `app.include_router(diagnostics.router)`. The endpoint is `/api/v2/diagnostics/realtime` and uses the existing `_api_key_guard` from `autotrade_fast`.

The safe unauthenticated request returned:

```text
HTTP 503
{"detail":"Autotrade execute endpoint not configured (set AUTOTRADE_API_KEY)"}
```

Exact reason: `AUTOTRADE_API_KEY` is absent from both the environment and Django settings. The guard fails closed before the diagnostics handler runs. No authentication bypass, public route, second endpoint, or guard weakening was attempted.

Result: `DIAGNOSTICS_CONFIGURATION_OR_AUTH_BLOCKED`. Diagnostics response shape, process-local feed counters, Redis publish counters, WebSocket counters, and latency percentiles: **UNMEASURABLE** through the protected endpoint.

## DIAGNOSTICS AUTHENTICATION RETRY

The existing configuration mechanism was retried without changing application code or persisting a credential. A cryptographically random one-time `AUTOTRADE_API_KEY` was supplied only in the restarted FastAPI process environment, with `REAL_BROKER_CALLS=0`, `AI_CALLS=0`, and `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS=1`. The key was never printed, written to the repository, or added to `.env`.

- Authorized `/api/v2/diagnostics/realtime`: **HTTP 200**, three consecutive reads over approximately 5 seconds.
- Unauthenticated `/api/v2/diagnostics/realtime`: **HTTP 403**.
- Response mode: **`read`**; handler elapsed time: **0.04 ms** in the sampled responses.
- Cache ages: **MEASURED** and changing for NIFTY, SENSEX, and BANKNIFTY, approximately **1.4–10.8 seconds** during the retry.
- `ws_diagnostics.stream`: **HEALTHY**, with zero active connections and zero Redis Pub/Sub failures in this process.
- `feed_diagnostics`, feed tick counters, publish/stream-delivery latency percentiles, browser receive telemetry, and React state-update telemetry: **UNMEASURABLE** or empty in this process.
- `startup_context.realtime_services_allowed`: **false**; local feed state was disconnected with zero ticks.

This confirms that the protected endpoint and fail-closed authentication work, but it does not provide genuine producer-side feed diagnostics: the existing architecture keeps the live Upstox producer in Daphne while this FastAPI process has realtime services disabled. No cross-process counter or telemetry change was introduced for this validation. A persistent approved API key is still absent from the project configuration, so the endpoint is not considered durably unblocked.

## Genuine Live Tick Evidence

Four read-only FastAPI realtime snapshots were collected over approximately 46 seconds. Every payload reported `status="live"` and `source="upstox"`.

| Index | First spot | Last spot | Broker tick time range | Age range | Status |
|---|---:|---:|---|---:|---|
| NIFTY | 23515.75 | 23502.20 | 09:17:15–09:18:01 | 3.9–13.4s | MEASURED |
| SENSEX | 75213.56 | 75161.66 | 09:17:18–09:18:05 | 0.4–9.7s | MEASURED |
| BANKNIFTY | 56740.40 | 56655.45 | 09:17:22–09:18:08 | 3.2–13.4s | MEASURED |

Observed endpoint processing values were 3.2–18.1ms. These are endpoint response values only, not end-to-end latency. Redis latest state was **MEASURED indirectly** through fresh `source="upstox"` responses. Redis publish count/failures, Pub/Sub state, WebSocket connections/drops/reconnects, stale/recovery counters, and queue depth were **UNMEASURABLE** because protected diagnostics was unavailable.

## Timestamp and Latency Semantics

- Upstox broker timestamp: **MEASURED** when `ltpc.ltt` is supplied.
- Application `received_at` and `received_monotonic_ns`: **MEASURED by code audit**.
- `published_monotonic_ns`: **MEASURED by code audit** immediately before Redis state write/publish operations; it is not Redis publish completion.
- Redis publish completion, FastAPI receipt, WebSocket send completion, browser receive, and React state update: **UNMEASURABLE**.
- P50/P95/P99 for unavailable boundaries: **UNMEASURABLE**.
- `PERFORMANCE_BUDGET`: **NOT_YET_APPROVED**.

No broker-to-browser, broker-to-React, broker-grade latency, capacity, or broker-parity claim is made.

## Browser Surfaces

The existing authenticated local TradeAssist browser tab showed:

- War Room live Upstox status and changing NIFTY/SENSEX values without page reload: **MEASURED**.
- Option Chain `Upstox Live`, `REAL_LIVE · upstox`, fresh option LTP/OI/IV values, and `LIVE FEED`: **MEASURED**.
- Signal Log supporting rows separated from canonical statistics: **MEASURED**.
- Browser latency, React latency, duplicate subscriptions, polling duplication, and console-error-free status: **UNMEASURABLE**.

## Signal and Expiry Safety

The established contract remains: `TREND` canonical; `SCALP`, `VOLPROFILE`, `SMARTMONEY`, and `NIGHTPLAN` supporting; `HARMONICS` research; missing/empty/unknown sources unclassified. No secondary execution path was invoked. No artificial expiry was created, no `EXPIRED` outcome was converted, and no historical record was rewritten.

## Verification and Git

- Focused population contracts: **54 passed**.
- Full Python suite: **1498 passed**.
- Django check: **PASS**.
- Migration check: **PASS — No changes detected**.
- `git diff --check`: **PASS**.
- `REAL_BROKER_CALLS=0`: **MEASURED**.
- `AI_CALLS=0`: **MEASURED**.
- Frontend build: **NOT_TESTED — preserved deleted `frontend/` tree**.
- Staged files: **0**.
- Commits created: **0**.
- Existing WIP: **PRESERVED**. No reset, restore, checkout, clean, stash, revert, staging, or commit was performed.

## Conclusion

Genuine live Upstox observation succeeded for NIFTY, SENSEX, and BANKNIFTY, and the browser surfaces consumed live data. Protected endpoint authentication also succeeded under the one-time process credential, but genuine producer-side diagnostics, browser/React telemetry, and an approved persistent credential remain unavailable. The correct final status is `LIVE_REALTIME_VALIDATION_INCOMPLETE_DIAGNOSTICS_BLOCKED`.
