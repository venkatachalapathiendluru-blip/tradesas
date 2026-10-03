# TradeAssist Pro - Cross-Process Realtime Observability Audit

**Date:** 2026-09-15  
**Timezone:** Asia/Kolkata  
**Status:** `REALTIME_OBSERVABILITY_AUDIT_COMPLETE`

## CURRENT ARCHITECTURE

The single live Upstox producer is started by `optionchain/apps.py:ready()` when `startup_context.realtime_services_allowed()` permits a serving HTTP process. The current Daphne process (`:8002`) owns the `UpstoxRealtimeFeed` background thread from `optionchain/upstox_ws.py`.

The producer flow is:

1. Upstox v3 protobuf frames are decoded in `UpstoxRealtimeFeed._decode_and_dispatch()`.
2. `_process_tick()` extracts LTP and market fields.
3. `_update_cache_from_tick()` updates the Daphne-side `data_cache` and calls `normalize_tick()`.
4. `publish_tick()` writes `liveprice:{instrument}` with a 120-second TTL and publishes the serialized tick to `live-ticks:{index}`.
5. The FastAPI `/ws/stream/{index}` consumer subscribes to the same Redis Pub/Sub channel and reads the latest Redis state for recovery.

The Django Channels path also receives batched browser updates through `trade_{INDEX}`. Its publisher is fed by `_publish_tick()` and is separate from the FastAPI `/ws/stream/{index}` route. This is an existing transport arrangement, not a new path introduced by this audit.

## PROCESS BOUNDARIES

| Component | Process | Existing responsibility | Counter visibility |
|---|---|---|---|
| Upstox producer | Daphne / Django `:8002` | Decode, normalize, cache, Redis state write, Redis Pub/Sub publish | Module-local only |
| Django Channels publisher | Daphne / Django `:8002` | Batch `trade_{INDEX}` browser fan-out | Module-local only |
| FastAPI stream | FastAPI `:8003` | Redis Pub/Sub subscribe and WebSocket send | Module-local only |
| FastAPI diagnostics | FastAPI `:8003` | Read diagnostics module globals and Redis cache ages | Sees its own globals; sees shared cache ages |
| Redis | `:6379`, Django cache DB 2 | Latest state and Pub/Sub transport | Shared data, no existing telemetry snapshot |
| React frontend | User/browser process | Consumes frontend routes when present | Current tree is preserved user WIP deletion |

Runtime audit observed one Daphne listener, one FastAPI listener, one Redis listener, and the existing Celery worker. No duplicate realtime producer was started.

## EXISTING TELEMETRY

`optionchain.live_ticks` contains `_diag_counters`, `_last_genuine`, `_last_genuine_instrument`, `_last_genuine_at`, and `_stage_latency`. These are Python module globals. They include genuine tick, Redis failure, publish, deduplication, and ring-buffer latency information, but only inside the process that imported and updated them.

`optionchain.upstox_ws` contains process-local producer state: `_ws_ticks_received`, `_ws_reconnects`, `_ws_last_tick_at`, connection state, and local failure state. Its browser batching path also has `_push_ok`, `_push_err`, and a bounded `_pub_queue` of size 2000, but those values are not exposed by diagnostics.

`fastapi_app.routers.stream` contains process-local `_active_connections`, `_redis_failures`, and `_dropped_messages`. Queue depth is explicitly returned as `None` and marked `UNMEASURABLE`.

Existing Redis structures found by read-only inspection:

- `liveprice:{instrument}`: serialized latest tick, TTL 120 seconds.
- `live-ticks:{index}`: transient Pub/Sub channels; Pub/Sub does not retain a history.
- `ta:1:optchain:{INDEX}` and `ta:1:optchain:{INDEX}:ts`: shared latest option-chain payload and refresh timestamp.
- `ta:1:dbg:pub:{INDEX}`: short-lived last-publish marker containing only `diffs`, `pid`, and `ts`, TTL 300 seconds. It is not a counter or latency channel.

No existing Redis hash, stream, counter, or telemetry channel was found that exposes the producer module globals to FastAPI. The existing market-data keys and channels must not be overloaded with observability state.

## CROSS-PROCESS GAP

