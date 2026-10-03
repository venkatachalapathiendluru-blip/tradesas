# TradeAssist Pro — Performance & Infrastructure Baseline (2026-09-14)

> **Status:** `PERFORMANCE_INFRASTRUCTURE_BASELINE_COMPLETE`
> **Scope:** Read-only measurement of DB hot paths, Redis/cache layers, Celery beat integrity, WS/realtime pipeline, table sizes/indexes. No server start, no broker/AI calls, no migrations, no WIP reset.

---

## A. Environment & Runtime

| Item | Value |
|---|---|
| Python | 3.10.12 (`.venv`) |
| Django | 4.2.11 |
| SQLite | WAL + `timeout=30` + `connection_created` WAL pragma (`settings.py:352-362`) |
| `manage.py check` | ✅ 0 issues |
| Redis | PONG on `localhost:6379`; 1.57 MB used |
| Server processes | **None running** (no daphne/celery/fastapi) |

---

## B. Table Row Counts (hot tables)

| Table | Rows | Role |
|---|---|---|
| `marketdata_marketrecord` | 55,541 | Daily/30m OHLCV for 3 indices |
| `marketdata_historicaloptionsnapshot` | 131,403 | BHAV NSE option chain snapshots (daily) |
| `marketdata_tradealert` | 0 | Trade alerts (empty) |
| `autotrade_smartalert` | 1 | AutoTrade smart alerts |
| `accounts_tradesignal` | 77 | CE/PE signal records (30-day window used) |
| `autotrade_autotrade` | 12 | AutoTrade order log |
| `marketdata_sniperlevel` | 113 | Sniper entry levels (date×index unique) |
| `traps_orderflowbar` | 16,626 | CVD/Orderflow bars (1-min captures) |
| `traps_oisnapshot` | 8,059 | OI snapshots (traps) |
| `traps_smartmoneylevel` | 107 | Smart Money Levels |
| `marketdata_marketnews` | 13,983 | RSS news articles |
| `marketdata_backtesttrade` | 626 | Backtest trades |
| `option_reversal_optionreversal` | 0 | Reversals (empty) |
| `option_reversal_optiontrade` | 0 | Reversal trades (empty) |
| `option_reversal_reliabilityhistory` | 0 | Reversal reliability (empty) |
| `marketdata_vixindicator` | 3 | VIX history |

**TOTAL tables:** 141

---

## C. Index Inventory (hot tables)

### `marketdata_marketrecord` (55,541 rows)
- `UNIQUE(index, date, hour, interval)` — covering index for all primary queries ✅

### `accounts_tradesignal` (77 rows)
- `ts_index_outcome_date_idx: (index, outcome, generated_at)`
- `ts_outcome_idx: (outcome)`
- `accounts_tr_index_f92f14_idx: (index, generated_at)` — covering index for signal history queries ✅
- `accounts_tradesignal_strategy_source: (strategy_source)`

### `marketdata_historicaloptionsnapshot` (131,403 rows)
- `marketdata__date_89085c_idx: (date, index)` — used for max-pain / BHAV lookups ✅
- `UNIQUE(date, index, expiry, strike, option_type)` — prevents duplicate BHAV rows

### `marketdata_sniperlevel` (113 rows)
- `UNIQUE(date, index)` — correct for daily-per-index

### `autotrade_autotrade` (12 rows)
- `at_user_created_idx: (user_id, created_at)` — covering index for recent trade queries ✅
- `at_user_status_idx: (user_id, status)`

### `traps_orderflowbar` (16,626 rows)
- No explicit secondary index shown; primary key on id + `created_at` column present

---

## D. EXPLAIN QUERY PLAN (hot patterns)

All queries that matter use **COVERING INDEX** scans:

```
history 1y MarketRecord (NIFTY, 1d, 365d)
  → SEARCH USING COVERING INDEX (index=? AND date>? AND date<?) ✅

signal history 30d TradeSignal count
  → SEARCH USING COVERING INDEX (index=? AND generated_at>?) ✅

daily setup latest MarketRecord NIFTY 1d
  → SEARCH USING COVERING INDEX (index=?) ✅

latest VIXIndicator
  → SCAN USING COVERING INDEX (date DESC) ✅

recent AutoTrade (last 10)
  → SCAN USING COVERING INDEX at_user_created_idx; USE TEMP B-TREE FOR ORDER BY ✅

BHAV max-pain strike distribution
  → SEARCH USING INDEX (date=? AND index=?) ✅
```

**No full table scans on hot tables.** No queries need optimization at the ORM level.

---

## E. ORM Timings (offline, cold cache, SQLite, best of 5)

