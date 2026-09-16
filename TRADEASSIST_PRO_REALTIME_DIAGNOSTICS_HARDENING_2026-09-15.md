# TradeAssist Pro - Realtime Diagnostics Hardening

Date: 2026-09-15 (Asia/Kolkata)

## 1. Executive Summary

Realtime diagnostics were hardened without changing trading strategy, quote gates, risk rules, broker behavior, or persistence architecture. The diagnostics endpoint remains authenticated and read-only. Process-local feed, Redis publish, WebSocket stream, and latency state are exposed with explicit status and sample semantics.

Final status: `LIVE_MARKET_VALIDATION_INCOMPLETE`

## 2. Initial Git State

The worktree was already heavily modified and contained many untracked WIP reports, tests, and implementation files. No reset, restore, checkout, clean, stash, revert, staging, or commit was performed. Existing WIP was preserved. Staged-file count remained 0.

## 3. Existing Realtime Architecture

`optionchain.upstox_ws` receives Upstox v3 WebSocket frames, normalizes valid ticks through `optionchain.live_ticks`, writes latest genuine state to Redis with a 120-second TTL, and publishes `live-ticks:<INDEX>`. `fastapi_app.routers.stream` subscribes to that channel and sends validated index ticks through `/ws/stream/{index}`. React uses one application-level stream and merges surgical LTP patches into React Query caches.

Timestamp map:

| Boundary | State |
|---|---|
| Broker receive | `broker_timestamp` when supplied by Upstox; otherwise unavailable |
| Normalizer receive | `received_at` and `received_monotonic_ns` |
| Redis write | `published_monotonic_ns` is recorded immediately before Redis operations |
| Redis publish | Successful publish increments `redis_publish_count`; no separate wall-clock publish field exists |
| FastAPI receive | Not separately timestamped; stream delivery timing uses the published monotonic stamp |
| WebSocket send | `stream_deliver` is marked after send using the published monotonic stamp |
| Browser receive | `UNMEASURABLE`; no browser telemetry exists |
| React state update | `UNMEASURABLE`; no browser telemetry exists |

## 4. Changes Made

- Added explicit published-tick and Redis-publish counters and latest genuine tick timestamps.
- Added per-index `HEALTHY`/`STALE` state to live-tick diagnostics.
- Added feed state, connection status, tick count, last tick, and last error to Upstox diagnostics.
- Added FastAPI stream active-connection, Pub/Sub failure, drop, and queue-depth fields. Queue depth is explicitly `UNMEASURABLE` because the implementation sends directly from Pub/Sub and has no queue.
- Made latency stages always visible. Samples report `MEASURED`; absent samples report `UNMEASURABLE`, with unit and count. No zero is used for missing data.
- Preserved `PERFORMANCE_BUDGET = NOT_YET_APPROVED`.
- React polling now acts as cold-start/reconnect fallback and suspends while the canonical stream is connected. Reconnect timers are cleaned up on unmount.
- Added focused endpoint assertions for the diagnostic status contract.

## 5. Hot-Path Audit

The inspected tick path performs validation, in-memory cache mutation, Redis read/write/publish, and bounded in-memory counters. It does not perform SQL writes, LLM calls, RAG calls, vector searches, or signal generation per tick. The existing data-cache and Channels batching paths remain unchanged. Redis calls are synchronous in the producer thread, not the FastAPI event loop.

## 6. Redis Audit

Canonical keys observed: `liveprice:<instrument>` for latest normalized tick state, `live-ticks:<INDEX>` for Pub/Sub, and `optchain:<INDEX>` plus its timestamp key for Django option-chain cache. Live tick state has a 120-second TTL. Option-chain cache reads use the Django cache API. No namespace rename was made.

Redis failures fail closed in the tick publisher and are reported as degraded diagnostics. No tenant-private data is placed in the public market-tick channel.

## 7. WebSocket Audit

`/ws/stream/{index}` validates the index before accepting, subscribes to one index channel, sends current genuine state, reads with a timed Pub/Sub call, and closes/unsubscribes Redis resources in `finally`. Active connections are counted and decremented defensively. Pub/Sub exceptions are counted as degraded. There is no unbounded per-client application queue; queue depth and drops are therefore `UNMEASURABLE` rather than fabricated.

The stream is market-data fan-out and has no execution or broker call path.

## 8. React Realtime Audit

`useRealtimeStream` is mounted once in `App.tsx`. Tick frames update only matching spot/option rows. It does not reload the page. The REST query remains available for initial load and reconnect fallback, and its interval is disabled while the stream is connected. The hook now prevents reconnect after unmount and clears its timer. Position streaming is a separate user-scoped channel for positions, not a duplicate market-tick subscription.

Browser receive and React update timestamps are currently `UNMEASURABLE`.

## 9. Startup-Context Audit

`startup_context.realtime_services_allowed()` remains fail-closed for pytest, Celery, management commands, FastAPI, and unknown utility processes. Feeds are allowed only for serving processes or explicit configured opt-in. Existing AppConfig gates were preserved. No feed startup was triggered by the diagnostic endpoint or tests.

## 10. Failure Modes

Upstox disconnect: feed reports `DISCONNECTED` and existing reconnect/backoff behavior remains. Redis failure: tick publication returns false and increments failure counters. Pub/Sub failure: stream request degrades and increments failure diagnostics. Client disconnect: resources are cleaned up and active count decremented. Stale feed: latest age and per-index state expose `STALE`. Queue depth/drops: `UNMEASURABLE` because no such queue exists. Reconnects: producer counters and React fallback are observable. Multiple clients: each owns one subscription and is counted independently.