The protected diagnostics endpoint is authenticated and read-only, but it imports `optionchain.live_ticks`, `optionchain.upstox_ws`, and `fastapi_app.routers.stream` inside the FastAPI process. Because FastAPI starts with `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS=1`, its local feed globals remain empty/disconnected even while Daphne has genuine Upstox activity.

The endpoint did return HTTP 200 under the prior ephemeral process credential and HTTP 403 without it. Three authorized reads reported changing shared cache ages, but producer counters and producer latency were empty in the FastAPI process. This is genuine evidence of the process boundary, not evidence of zero producer activity.

The existing `published_monotonic_ns` is assigned immediately before Redis state-write/publish operations. It is a producer-side timestamp boundary and must not be described as Redis publish completion. The current `stream_deliver` calculation uses that value in FastAPI after `send_text`; it therefore cannot be represented as a clean Redis-completion or browser-receive boundary.

## METRIC STATUS

| Metric | Classification | Audit result |
|---|---|---|
| Producer tick count | `PROCESS_LOCAL_ONLY` | Counter exists in producer modules; not available to FastAPI diagnostics |
| Redis publish count | `PROCESS_LOCAL_ONLY` | `live_ticks._diag_counters` tracks it only in the producer process |
| Redis publish failures | `PROCESS_LOCAL_ONLY` | Producer-side failure counter exists; not shared |
| Producer -> Redis latency | `PROCESS_LOCAL_ONLY` | Existing publish ring measures producer monotonic interval; no cross-process snapshot |
| Redis -> FastAPI latency | `PROCESS_LOCAL_ONLY` | Existing stream-delivery sample is FastAPI-local and includes the current send boundary; no live sample in the diagnostic process |
| FastAPI -> browser WebSocket latency | `NOT_IMPLEMENTED` | No browser receive timestamp or correlation marker |
| Browser receive timestamp | `NOT_IMPLEMENTED` | No telemetry found |
| React state-update timestamp | `NOT_IMPLEMENTED` | No telemetry found; frontend tree is deleted user WIP |
| Rendered value timestamp | `NOT_IMPLEMENTED` | No DOM/render observation telemetry |
| Stale count | `PROCESS_LOCAL_ONLY` | Dedup `stale_rejected` exists; an end-to-end feed-stale count does not |
| Recovery count | `NOT_IMPLEMENTED` | No producer stale-to-healthy recovery counter found |
| WS connections | `PROCESS_LOCAL_ONLY` | FastAPI stream active count and producer state are local |
| WS disconnects | `NOT_IMPLEMENTED` | No durable or shared disconnect counter |
| WS reconnects | `PROCESS_LOCAL_ONLY` | Upstox producer reconnect count exists locally; browser reconnects are not counted |
| Queue depth | `NOT_IMPLEMENTED` | Queue exists, but diagnostics intentionally return `None`; no bounded-depth snapshot |

The live market-data observations already recorded separately remain valid: Upstox authentication, Redis health, changing NIFTY/SENSEX/BANKNIFTY data, and browser consumption were observed. They do not turn the unavailable metrics above into measured values.

## BROWSER / REACT TELEMETRY GAP

The preserved frontend tree is currently deleted user WIP, so it was not restored or rebuilt. Repository search found no React instrumentation for a broker timestamp through FastAPI receipt, WebSocket send, browser receive, React state update, or rendered value.

The server-rendered positions template has a WebSocket `onmessage` handler and updates DOM values, but records no receive timestamp, message correlation ID, state-update timestamp, render timestamp, or reconnect/disconnect counter. `performance.now()` usage found in templates is animation or request-duration UI logic, not end-to-end realtime telemetry.

Therefore browser receive, React update, rendered value, and FastAPI-to-browser latency remain `NOT_IMPLEMENTED`, not merely unmeasured.

## SAFE DESIGN OPTION (DESIGN ONLY)

If cross-process telemetry is approved, the smallest safe design is a separate Redis telemetry namespace, for example `ta:realtime:telemetry:v1:{role}:{pid}`. It should contain a compact JSON snapshot or hash for the producer and each FastAPI consumer process, with a short explicit TTL such as 30 seconds and a `last_snapshot_at` field. It must not be placed in `liveprice:*`, `live-ticks:*`, or option-chain state.