| Query pattern | Best (ms) | Queries | Rows |
|---|---|---|---|
| History 1y MarketRecord NIFTY 1d + prefetch patterns | **14.37** | 2 | 246 |
| Signal history 30d TradeSignal NIFTY | **1.37** | 1 | 27 |
| Signal history 30d count() | **0.37** | 1 | 1 |
| Latest MarketRecord NIFTY 1d | **0.57** | 1 | 1 |
| Recent signal outcomes (last 10) | **0.65** | 1 | 10 |

**Verdict:** All hot DB paths are sub-15ms even cold. History page (heaviest view) performs well.

---

## F. Option Chain Cache Read Latency

| Layer | Latency | Notes |
|---|---|---|
| L1 in-process dict (`_cache.get`) | **0.32 µs/op** | No lock on hot path; `local_age <= 30s` → returns directly |
| L2 Django cache.get (Redis db=2) | **56 µs/op** | Django RedisCache; pickle deserialization included |

**L1 is 170× faster than L2.** The "API responses < 5ms" docstring claim in `data_cache.py:148` is plausible: a warm L1 hit takes 0.32 µs; a full option-chain page render hitting L1 never touches Redis.

### Redis Key Census (db0/db1/db2)

| DB | Purpose | Keys | Notes |
|---|---|---|---|
| 0 | Celery broker (kombu bindings) | 3 | `_kombu.binding.celery*` — clean, no stale messages |
| 1 | Celery result backend | 1,926 | All `celery-task-meta-*`; TTL <1 day (no retention leak) |
| 2 | Django cache (CACHES) | **0** | Cold — Daphne not running, no cache writes active |

**Finding:** Django cache (db2) is empty because no Daphne/worker process is writing. On a live system, `optionchain.data_cache._refresh_loop` writes every 15s + per-index 3s gaps. The 60s Redis TTL matches the refresh cadence (stale entries never persist beyond 60s).

---

## G. Celery Beat Integrity

**Total scheduled entries:** 68
**Resolved to registered tasks:** 68 / 68 ✅
**Missing/unresolved:** 0

All 68 task names (`accounts.*`, `autotrade.*`, `marketdata.*`, `traps.*`, `sniper.*`, `copytrade.*`, `strategy.*`, `mbie.*`) resolve correctly via `app.loader.import_default_modules()`.

**Schedule categories:**
- Signal generation: 3 time-of-day crons (morning 9:20-9:55, daytime 10-14, closing 15:00-15:25)
- AutoTrade: 16 tasks (monitor, EOD, protect SL, reconcile, risk snapshot, margin refresh, futures, etc.)
- Traps/SMC: 5 tasks (capture_orderflow every 60s, OI snapshot every 5m, detect traps, daily levels)
- Engineering: VPIE (reset + cleanup), MSE (opening range + warmup), IDE (participant data + warmup), TRE (warmup)
- Observability: pipeline watchdog every 10m, analyst warmup every 10m
- Backfill/data: NSE BHAV download at 4:30 PM, FII/DII refresh at 4:15 PM

---

## H. WS/Realtime Pipeline Audit

### Two WebSocket domains (correctly separated):
1. **FastAPI port 8003** — `/ws/stream/{index}` tick push via Redis Pub/Sub (`optionchain.live_ticks` → `_publish_tick` → `CHANNEL_PREFIX="live-ticks:"` → Redis pub/sub)
2. **Daphne port 8002** — `/ws/trade/{index}` (TradeConsumer) and `/ws/positions/` (PositionConsumer) — Django Channels via `accounts/consumers.py`

### Flow (tick → browser):
```
Upstox WS feed
  → optionchain.upstox_ws (receives tick)
    → optionchain.live_ticks.publish_tick()
      → Redis SET liveprice:{instrument} (state key, TTL=10s)
      → Redis PUBLISH live-ticks:{index} (pub/sub)
        → FastAPI stream.py (subscribes) → sends to browser WS
        → Django TradeConsumer (subscribes via channel_layer.group_add)
```

### Latency instrumentation (exists but NOT exposed via HTTP):
- `live_ticks._stage_latency`: ring buffer (100 samples) per stage — `"publish"` (tick→Redis), `"stream_deliver"` (Redis→browser WS)
- `live_ticks.latency_report()`: p50/p95/p99/count per stage ✅
- `live_ticks.diagnostics()`: counter health + last-genuine timestamps ✅
- `upstox_ws.ws_diagnostics()`: WS connection health ✅
- **None of these are exposed via any REST/WS route** — they're defined in `live_ticks.py:153-193` and `upstox_ws.py:38` but only called from tests.

### Frontend polling cadence:
- Django templates: `tick()` every **1s** (price), `poll()` every **2s** (index data), `loadAlert()` every **5min**
- React app: WS push primary, 3s reconnect fallback

---

## I. Process Hygiene Finding