## 11. Tests and Results

Focused realtime diagnostics, startup-context, live-tick, latency, and safety tests: `88 passed, 2 warnings`.

Full project suite: `1491 passed, 162 warnings in 85.15s`.

`/api/v2/diagnostics/realtime` authentication and read-only tests passed. No real broker or AI provider was called.

## 12. Other Validation

- `.venv/bin/python manage.py check`: passed, no issues.
- `.venv/bin/python manage.py makemigrations --check --dry-run`: `No changes detected`.
- `cd frontend && npx tsc -b --pretty false`: `TypeScript: No errors found`.
- `git diff --check`: passed.
- `REAL_BROKER_CALLS = 0`.
- `AI_CALLS = 0`.

The bare `python` command was unavailable in the shell; project checks were run with the repository `.venv` as required by the project guide. A system-Python pytest attempt was not used as a code result because it stopped at collection with missing `channels`; the `.venv` full suite passed.

## 13. Live Measurement Boundary

No genuine market-session validation was performed. Therefore broker-to-Redis, Redis-to-FastAPI, FastAPI-to-browser, broker-to-React, P50/P95/P99 live performance, capacity, and broker parity are `NOT_TESTED` or `UNMEASURABLE`. The endpoint currently reports only observations collected by the running process.

Status: `LIVE_MARKET_VALIDATION_PENDING`

## 14. First Genuine Live-Market Observation

**Observation date:** 2026-09-15, Asia/Kolkata. The session check was `OPEN` at 09:15:38 IST and the approved Upstox authentication check returned `AUTHENTICATED`. No order, cancellation, modification, AutoTrade, CopyTrade, FastExec, or paper-execution path was manually invoked.

The existing read-only FastAPI realtime endpoints returned `status="live"` and `source="upstox"` for all three indices. Four genuine snapshots were collected over approximately 46 seconds:

| Index | First observed spot | Last observed spot | Observed tick time range | Observed age range |
|---|---:|---:|---|---:|
| NIFTY | 23515.75 | 23502.20 | 09:17:15–09:18:01 | 3.9–13.4s |
| SENSEX | 75213.56 | 75161.66 | 09:17:18–09:18:05 | 0.4–9.7s |
| BANKNIFTY | 56740.40 | 56655.45 | 09:17:22–09:18:08 | 3.2–13.4s |

The responses included nonzero endpoint processing values (`ms` 3.2–18.1ms) and changing broker timestamps/spot values. The NIFTY, SENSEX, and BANKNIFTY payloads all carried `source="upstox"`; this is genuine live-data evidence, not historical or theoretical pricing.

The browser’s already-authenticated TradeAssist tab showed, without a page reload:

- War Room: live Upstox badge, changing NIFTY/SENSEX values, live option setup and supporting engine cards.
- Option Chain: `Upstox Live`, `REAL_LIVE · upstox`, fresh option LTP/OI/IV values, and `LIVE FEED`.
- Signal Log: canonical stats separated from visible `SUPPORTING_SIGNAL` rows and stored outcomes/P&L.

Browser receive timestamps, React state-update timestamps, WebSocket active-connection count, Pub/Sub failure count, drop count, queue depth, and process-local latency percentiles were **UNMEASURABLE** from this run. `GET /api/v2/diagnostics/realtime` correctly returned HTTP 503 because the existing API-key guard is fail-closed and `AUTOTRADE_API_KEY` is not configured; no guard bypass was attempted.

## 15. Timestamp Semantics Confirmed

The code audit confirms `broker_timestamp` is copied from Upstox `ltpc.ltt`; `received_at` and `received_monotonic_ns` are captured while normalizing in the application; `published_monotonic_ns` is captured immediately before Redis state write/publish operations; and `stream_deliver` is measured only when the FastAPI stream handles a published message. `published_monotonic_ns` is not claimed to mean Redis publish completion. FastAPI receipt, WebSocket send completion, browser receive, and React state update are not separately timestamped.

Therefore no broker-to-browser, broker-to-React, or end-to-end P50/P95/P99 number is reported. Only the observed freshness and endpoint `ms` fields above are retained as bounded observations, not as end-to-end latency claims.

## 16. Final Live-Validation Decision

The first genuine live Upstox data observation succeeded for NIFTY, SENSEX, and BANKNIFTY, and the browser surfaces visibly consumed live data. Full diagnostics and browser/React latency certification remain unavailable because the authenticated diagnostics endpoint is intentionally disabled without its configured API key and the browser has no receive/update telemetry. No synthetic measurements were substituted.

Status: `LIVE_MARKET_VALIDATION_PARTIAL — BROWSER_AND_DIAGNOSTICS_UNMEASURABLE`

## 17. Exact Next Step

During the next genuine open market session, authenticate the approved Upstox feed, verify the producer and Redis channels, capture the diagnostics endpoint repeatedly, and separately collect browser/React timestamps if end-to-end latency is required. Do not treat off-hours cache or synthetic data as live measurements.

## 18. Files Touched For This Task

- `optionchain/live_ticks.py`
- `optionchain/upstox_ws.py`
- `fastapi_app/routers/stream.py`
- `fastapi_app/routers/diagnostics.py`
- `frontend/src/api/realtime.ts`
- `tests/test_diagnostics_endpoint.py`

No production execution or strategy code was modified. No files were staged or committed.