The producer and FastAPI processes should continue updating bounded in-memory counters and latency rings. A low-frequency best-effort telemetry flusher, such as once per second, should publish coalesced snapshots outside the tick callback. The tick hot path must not perform an additional blocking network call, database write, or unbounded allocation. Snapshot failure should be caught, counted locally, and must never delay or suppress market-data state writes or Pub/Sub delivery.

The snapshot should include explicit `role`, `pid`, `started_at`, `last_snapshot_at`, and metric ownership. A reader should report missing or expired snapshots as `UNMEASURABLE`, never as zero. The design should distinguish producer counters from FastAPI stream counters and should retain existing timestamp fields unchanged.

For a genuine producer-to-Redis completion boundary, a future implementation would need a new separately named timestamp recorded after the Redis client operation returns, with documentation that this is client-call return, not necessarily server persistence acknowledgement. `published_monotonic_ns` must remain unchanged and retain its current meaning.

Browser telemetry, if later approved, would require a correlation identifier and timestamp fields carried in the existing stream envelope or a separate telemetry-only browser message. It must measure each boundary independently and must not infer render completion from WebSocket send completion. No browser telemetry is proposed for implementation in this audit.

## RISKS

- Telemetry writes on every tick could add Redis latency and violate the hot-path safety requirement; coalesced asynchronous snapshots avoid that risk.
- A shared counter using `INCR` on every tick would be cross-process but would add synchronous network work and is not acceptable for this path.
- Redis Pub/Sub is transient and cannot serve as a durable metric history; snapshots need TTL and explicit missing-data semantics.
- Monotonic clocks are suitable for elapsed intervals within the deployment assumption, but timestamps must identify their process and boundary.
- Telemetry must remain read-only with respect to strategy, risk, signal, order, position, and P&L code.
- The existing auth guard must remain unchanged. No `AUTOTRADE_API_KEY` was persisted or invented by this audit.

## WHAT IS ALREADY PROVEN

- Upstox authentication was previously observed as authenticated through the existing project path.
- Redis responded `PONG`; Django `:8002` and FastAPI `:8003` were healthy.
- Genuine changing NIFTY, SENSEX, and BANKNIFTY values were observed from the live Upstox-backed path.
- FastAPI diagnostics authentication works with the intentionally ephemeral process credential and fails closed without it.
- Existing shared Redis cache ages changed during the authorized diagnostic retry.
- No order placement, cancellation, modification, position action, AutoTrade, CopyTrade, FastExec, paper execution, strategy change, risk change, historical rewrite, or synthetic market tick was performed.

## WHAT REMAINS UNMEASURED

Producer-side counters as seen by FastAPI, shared publish failures, producer-to-Redis completion latency, Redis-to-FastAPI boundary latency, browser receive, React state update, rendered value, stale/recovery transitions, browser disconnects/reconnects, and queue depth remain unavailable or not implemented as classified above. No performance budget or broker-parity claim is made.

## API KEY AND SAFETY

The existing project expects `AUTOTRADE_API_KEY` from the process environment or, secondarily, a Django setting of the same name, as read by `fastapi_app/routers/autotrade_fast.py:_api_key_guard`. The repository `.env` and `settings.py` currently contain no configured value. No secret was printed, persisted, or added. `REAL_BROKER_CALLS=0` and `AI_CALLS=0` were explicitly set for safe checks; no trading or AI path was invoked.

## TEST RESULTS

- Read-only architecture and Redis key audit: **PASS**.
- FastAPI health: **PASS** - `{"ok":true,"redis":true,"version":"2.0.0"}`.
- Django check: **PASS** - no issues.
- Migration check: **PASS** - no changes detected.
- `git diff --check`: **PASS**.
- Prior focused contracts: **54 passed**.
- Prior full Python suite: **1498 passed**.
- Frontend TypeScript/build: **NOT_TESTED** - preserve deleted `frontend/` WIP.
- `REAL_BROKER_CALLS=0`: **VERIFIED**.
- `AI_CALLS=0`: **VERIFIED**.

## GIT STATUS

- Existing WIP preserved.
- No destructive Git command was used.
- Nothing staged: **0 staged paths**.
- No commit created.
- New audit report is untracked, as expected; it is not staged.

## FINAL STATUS

`REALTIME_OBSERVABILITY_AUDIT_COMPLETE`

This task was intentionally stopped before implementation. Cross-process telemetry is genuinely required for the missing measurements, but the brief requires a design-only audit and a stop before any implementation.