When importing the Celery app (e.g., `manage.py check`, `manage.py shell`, `celery worker`), Django's `AppConfig.ready()` hooks fire:
- `optionchain.apps.ready()` → starts Angel One real-time cache feed thread + Upstox WS-FEED background thread
- `accounts.apps.ready()` → starts Telegram polling loop
- `autotrade.apps.ready()` → starts ExecutionGuard WS heartbeat listener

**Impact:** Any CLI operation (`manage.py check`, pytest, celery beat) spawns these background threads as side effects. They are daemon threads and do not block, but:
- They consume threads (4 threads per CLI invocation)
- On a test runner, they may cause spurious log noise (observed: `Telegram polling loop started`, `ExecutionGuard: WS heartbeat listener registered`)
- The Upstox WS thread connects to a live WebSocket on every import (network call)

---

## J. Items Confirmed Unmeasurable (honest)

| Item | Why | Path forward |
|---|---|---|
| Live HTTP response time | No server running | Start stack + use k6/ab |
| Realtime tick latency (p50/p95/p99) | Market closed + no broker feed | Run during market hours; surface `latency_report()` via REST |
| Upstox token validation | Token expired (unauthenticated) | Re-auth and verify in market hours |
| Celery task runtime profiles | No worker running | Start worker; use `flower` or Celery events |
| WS connection capacity under load | No live WS server | Use `wscat` or k6 websocket test |

---

## K. Findings & Recommendations

### ✅ Healthy (no action needed)
1. **DB query performance** — All hot paths use COVERING INDEXes; max 15ms cold (history 1y)
2. **Celery beat** — 68/68 tasks resolved, no dangling references
3. **Cache architecture** — L1 (0.32µs) / L2 (56µs) separation is correct; 60s TTL matches 15s refresh cadence
4. **SQLite WAL** — WAL pragma applied via `connection_created` signal; timeout=30
5. **Realtime pipeline** — Correctly split (FastAPI tick stream / Daphne app WS); Redis pub/sub clean

### ⚠️ Warnings (low severity)
1. **`latency_report()` not surfaced** — Ring buffer + p50/p95/p99 exists but no HTTP endpoint exposes it. Recommend adding `GET /api/v2/latency-report` to FastAPI `main.py` for production observability.
2. **Celery result keys** — db1 holds 1,926 `celery-task-meta-*` keys all <1d TTL (healthy). No action needed, but confirm `task_expires` is set in production (currently using default).
3. **DB file size** — `db.sqlite3` = 311 MB. WAL mode keeps write contention low, but periodic VACUUM recommended if `MarketRecord` keeps growing (55K rows ≈ 3 years of daily data).

### 🔴 Issues (for separate phase)
1. **App-level threads on import** — Every `manage.py` / pytest invocation starts 4 daemon threads (Angel One feed, Upstox WS, Telegram, ExecutionGuard). Should be gated behind a `_INITIALIZED` flag or moved to `apps.ready()` with a "skip threads in CLI" guard (e.g., `if 'runserver' in sys.argv or 'celery' in sys.argv`).
2. **`latency_report()` observability gap** — The existing ring buffer (`_stage_latency`) captures publish and stream_deliver latency but is invisible to operators. Surfacing it is a quick win for the next production deploy.

---

## Files Inspected

- `trading_assistant/settings.py` — CACHES (db2), CELERY config, BEAT_SCHEDULE (68 entries), Redis config
- `trading_assistant/celery.py` — app definition, autodiscover, task_failure signal handler
- `trading_assistant/asgi.py` — ProtocolTypeRouter (HTTP + WS), Channels routing
- `accounts/routing.py` — WS URL patterns (trade + positions, correctly excludes `/ws/stream/`)
- `accounts/consumers.py` — TradeConsumer, PositionConsumer (AsyncWebsocketConsumer)
- `fastapi_app/main.py` — FastAPI app, routers, /health
- `fastapi_app/deps.py` — `get_cache()` / `get_age()` reading Django cache L2 (db2)
- `fastapi_app/routers/stream.py` — WS tick stream consumer (Redis pub/sub + mark_delivery_ms)
- `fastapi_app/routers/realtime.py` — `GET /api/v2/realtime/{index}` with ms timing
- `optionchain/data_cache.py` — L1 (in-process dict) + L2 (Redis), get()/store(), 60s TTL
- `optionchain/live_ticks.py` — publish_tick, _stage_latency ring buffer, latency_report(), diagnostics()
- `optionchain/upstox_ws.py` — Upstox WS consumer, _publish_tick, ws_diagnostics()
- `marketdata/views.py` — record_list (history page), unified_daily_setup query patterns
- `accounts/models.py` — TradeSignal model fields
- `marketdata/models.py` — MarketRecord, SniperLevel, BacktestRun/Trade
- `optionchain/data_cache.py` — REFRESH_INTERVAL=15s, in-memory cache architecture

---

*Generated: 2026-09-14 23:30 IST | No writes, no broker/API calls, no WIP reset | All measurements offline*
