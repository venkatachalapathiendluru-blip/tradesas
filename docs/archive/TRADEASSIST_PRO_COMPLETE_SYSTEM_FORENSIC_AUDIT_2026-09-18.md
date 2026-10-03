# TradeAssist Pro — Complete System Forensic Audit

**Session:** 2026-09-18, Asia/Kolkata  
**Mode:** Read-only forensic audit  
**Repository:** `/home/venkat/trade`  
**Branch:** `SD1`  
**Audit conclusion:** This document describes the current tree, current local database, and available prior evidence. It does not treat documentation or UI labels as proof of runtime behavior.

## 1. Executive Summary

TradeAssist Pro is currently a Django/Daphne trading dashboard with a parallel FastAPI read/realtime plane, a React/Vite client, a Redis-backed option-chain cache, Celery scheduling, rule-based/LLM advisory features, and a per-user AutoTrade boundary. It can generate persisted directional option signals, create paper trades, and—when a user is enabled and all fail-closed gates pass—submit live broker orders through adapters. It is not proven as a production-capacity 1,000-user system.

The most important current facts are:

- The active local runtime is **Django 4.2.11 + Daphne ASGI, FastAPI 0.115.0, Celery 5.3.4, Redis 6.0.16, React/Vite, SQLite WAL**. Active settings resolve to `DEBUG=True`, SQLite `/home/venkat/trade/db.sqlite3`, Redis `redis://localhost:6379/0`, `AI_PROVIDER=nvidia`, and `MARKET_DATA_PRIMARY=UPSTOX` (`trading_assistant/settings.py:13,99,299,376-416`).
- At audit time no Daphne, FastAPI, Celery, Vite, or Redis process was observable in this shell. Redis inspection was blocked by the sandbox socket permission, so current Redis key counts and runtime queue state are **UNMEASURABLE** here.
- The worktree was already dirty before this audit: 37 tracked files modified and 20 untracked files/reports in the observed status. No WIP was changed.
- The active SQLite database is 68 MB, in WAL mode, and contains 170 applied migrations. The current database has `traps.0005` and `traps.0006` applied. This reconciles the earlier 2026-09-18 “schema blocked” report with the later “active schema migration and capture restoration” report: the earlier defect is historical, not the current schema state.
- Current read-only row counts: `TradeSignal=33`, `AutoTrade=25`, `MarketRecord=6381`, `HistoricalOptionSnapshot=5246`, `MarketNews=692`, `OISnapshot=32658`, `OrderFlowBar=41752`, `CaptureSession=3`, `TradeMemory=23`.
- The canonical trading signal path is presently the master engine called by `accounts.signal_engine.generate_signals_now`; it persists `TradeSignal(strategy_source="TREND")` and dispatches paper trades for every saved CE/PE signal, while live AutoTrade dispatch is restricted to HIGH/MEDIUM confidence (`accounts/signal_engine.py:1399-1402,1680-1881`).
- News is not merely a UI feature: the keyword/RSS sentiment bundle modifies or blocks the legacy local signal engine (`accounts/signal_engine.py:688-719`), and the execution-intelligence layer reads `MarketNews` for safety blockers (`marketdata/execution_engine.py:187-253`). News therefore influences advisory/signal behavior today, although the master engine is the signal authority and the exact master-engine News dependency needs separate source confirmation.
- NVIDIA is an OpenAI-compatible provider adapter. It receives prompts only when callers invoke `analyze_with_fallback`; it has no tool, browser, search, order, or broker capability in this code. No NVIDIA call was made in this audit. The configured default is NVIDIA, but actual live usage is **UNMEASURABLE** without runtime/provider evidence.
- Realtime is implemented in code but not proven live in this session. Prior live-validation reports explicitly record zero genuine ticks during a closed-market/stack-down window, and all end-to-end latency stages were unmeasurable. The code has a Redis Pub/Sub FastAPI stream and a separate Django Channels stream. React keeps 2-second polling and also opens a WebSocket, so the current client is hybrid rather than pure push.
- The strongest scale risks are SQLite write contention, one-process producer assumptions, one Redis Pub/Sub connection per FastAPI WebSocket, duplicate realtime surfaces, many independently mounted 2-second React polling hooks, no demonstrated load test, no measured browser/render latency, and a development launcher that runs migrations at startup (`start_trading.sh:58-66`).
- Targeted safe tests run in this audit: **133 backend tests passed**, **43 frontend tests passed**. This is not a full-suite result and does not prove live broker, live feed, AI, or 1,000-user behavior.

## 2. Current Product Architecture

### 2.1 Actual topology

```text
Browser / React Vite client
  ├─ HTTP polling → FastAPI /api/v2/* → Redis/Django ORM/read services
  ├─ WebSocket → /ws/stream/{index} (FastAPI route in source; dev proxy not configured)
  └─ Django-rendered pages / Django APIs → Daphne 8002

Daphne 8002 / Django ASGI
  ├─ HTML/templates, auth, billing, dashboard, news, option chain
  ├─ Django Channels /ws/trade/{index}/ and /ws/positions/
  ├─ AppConfig.ready() starts the option-chain refresh and Upstox WS producer
  └─ ORM writes, Celery dispatch, signal and AutoTrade views

FastAPI 8003
  ├─ Redis-backed realtime/option-chain/safety/read APIs
  ├─ FastAPI WebSocket stream, one Pub/Sub object per connection
  └─ Fast execution endpoint for selected AutoTrade path

Redis
  ├─ Django cache / option-chain state / quote state
  ├─ Celery broker and result backend
  ├─ Channels layer
  ├─ Pub/Sub tick channels and locks/heartbeats
  └─ Diagnostics and freshness metadata

Celery worker + Beat
  ├─ signal generation/resolution
  ├─ market/news/trap/tape capture
  ├─ position monitoring and EOD close
  ├─ AI/MBIE sweeps and reports
  └─ maintenance/backtests/notifications

Broker boundary
  ├─ Upstox primary adapter
  ├─ additional adapters/configuration for Kite, Dhan, Fyers, Angel One, ICICI
  └─ broker calls only after readiness, quote, risk and idempotency gates
```

### 2.2 Responsibility classification

| Subsystem | Current classification | Evidence | Current behavior |
|---|---|---|---|
| Django/Daphne | ACTIVE | `trading_assistant/asgi.py:19-32`, `start_trading.sh:70-82` | Primary HTML/auth/ORM/Channels server. |
| FastAPI | ACTIVE | `run_fastapi.py:7-17`, `fastapi_app/main.py:28-75` | Read/realtime API and fast execution surface. |
| React/Vite | ACTIVE | `frontend/src/App.tsx:11-38`, `frontend/vite.config.ts:7-31` | `/app/*` client; Django routes remain active too. |
| Redis | REQUIRED | `settings.py:99-115,356-367` | Cache, broker, result, Channels and Pub/Sub. Runtime availability was not observable in this audit. |
| Celery | ACTIVE by configuration | `settings.py:468-853`, task decorators | Beat schedule contains signal, capture, monitoring and AI tasks. Worker runtime absent now. |
| `optionchain.data_cache` | ACTIVE producer/cache | `optionchain/apps.py:14-44`, `data_cache.py:191-272,402-515` | L1 process cache plus Redis L2; refresh fallback chain. |
| Django Channels | ACTIVE/supporting and duplicate | `accounts/routing.py:9-10`, `upstox_ws.py:589-680` | Tick/position push path exists beside FastAPI WS. |
| Master signal engine | CANONICAL TRADING PATH | `accounts/tasks.py:12-23`, `accounts/signal_engine.py:1399-1402` | Generates persisted TREND signals. |
| Secondary engines | SUPPORTING/RESEARCH | `marketdata/secondary_signal_tasks.py:226-490`, schedule | Persist signals, UI/research; no normal AutoTrade dispatch from the secondary task. |
| AutoTrade | ACTIVE but not live-proven | `accounts/signal_engine.py:1836-1877`, `autotrade/tasks.py:361-840` | Paper and guarded live branches. |
| TradeMemory | SUPPORTING | `autotrade/trade_memory_bridge.py`, `mbie` models | Execution/outcome memory exists; current count is small. |
| News | ACTIVE | `marketdata/news_engine.py:31-83,599-700` | RSS ingestion, keyword sentiment, DB/cache, UI and signal/intelligence consumers. |
| NVIDIA AI | CONFIGURED ADVISORY PROVIDER | `settings.py:295-309`, `ai_provider.py:231-273` | Provider adapter; live use not proven. |

## 3. End-to-End Runtime Flow

### 3.1 Live tick to screen

The code path is:

```text
Upstox WebSocket / REST refresh
  → optionchain.upstox_ws callbacks and/or data_cache._refresh_one()
  → normalized option-chain payload in process-local _cache
  → Django Redis cache key raw:{INDEX} / timestamp
  → changed-price publish through _publish_tick / live-ticks channel
  → FastAPI stream subscribes and sends JSON to each connected client
  → React query cache is surgically patched for ltp frames
```

Evidence: producer startup is Daphne-only (`optionchain/apps.py:14-29`); provider order and Upstox/Angel/synthetic fallback are in `optionchain/data_cache.py:402-515`; L1/L2 writes and change fan-out are in `data_cache.py:191-244`; FastAPI subscribes to one index channel per WebSocket (`fastapi_app/routers/stream.py:33-105`); React patches only changed chain rows (`frontend/src/api/realtime.ts:36-65`).

The actual browser path is not fully proven. React connects to `ws(s)://<current-host>/ws/stream/{index}` (`frontend/src/api/realtime.ts:29-34`), while `frontend/vite.config.ts` has HTTP proxies for `/api/v2` and Django paths but no `/ws` proxy. The FastAPI WebSocket is on port 8003 and Django Channels is on 8002. Therefore the development-client WebSocket route is a current **CONFIRMED_DEFECT / P1 candidate** unless another reverse proxy supplies the missing `/ws` routing.

### 3.2 Market state to signal

```text
cache/provider inputs
  → master_signal_engine.generate_trade_signal_for_index(index)
  → directional/no-trade/confidence/option levels
  → confidence floor, reversal guard, dedup and atomic save
  → TradeSignal(strategy_source="TREND")
  → paper_trade_signal.delay() for every CE/PE
  → execute_auto_trade.delay() only for HIGH/MEDIUM
```

The outer task is scheduled every five minutes in market hours (`settings.py:480-529`, with adjacent rapid-move watchdog). It calls the master engine (`accounts/signal_engine.py:1399-1402`), blocks missing/no-trade signals (`:1417-1435`), applies a confidence floor (`:1670-1678`), uses an atomic dedup query (`:1680-1704`), captures immutable quote/contract identity (`:1748-1821`), and dispatches execution (`:1836-1877`).

### 3.3 Signal to execution

Live execution is not a direct broker call from the signal task. It is Celery-dispatched, per-user execution. `_execute_for_user()` applies live freshness/circuit-breaker gates, profile risk limits, index/min-confidence checks, risk-based lot sizing, per-user lock/dedup, readiness, instrument-key, live quote, broker-token and margin checks (`autotrade/tasks.py:384-643`). The current live path creates a durable intent before BUY (`:645-716`), marks ambiguous broker submission UNKNOWN without retrying (`:724-741`), persists broker acceptance (`:755-776`), places broker SL immediately, and force-closes if SL placement fails (`:778-828`).

The user-facing manual/webhook/fast routes are separate execution surfaces and must not be considered equivalent to the canonical signal path. `autotrade/api_views.py` contains login-protected execution endpoints and a CSRF-exempt token webhook (`:1570-1668`); the webhook path is a separate authority surface and its security is weaker than the normal authenticated path.

## 4. Planned vs Implemented Reconciliation

The following are reconciled against current source plus existing reports. “Implemented” means code and current state support the intended behavior; it does not mean live production proof.

| Planned change / source | Status | Evidence and current result |
|---|---|---|
| Canonical TREND/master signal authority (`TRADEASSIST_PRO_CANONICAL_IMPLEMENTATION_2026-09-14.md`, `...SIGNAL_AUTHORITY...2026-09-15.md`) | PARTIALLY_IMPLEMENTED | Master engine is called by `accounts.signal_engine` and normal auto-dispatch is TREND-only (`accounts/signal_engine.py:1399,1690,1859`). Secondary engines still persist `TradeSignal` rows and many legacy producers/routes remain. Universal precedence across every UI/research path is not proven. |
| Secondary-signal execution boundary | IMPLEMENTED for the documented normal dispatch path | `accounts/tasks.py:30-46` filters `strategy_source="TREND"`; secondary task creates supporting/research rows (`marketdata/secondary_signal_tasks.py:171-226,490+`). Manual APIs can accept strategy source and are separate paths. |
| Immutable signal outcome/option identity (`...OUTCOME_CONTRACT_AND_OPTION_IDENTITY_2026-09-17.md`, `...IMMUTABLE_SIGNAL_CONTRACT...`) | IMPLEMENTED in current code/schema | `TradeSignal` receives expiry, instrument key, exchange, lot, quote timestamp/age/source (`accounts/signal_engine.py:1748-1821`); active DB has current migrations and identity tables. |
| Real accepted entry quote and quote provenance | PARTIALLY_IMPLEMENTED | Paper/live entry code records actual/live quote metadata (`autotrade/tasks.py:492-548,688-716`); trigger quote is retained in Redis with finite TTL, so historical trigger-level reconstruction remains limited. |
| Durable BUY intent/idempotency | IMPLEMENTED in the normal `execute_auto_trade` path | Durable `AutoTrade` row precedes BUY, Redis claim prevents concurrent duplicate submissions, ambiguous submissions become UNKNOWN (`autotrade/tasks.py:645-776`). Fast path was formerly broken according to earlier audit; current signature now accepts `idempotency_key` (`autotrade/services/fast_orders.py:806-851`) and the old mismatch is no longer present in current source. |
| T1 partial exit, broker-confirmed fill, SL resize, cost-plus trail | IMPLEMENTED in current code, live unproven | `_handle_live_t1_exit`, `_confirm_t1_fill`, `_resize_sl_after_t1`, `_book_second_half` (`autotrade/tasks.py:1297-1438`). It only books P&L after confirmed fill facts and resizes the passive SL. |
| Feed/provider health and failover | PARTIALLY_IMPLEMENTED | Provider manager, freshness, watchdog, heartbeat, generation guard and Upstox→Angel→synthetic code exist (`optionchain/data_cache.py:402-515,1020-1147,1404-1427`). Angel live WebSocket is not implemented; prior report says no live failover/recovery validation. |
| Single producer / startup side-effect separation | IMPLEMENTED in code, operationally fragile | `startup_context` gates AppConfig side effects and FastAPI sets `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS` (`fastapi_app/main.py:19-26`, `optionchain/apps.py:14-23`). `start_trading.sh` still performs migrations on startup (`:58-66`) and embedded `worker -B` remains topology-sensitive. |
| Live tick Redis/Pub/Sub latency instrumentation | PARTIALLY_IMPLEMENTED | `optionchain/live_ticks.py` has process-local ring diagnostics according to prior report; FastAPI marks Redis→delivery latency (`fastapi_app/routers/stream.py:80-86`). No current HTTP latency report endpoint or live samples were available. |
| CAI/historical option and tape capture foundation | IMPLEMENTED in code and current schema; live completeness varies | Provenance, stale/synthetic rejection, dedup, session coverage and capture tasks exist (`traps/cvd_engine.py`, `traps/oi_flow.py`, `traps/session_coverage.py`, schedule `settings.py:818-853`). Current counts prove stored rows, not uninterrupted current-session completeness. |
| PostgreSQL production migration | DOCUMENTED_ONLY / FUTURE | Settings refuse SQLite in non-debug production (`settings.py:383-388`) and Docker defines PostgreSQL, but active settings/database are SQLite and no production PostgreSQL runtime was observed. |
| News page and sentiment integration | IMPLEMENTED | RSS fetch/classification/cache/DB/UI exist (`marketdata/news_engine.py:31-83,599-700`). News score modifies or blocks the local signal path (`accounts/signal_engine.py:688-719`). |
| NVIDIA provider integration | IMPLEMENTED as adapter/configuration; runtime usage UNMEASURABLE | `NVIDIAProvider` uses OpenAI-compatible chat completion (`marketdata/services/ai_provider.py:231-273`); no call was made in audit and no live metrics prove use. |
| React WS push plus polling fallback | PARTIALLY_IMPLEMENTED | App mounts `useRealtimeStream` (`frontend/src/App.tsx:11-14`), but many components independently mount 2-second `useRealtime` (`frontend/src/api/realtime.ts:7-16`) and `/ws` is absent from Vite proxy. |
| 1,000-user readiness | NOT_IMPLEMENTED / UNMEASURED | No load test, capacity test, or measured concurrency evidence found. |

## 5. Stop-Loss / Position Behavior

### 5.1 What is implemented

- A live trade stores signal/planned entry, SL, target, actual accepted quote metadata, and broker order IDs (`autotrade/tasks.py:692-716,755-790`).
- Position monitoring obtains LTP plus quote metadata; missing LTP returns without closing (`autotrade/tasks.py:1635-1640`). This is fail-safe for avoiding fabricated exits but creates an unmanaged-position window if broker-side protection is absent or stale.
- T1 handling is broker-confirmed. It submits one half exit, verifies status/fill, books actual fill price, sets `trailing_sl_price=entry*1.05`, then resizes the passive SL to remaining quantity (`autotrade/tasks.py:1342-1438`).
- Continuous post-T1 trail is represented by `trailing_sl_price` and protector/recreate logic. The current source supports a moving stop; a target is not dynamically increased by market direction in the normal AutoTrade monitor.
- EOD close and reconciliation tasks exist (`autotrade/tasks.py:2341+`, `autotrade/execution_tasks.py:45-214`, `autotrade/services/position_reconciler.py:98-223`). Live broker correctness remains unproven.

### 5.2 Answers to the planned behavior questions

| Question | Current answer | Evidence/status |
|---|---|---|
| What triggers SL? | Normal monitor compares live/paper LTP with stored/trailing SL; broker-side SL is placed immediately for live trades. | `autotrade/tasks.py:1635+`, `:778-828`; IMPLEMENTED, live UNMEASURABLE. |
| Planned or actual execution basis? | Paper trades use live LTP when available and can rescale levels; live intent stores planned levels but also records accepted quote facts. | `autotrade/tasks.py:492-536,688-716`; PARTIALLY_IMPLEMENTED because exact broker fill vs planned entry reconciliation is not uniformly demonstrated. |
| Can SL move? | Yes after confirmed T1 to entry + 5%; further trailing/protector code exists. | `autotrade/tasks.py:1325-1339`; IMPLEMENTED in code. |
| Can target move? | No normal evidence of a moving target; targets are persisted values. T1/T2 are exit conditions, not market-adaptive target generation. | `accounts/signal_engine.py:1712-1821`, `autotrade/tasks.py:1635+`; INFO. |
| Does market up/down cause acceptance/rejection? | Entry acceptance is governed by signal/quote/risk gates and, in newer execution-intelligence paths, trigger confirmation. There is no single universal “market up/down acceptance” contract across all entry surfaces. | `marketdata/execution_engine.py:304-378`, `autotrade/services/quote_gate.py`, manual APIs; PARTIALLY_IMPLEMENTED. |
| Can position remain open after a planned condition? | Yes: missing LTP returns; ambiguous broker fills become UNKNOWN; T1 waits for fill verification; a target trigger does not by itself prove fill. | `autotrade/tasks.py:1342-1438,1635-1640`; IMPLEMENTED safety behavior, operational risk. |
| Rapid move behavior? | Broker SL is intended to protect; monitor polling and broker execution can lag. No measured slippage/queue/backpressure data exists. | `autotrade/tasks.py:778-828`; UNMEASURABLE. |
| Feed outage? | Fresh quote gates block new live entries; monitor can return without exit if no LTP; existing broker SL should remain protective, but no-SL/NRML or broker divergence can leave risk. | `autotrade/services/quote_gate.py`, `autotrade/tasks.py:1635-1640`; PRE_EXISTING_RISK. |
| Restart behavior? | Redis-backed cache/locks/intent fields persist where configured; process-local producer buffers/ring latency state do not. Broker reconciliation tasks exist but runtime recovery is not proven. | `data_cache.py:171-188`, `autotrade/services/*reconcil*`; PARTIALLY_IMPLEMENTED. |
| Broker/internal divergence? | UNKNOWN submissions are marked for reconciliation; explicit position reconciliation exists. No live broker evidence was permitted. | `autotrade/tasks.py:724-741`, `position_reconciler.py`; UNMEASURABLE. |

AI and News are not allowed by the normal code path to place/modify/cancel orders or set broker SLs. AI generates text/advice; News can affect signal/intelligence filters, but not broker execution directly.

## 6. Signal Generation

### 6.1 Actual dependency chain

The outer signal task uses the master signal engine. The older local code remains present and still contains its own PCR/indicator/vote/news logic. The current path therefore has a canonical dispatcher with legacy/supporting code still callable from views/tests.

| Component | Signal direction | Confidence | Entry | SL | Target | Quantity | Execution |
|---|---:|---:|---:|---:|---:|---:|---:|
| Master signal engine | YES | YES | YES | YES | YES | Indirect via execution sizing | YES through TREND dispatch |
| `accounts.signal_engine` legacy/local vote logic | YES in its own computation | YES | YES | YES | YES | No direct quantity | Its `generate_signals_now` is the dispatcher, so it participates in the canonical save path |
| News keyword score | YES/blocks local CE/PE | YES via adjustment | No direct | No direct | No direct | No | Indirect through signal eligibility |
| VIX/PCR/OI/EMA/RSI/time/event gates | YES | YES | Indirect | Engine formula | Engine formula | No | Indirect |
| `buyer_setup` / execution-intelligence | Advisory entry state and trigger | Confidence threshold used in trigger | YES for trigger plan | YES in trigger plan | YES in trigger plan | No | Not the normal `TradeSignal → execute_auto_trade` authority |
| SCALP / VOLPROFILE / SMARTMONEY / NIGHTPLAN | Supporting/research rows | Supporting | UI/own plan | Own plan | Own plan | No normal canonical dispatch | Not from standard signal dispatcher |
| HARMONICS | Research signal | Own | Own | Own | Own | No | No standard canonical dispatch |
| Sniper | Confidence/input support | YES when master consumes it | May influence selection | No direct evidence | No direct evidence | No | Indirect |
| Trap/SMC/CVD/GEX/orderflow | Supporting intelligence/UI; consumed by execution-intelligence and secondary engines | Sometimes | Sometimes in supporting plans | No universal direct path | No universal direct path | No | No standard direct order dispatch |
| News/AI text output | News can change signal score/block local path; AI text is explanatory/advisory | AI not authoritative | No | No | No | No | No |

### 6.2 Entry identity

The current signal save path captures expiry, per-side instrument key, exchange segment, DB lot size, quote observation time, quote age, and source. This is a genuine implementation, not just a similarly named field. The live-premium anchoring block rescales levels when engine premium differs materially from accepted live LTP (`accounts/signal_engine.py:1705-1746`).

### 6.3 Outcome semantics

Current documented/implemented resolution is `WIN_T2`, `WIN_T1`, `LOSS`, `EXPIRED`, `PENDING`; EXPIRED is retained as resolved non-win/non-loss rather than treated as a loss. This is supported by current models/tasks and the 2026-09-18 outcome-contract report. The current local database has only 33 TradeSignal rows, so statistical claims about product quality are not production evidence.

## 7. Canonical Signal Authority

Current classification:

- **Canonical trading source:** master engine output persisted through `accounts.signal_engine.generate_signals_now`, with `strategy_source="TREND"` and normal live AutoTrade dispatch.
- **Supporting:** SCALP, VOLPROFILE, SMARTMONEY, NIGHTPLAN, and secondary trap/orderflow engines. They can persist signal-like records and influence UI/intelligence, but standard outer dispatch filters TREND.
- **Research:** HARMONICS, Reversal/PRI and multiple strategy/backtest plugins. They have their own pages/models and are not shown to be the normal broker-authority source.
- **Legacy/duplicate:** `accounts/signal_engine.py` itself declares a deprecated module at the top, but the same file still contains the active `generate_signals_now` dispatcher. This is a naming/ownership hazard, not proof that it is dead.

### Execution paths found

1. `accounts.generate_trade_signals` → `generate_signals_now` → `paper_trade_signal.delay()` for CE/PE → `execute_auto_trade.delay()` for HIGH/MEDIUM (`accounts/tasks.py:12-68`, `accounts/signal_engine.py:1836-1877`).
2. FastAPI `POST /api/v2/autotrade/execute` → `FastExecEngine.execute_all_users` (`fastapi_app/routers/autotrade_fast.py:80-148`, `autotrade/services/fast_orders.py:806-915`).
3. WebSocket trigger path → FastExecEngine (`autotrade/services/ws_trigger.py:217+`).
4. Authenticated Django manual execution endpoints (`autotrade/api_views.py:1000-1162` and related views).
5. CSRF-exempt token webhook path (`autotrade/api_views.py:1570-1668`).
6. Other strategy deployment/futures paths in `strategy/algo_engine.py` and `strategy/deployment_engine.py` can create strategy trades; they are not the same authority contract as TREND.

**Finding:** supporting signals do not appear to be dispatched by the standard signal task because it explicitly filters TREND. However, multiple manual/strategy/webhook surfaces exist. The statement “supporting engines can never execute” is therefore not globally proven; it is true only for the canonical dispatcher. Status: **PARTIALLY_IMPLEMENTED / P1 boundary risk**.

## 8. Execution Boundary

The boundary is materially safer than the older reports describe: durable intent precedes broker BUY, ambiguous submissions are not retried, live-readiness fails closed, quote provenance is checked, and broker-side SL failure attempts immediate market close. These are code-level protections, not live proofs.

The boundary is not singular. FastExec, manual APIs, webhook execution, futures strategy deployment, and copy-trading coexist. The principal risks are:

- Separate paths may not share every guard or canonical identity field.
- The CSRF-exempt token webhook has token-only authentication and no signature/rate-limit evidence at `autotrade/api_views.py:1570-1668`.
- Broker state and internal state can diverge after network ambiguity; reconciliation exists but was not live-tested.
- A missing quote causes monitor return rather than a synthetic close (`autotrade/tasks.py:1635-1640`).
- Execution quantity is risk-sized (`autotrade/tasks.py:417-450`), while manual/other strategy surfaces may have different sizing semantics.

## 9. Market Data / Realtime

### 9.1 Providers

| Provider | Role | Current evidence | Failure/fallback |
|---|---|---|---|
| Upstox | Primary option chain/market quotes and broker | `settings.py:126-129`; `data_cache.py:480-508`; `upstox.py` | OAuth token cache, provider health/failover. |
| Angel One | Market-data fallback and broker adapter | `data_cache.py:509+`, `optionchain/angelone.py`, broker adapter | REST/session fallback; live Angel WS not implemented per prior report. |
| yfinance | Historical/off-market fallback/backtest/global data | many call sites, e.g. `marketdata/views.py:728-729` | Thread deadlines in some paths; can be slow/external. |
| NSE/BSE/Groww/Sensibull-like endpoints | Option/OI/news/auxiliary data | `optionchain/services.py`, `accounts/groww_data.py`, `marketdata/external_feeds.py` | Mixed timeouts/failure handling; provider ownership is not universal. |
| RSS feeds | News ingestion | `marketdata/news_engine.py:31-83` | DB fallback and neutral score on failure. |

### 9.2 Realtime architecture findings

- The option-chain cache refresh loop is one daemon producer per Daphne process, with generation guards and watchdog state (`data_cache.py:1202-1427`).
- `_store()` writes the whole payload to L1 and Redis and publishes changed spot/CE/PE values (`data_cache.py:191-244`). This is not a per-tick DB write in the normal cache path.
- VPIE performs Redis ZSET/HASH operations per index tick (`marketdata/services/volume_profile_engine.py:187-243`), so “no per-tick DB” is true for that component but Redis writes are still per tick.
- FastAPI creates a Redis client and Pub/Sub object for each WebSocket (`fastapi_app/routers/stream.py:43-55`). At 1,000 users this is approximately 1,000 Pub/Sub subscriptions, not one shared server-side subscription.
- The FastAPI stream recovers current state by `SCAN` over `STATE_PREFIX*` on each connection (`stream.py:57-67`). This is bounded only by current Redis key population and is not a shared snapshot.
- There is a separate Django Channels path whose payload shape is `type="ticks"` and whose publisher batches at 250 ms (`optionchain/upstox_ws.py:589-680`). FastAPI/React expects `type="ltp"` (`frontend/src/api/realtime.ts:38-40`). These are duplicate, divergent realtime contracts.
- React uses polling and WS simultaneously. Each mounted `useRealtime()` creates a React Query observer with a 2-second refetch interval; many widgets/pages call it. Depending on React Query deduplication and query keys, this is shared within one browser for the same key but still creates a large number of observers and can request each selected index repeatedly across active pages.
- No current evidence proves authenticated browser WS delivery, dropped-message behavior, queue saturation, or browser render cadence.

## 10. Latency Measurements

No fabricated latency is reported.

| Segment | Instrumentation/code | P50 | P95 | P99 | Sample count/period | Status |
|---|---|---:|---:|---:|---|---|
| Provider → application | Upstox diagnostics/freshness metadata, no complete arrival histogram | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | No genuine tick window in current audit; prior report says market closed | UNMEASURABLE |
| Application → Redis | Process-local `live_ticks` ring/diagnostic claim in prior report; no exposed live sample | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | None available | PARTIALLY_MEASURED in code |
| Redis → FastAPI | Pub/Sub receive path; no separately persisted histogram | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | None | UNMEASURABLE |
| FastAPI → WebSocket | `mark_delivery_ms()` calculates publish-monotonic-to-send timing (`stream.py:80-86`) | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | No live stream samples | PARTIALLY_MEASURED in code |
| WebSocket → browser | No browser receipt/render telemetry | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | None | NOT_MEASURED |
| Browser → rendered UI | No render latency instrumentation | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | None | NOT_MEASURED |
| FastAPI request | Route-local `perf_counter` in realtime/war-room routes | No aggregate | No aggregate | No aggregate | Runtime logs not available | PARTIALLY_MEASURED |
| Signal generation | Logging/task duration not persisted as a distribution | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | No active worker | NOT_MEASURED |
| AI latency/failure | Provider returns errors to caller; no production metric | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | AI calls intentionally not made | NOT_MEASURED |
| Broker latency | FastExec has local `latency_ms` field, but no real broker calls allowed | UNMEASURABLE | UNMEASURABLE | UNMEASURABLE | 0 calls this audit | UNMEASURABLE |

Prior reports `TRADEASSIST_PRO_MARKET_DATA_LIVE_VALIDATION_2026-09-16.md` and `FINAL_PRE_LIVE_VERIFICATION_2026-09-12.md` explicitly record zero genuine ticks/no live latency for their validation windows. Their mocked tests are not live latency evidence.

## 11. 1,000 User Readiness

There is no load test. The following is an engineering analysis, not a capacity claim.

| Scenario | Classification | Evidence/risk | Priority |
|---|---|---|---|
| 1,000 HTTP users | CALCULABLE risk, capacity UNMEASURABLE | Single local Daphne launcher; sync Django views include ORM/external-data paths. No worker count/load evidence. | P1 |
| 1,000 WebSockets | CALCULABLE risk, capacity UNMEASURABLE | One FastAPI Redis client/Pub/Sub per connection (`stream.py:43-55`); separate Channels path. | P0/P1 |
| Same index identical ticks | Architecture can share Pub/Sub channel but each client still reads/sends separately | Redis channel fanout is shared by channel name, but serialization/send work repeats per client. | P1 |
| 1,000 option-chain users | UNMEASURABLE | Full option payload is cached, but clients poll and/or recover state; no payload-size/CPU/bandwidth measurements. | P1 |
| Personalized data | UNMEASURABLE | Auth/tenant isolation exists in many Django endpoints, but all new WS/AI paths are not proven tenant-isolated. | P1 |
| 1,000 signal requests | High risk | Signal generation is Celery/DB heavy and not an HTTP request in the normal path; repeated UI reads can recompute/assemble expensive state. | P1 |
| Dashboard refresh | High risk | Many `useRealtime()` consumers with 2-second polling; Django and FastAPI endpoints coexist. | P1 |
| Celery workload | UNMEASURABLE | Large schedule, one embedded worker+beat local launcher, no active worker/queue metrics. | P0/P1 |
| Redis connections | High risk | Per-WS client/Pub/Sub plus Django cache, Celery, Channels and producer clients. | P1 |
| SQLite writes | Known limit | WAL and 30-second busy timeout help (`settings.py:402-416`), but captures, signals, outcomes, AutoTrade and news write concurrently. | P0 before production |
| PostgreSQL readiness | Mostly designed, not active | Docker/settings support PostgreSQL, but active local DB is SQLite and production runtime was not observed. | P0 before production |
| Browser CPU/rendering | UNMEASURABLE | Option chain and many widgets patch/poll; no browser profiling. | P2 |

**Conclusion:** “Supports 1,000 users” is not established. The architecture has useful scale primitives—shared Redis state, a separate FastAPI plane, bounded producer/watchdog logic, and PostgreSQL configuration—but requires PostgreSQL, shared connection/fanout management, measured worker topology, and load/soak validation before such a claim.

## 12. Database

### 12.1 Current state

SQLite is active, 68 MB, WAL mode, with 170 applied migrations. Django config sets a 30-second busy timeout and `synchronous=NORMAL` (`settings.py:395-416`). This is reasonable for local development and small single-host workloads, but it is not production-safe for many concurrent writers.

Hot/important current row counts:

| Table/model | Rows |
|---|---:|
| `accounts.TradeSignal` | 33 |
| `autotrade.AutoTrade` | 25 |
| `marketdata.MarketRecord` | 6,381 |
| `marketdata.HistoricalOptionSnapshot` | 5,246 |
| `marketdata.MarketNews` | 692 |
| `traps.OISnapshot` | 32,658 |
| `traps.OrderFlowBar` | 41,752 |
| `traps.CaptureSession` | 3 |
| `mbie.TradeMemory` | 23 |

The model layer has many indexes, including hot AutoTrade/user/status indexes and market/trap date/index indexes (`autotrade/models.py:526-532`, `marketdata/models.py:321-324,1057-1060`, `traps` migrations). The current counts are not yet large enough to prove query performance.

### 12.2 Risks

- SQLite serializes writes even with WAL; signal generation, trap capture, news ingestion, outcome resolution, AutoTrade monitor, and user writes can contend.
- `select_for_update()` falls back silently in SQLite in current execution code (`autotrade/tasks.py:459-465`), weakening concurrency guarantees.
- Many views perform ORM reads plus external network calls; the single request can hold application resources while waiting.
- Unbounded or repeated ORM patterns remain in the large `marketdata/views.py` surface; a full query-profile run was not performed because it would require active runtime and should not mutate state.
- Current migration state is now applied for the observed traps identity migrations, but the report history proves schema-state drift occurred; deployment must validate `migrate --check` before capture starts.

### 12.3 Required production direction

PostgreSQL is required before a 1,000-user production claim. Connection pooling/limits, transaction boundaries, query plans, retention/partitioning strategy for tape tables, and load-tested indexes remain future work. No migration was run by this audit.

## 13. Redis

Configured namespaces and uses found in code include:

- Django cache database 2 by default (`settings.py:105-115`)
- Celery broker database 0 and result database 1 (`settings.py:99-103`)
- option-chain raw state and timestamps (`data_cache.py:191-244`)
- `liveprice:{instrument}` and `live-ticks:{index}` according to provider/live-tick code and prior reports
- `optchain:health` heartbeat (`data_cache.py:1051-1102`)
- execution idempotency claims and locks
- VPIE ZSET/HASH keys (`volume_profile_engine.py:105-243`)
- Channels layer keys
- diagnostics/debug publication keys

Payload TTLs are present for option cache (60 seconds plus timestamp), heartbeat (90 seconds), and live quote paths (prior report states 120 seconds). Exact current key count, memory, payload sizes, Pub/Sub subscriber count, and queue depth were **UNMEASURABLE** because Redis socket access was blocked and no server process was observed.

The highest structural risk is connection/key duplication: each FastAPI WebSocket creates its own Redis client and Pub/Sub object, while Django cache, Celery, Channels, producer threads and AI/other services also connect. A 1,000-user deployment needs measured Redis memory/connection limits and a shared fanout architecture.

## 14. Celery / Background Jobs

The schedule is broad and active in configuration. Key jobs include:

- Signal generation every five minutes, rapid-move watchdog every minute.
- Signal outcome tracking every five minutes and resolution at 15:35.
- AutoTrade position monitor every minute, conditional orders every minute, EOD close at 15:28, reconciliation/fill tasks.
- News refresh every seven minutes.
- Realtime AI sweep every minute during market hours (`mbie/tasks.py:35-40`), gated by material-change logic in the intelligence plane.
- Trap/CVD/OI capture every minute/five minutes, detector every two minutes, session coverage at 15:40.
- Backtests, BHAV download, FII/DII, reports, backups, ML retraining and other research tasks.

The normal task decorators now use `acks_late=True` for signal/monitor tasks in current code (`accounts/tasks.py:12`, `autotrade/tasks.py:72,1045`), but the topology still uses an embedded `worker -B` in `start_trading.sh:91-94`. No active worker count, queue depth, duration histogram, retry backlog, or overlap measurement was available.

Risk classifications:

- **P0:** one local embedded worker/beat topology and SQLite writes are unsuitable as an unvalidated production topology.
- **P1:** external/network-heavy tasks, backtests, news/RSS, yfinance and AI can occupy workers; no task time limits were found in the earlier reconciliation report.
- **P1:** duplicate Beat is guarded in the current launcher, but alternate `start_celery.sh` and container deployment use different topology; operator discipline is still required.
- **P2:** many research/warmup tasks create broad schedule load and should be separately queued/limited before scale.

## 15. Django / FastAPI

The separation is directionally sound but incomplete:

- Django owns templates, auth, billing, most business logic, signal generation, ORM, legacy APIs and Channels.
- FastAPI owns newer realtime/read APIs and FastExec.
- Both expose overlapping realtime/option-chain/read concepts. `fastapi_app/routers/realtime.py` explicitly says it serves the same data as Django `/marketdata/api/realtime/` (`:1-4`), and React calls FastAPI polling while Django routes remain active.
- Django Channels has `/ws/trade/{index}`; FastAPI has `/ws/stream/{index}`. Payload types differ (`ticks` vs `ltp`).
- `optionchain.data_cache` is the intended producer owner, but provider readers and fallback calls also exist across services/views.
- The `marketdata/views.py` module is extremely large and contains HTML, APIs, external data, caching, signal/UI assembly and legacy compatibility redirects. This is active but high-coupling.

Classification: **ACTIVE + SUPPORTING + DUPLICATE**, not a clean boundary. No deletion or redesign was performed.

## 16. React Frontend

The React client uses React Query for server state and Zustand for selected index/theme (`frontend/src/store/index.ts:17-36`). The App mounts one stream hook, but many components call the 2-second polling hook. The WebSocket surgically patches cached spot/chain rows (`frontend/src/api/realtime.ts:36-65`) and reconnects every 3 seconds with no exponential backoff/cap (`:69-77`).

Current concerns:

- Missing Vite `/ws` proxy for the FastAPI stream in the development proxy configuration.
- Polling remains active even when WS is connected; this is a safety fallback but increases traffic.
- The reconnect timer is not cleared/capped on repeated close cycles; prior audit classified this as a reconnect hammer.
- Option chain uses array mapping for each patch (`realtime.ts:48-64`), and complex pages mount many widgets; browser render cost is unmeasured.
- Frontend tests are strong for tested components but do not prove authenticated end-to-end WS delivery or browser performance.

## 17. News

The News page is dynamic, RSS-backed and cached. `marketdata/news_engine.py` defines ten public RSS feeds (`:31-83`), fetches/classifies articles, computes sentiment/high-impact alerts, caches the bundle (`:599-653`), and can persist deduplicated articles (`:667-700`). Celery prewarms it every seven minutes (`settings.py` schedule near the top). Database fallback uses recent `MarketNews` rows when RSS fails (`news_engine.py:611-639`).

News currently influences trading-related behavior:

- The local signal path reads `get_news_sentiment_score()` and applies a directional adjustment/block (`accounts/signal_engine.py:688-719`).
- `marketdata.execution_engine.detect_news_impact()` reads recent `MarketNews` and can create `NewsMarketImpact`/`VolatilityEvent` when persistence is enabled (`:187-253`).
- FastAPI realtime/option-chain phase-2 assembly calls `detect_news_impact(..., persist=False)` (`fastapi_app/routers/realtime.py:49-57`).

News does not directly submit/cancel/modify broker orders. RSS freshness, source correctness, keyword false positives, and exact master-engine dependency are not fully live-proven. Status: **IMPLEMENTED, advisory/signal influence; not execution authority**.

## 18. NVIDIA AI

### 18.1 Current integration

Configuration selects NVIDIA by default (`trading_assistant/settings.py:295-309`). `NVIDIAProvider` creates an OpenAI-compatible client using `NVIDIA_BASE_URL` and calls `client.chat.completions.create` with system/user text and `max_tokens` (`marketdata/services/ai_provider.py:231-273`). The factory supports Claude, Gemini, OpenAI, DeepSeek, NVIDIA and rules fallback (`:276-309`). Provider failures fall back to rule-based text (`:381-396`).

Call sites include trade explanation, AI chat, AI Studio/news analysis, EOD narrative, and MBIE/realtime advisory modules. The task contract explicitly says the MBIE AI plane never places orders, publishes ticks, or touches execution (`mbie/tasks.py:1-10`).

### 18.2 What NVIDIA does not do

No code evidence shows NVIDIA has web search, browser access, Google search, tool calling, broker tools, order tools, or direct market-data subscriptions. It is an LLM endpoint adapter only. It cannot independently fetch current market data unless a caller places data into the prompt. No NVIDIA call was made during this audit, so actual model reachability, latency, cost, quotas, and output quality are **UNMEASURABLE**.

### 18.3 Usefulness classification

| Use case | Classification | Reason |
|---|---|---|
| Signal explanation | USEFUL_NOW | Existing `explain_trade()` already supplies structured trade facts and has rule fallback. |
| Market-state interpretation | USEFUL_LATER | MBIE serializes state and can request narrative interpretation; keep out of tick/execution path. |
| News summarization/classification | USEFUL_NOW | News page and AI Studio already have call surfaces; RSS/keyword path works without it. |
| Historical pattern explanation | USEFUL_LATER | Requires validated historical corpus and provenance, not synthetic reconstruction. |
| Trade-memory summarization | USEFUL_LATER | `TradeMemory` exists but current corpus is small (23 rows). |
| RAG/knowledge retrieval | USEFUL_LATER | `knowledge` app exists; retrieval quality/tenant isolation needs validation. |
| Natural-language UI | USEFUL_NOW with guardrails | AI chat exists and is login/rate-limited in code; answers must remain advisory. |
| Research assistant | USEFUL_NOW | Fits existing AI chat/AI Studio without execution authority. |
| Anomaly explanation | USEFUL_LATER | Requires measured anomaly/observability events. |
| Post-trade analysis | USEFUL_NOW | Existing `explain_trade` input contract fits actual AutoTrade facts. |
| Signal-quality review | USEFUL_LATER | Requires enough resolved, provenance-complete signals. |
| Offline backtest analysis | USEFUL_NOW | Safe if it consumes stored historical results and cannot mutate strategy/execution. |
| Tick-by-tick LLM decisioning | NOT_RECOMMENDED | No architecture or latency evidence supports it; violates the fast-path/slow-path separation. |
| Order placement, cancellation, SL/target/quantity override | NOT_RECOMMENDED | Must remain outside AI authority. |

## 19. External APIs

| Category | Provider(s) | Current purpose | Failure/fallback | Audit status |
|---|---|---|---|---|
| Market data | Upstox | OAuth, option chain, quotes, broker feed | Angel/provider manager, then synthetic for non-execution display | Code present; live current feed UNMEASURABLE |
| Market data | Angel One | Fallback data and broker adapter | Provider manager/session checks | Live WS fallback not proven |
| Market data | yfinance | Historical, backtest, global/auxiliary data | Various local fallbacks/deadlines | External dependency; no live audit call |
| Market data/auxiliary | NSE/BSE/Groww/Sensibull/TrueData-like URLs | Chain/OI/IV/auxiliary data | Mixed | Multiple readers; canonical ownership not universal |
| News | Public RSS feeds | News page and signal sentiment | DB recent-news fallback, neutral default | Code present; no network call made |
| AI | NVIDIA NIM | LLM advisory | Rules provider | Config present; no call made |
| AI | Claude/Gemini/OpenAI/DeepSeek | Alternate providers | Factory/rules fallback | Config/code present, runtime UNMEASURABLE |
| Broker | Upstox/Kite/Dhan/Fyers/Angel/ICICI adapters | User execution | Readiness/risk/quote/idempotency | No broker calls allowed; live behavior UNMEASURABLE |
| Auth | Google OAuth | Login | OAuth callback/error paths | Code present, not live-tested |
| Payments | Razorpay | subscriptions | webhook/verify paths | Code/test mocks; no payment call |
| Notifications | Telegram, SMTP | alerts/digests | logging/retry in parts | No external calls |

No Google search integration is required to explain the current NVIDIA capability. Google OAuth and optional Gemini configuration are separate from search. A missing provider should only be added if a specific validated data gap remains; no API was added.

## 20. Security / Execution Safety

Positive controls:

- Production-like settings hard-fail on missing secret/database configuration (`settings.py:18-38`).
- Broker tokens use encrypted model fields (`autotrade/models.py:66-104`, `autotrade/encryption.py`).
- Normal AutoTrade has login/readiness/quote/risk/idempotency gates and durable intent.
- CSRF middleware, X-Frame-Options, optional Sentry without PII, and ratelimit decorators exist.

Findings:

- Active local `.env` contains configured secrets; values are intentionally not reproduced here. This is an operational secret-exposure risk even though `.env` is ignored.
- Current active settings have `DEBUG=True`; `manage.py check --deploy` reported `security.W004`, `W008`, `W012`, `W016`, `W018`.
- FastAPI CORS allows localhost origins in `fastapi_app/main.py:45-53`; production origin policy needs deployment validation.
- Django Channels `TradeConsumer` authentication must be checked separately; prior reconciliation reports it as unauthenticated. The current routing exposes `/ws/trade/{index}` (`accounts/routing.py:9-10`).
- The TradingView/webhook path is CSRF-exempt and token-only (`autotrade/api_views.py:1570-1668`); no HMAC/signature or rate-limit evidence was found in that path.
- Redis is configured on localhost by default; production exposure, ACL/TLS, and network policy are not evidenced.
- No AI code has order tools or execution authority; this boundary is currently respected by source architecture.

## 21. Observability

| Signal | Status | Evidence |
|---|---|---|
| Provider health/failover | PARTIALLY_MEASURED | Provider manager state and logs; no live failover proof. |
| Feed freshness/stale state | MEASURED in code | `data_cache.get_age`, heartbeat and watchdog. |
| Tick-to-Redis | PARTIALLY_MEASURED | Process-local ring claimed by prior report; no current samples. |
| Redis-to-WS | PARTIALLY_MEASURED | FastAPI `mark_delivery_ms`; no current samples. |
| Active WS connections | MEASURED only in-process | `_active_connections` in `stream.py`; no external time series. |
| Reconnects/dropped frames | NOT_MEASURED robustly | Client reconnect exists; no durable browser metric. |
| Celery queue depth/task duration | NOT_MEASURED in accessible evidence | No active worker/Redis inspection. |
| DB query duration/locks | NOT_MEASURED | No query profiling in this audit. |
| Redis memory/Pub/Sub | UNMEASURABLE | Redis socket blocked. |
| Signal duration/failures | PARTIALLY_MEASURED | logs/task failure signal; no distribution. |
| AI latency/failures | PARTIALLY_MEASURED | provider returns error strings/logs; no metrics. |
| Broker latency | UNMEASURABLE | No broker calls permitted. |
| Recovery after outage | PARTIALLY_MEASURED in code | watchdog/reconciliation present; live recovery absent. |

## 22. Tests

### 22.1 Tests run in this audit

- `venv/bin/pytest -q tests/test_ai_gateway.py tests/test_signal_consensus.py tests/test_realtime_startup_context.py tests/test_vpie.py --disable-warnings --maxfail=20`: **133 passed, 2 warnings, 1.16s**.
- `npm --prefix frontend test -- --run`: **5 files, 43 tests passed, 4.10s**.
- `venv/bin/python manage.py check --deploy`: exit 0, five security warnings listed in §20.

These tests were mocked/unit-level and do not prove live Upstox, Redis, FastAPI WS, React browser, broker, NVIDIA, News RSS, or load behavior.

### 22.2 Test-quality findings

- Existing test files contain extensive mocks for broker, AI and cache paths. This is appropriate for safety tests but means “pass” is not “live validated.”
- Prior reports state some app-level `accounts/tests.py`, `autotrade/tests.py`, and `traps/tests.py` methods are not collected by the root pytest configuration. Current full-suite collection/execution was not attempted because it may create/write a test DB and was outside the targeted safe run.
- Prior reports document stale/known failures and arithmetic miscounts. They are historical evidence and should not be treated as current pass/fail without rerunning each exact suite.

## 23. Current Live Evidence

| Area | Current classification | Evidence |
|---|---|---|
| Upstox live feed | HISTORICAL/UNMEASURABLE NOW | Prior 2026-09-16 report recorded no genuine ticks in its closed-market window; no runtime process now. |
| Index/option ticks | UNMEASURABLE | No current feed process or live subscription evidence. |
| Redis publishing | CODE + historical mocked evidence | `_store`/`_publish_tick` code; no current Redis access. |
| FastAPI WS | CODE/SYNTHETIC or prior validation only | No current client/Redis runtime. |
| React delivery/render | UNMEASURABLE | No browser session/telemetry. |
| OISnapshot | REAL_LIVE historical rows exist; current live capture not proven | Current count 32658; prior capture restoration report recorded mocked canonical payload and cleanup. |
| OrderFlowBar | REAL_LIVE historical rows exist; current live capture not proven | Current count 41752; provenance code and prior reports. |
| Signal generation | Historical DB rows + code; no current Celery run | Current `TradeSignal=33`; no task manually triggered. |
| AutoTrade paper mode | Historical DB rows + tests | `AutoTrade=25`; no task manually triggered. |
| Live broker execution | UNMEASURABLE by mandate | `REAL_BROKER_CALLS=0`. |
| News | Historical DB/cache code; no RSS call | `MarketNews=692`; no external News fetch in audit. |
| NVIDIA | Config/code only | `AI_CALLS=0`. |

## 24. Legacy / Duplicate / Unwanted Components

| Component | Classification | Evidence |
|---|---|---|
| Django and FastAPI realtime WS | DUPLICATE | `accounts/routing.py:9`, `fastapi_app/routers/stream.py:33`; divergent payloads. |
| Django realtime API and FastAPI `/api/v2/realtime` | DUPLICATE/ACTIVE | FastAPI router docstring says same data as Django route; both are wired. |
| Django templates and React `/app/*` | ACTIVE + MIGRATION OVERLAP | `trading_assistant/urls.py`, `frontend/src/App.tsx`; many redirects preserve old paths. |
| `accounts/signal_engine.py` | ACTIVE/LEGACY MIX | Header says deprecated/frozen, but `generate_signals_now` is active dispatcher. |
| Multiple strategy plugins/backtest engines | SUPPORTING/RESEARCH/LEGACY MIX | `strategy/`, `backtesting/`, `marketdata/backtest_engine.py`; no single universal authority. |
| `start_trading.sh` and `start_celery.sh` | ACTIVE/UTILITY | Both can start Celery; only master launcher has duplicate-beat guard. |
| Docker Compose / Render config | FUTURE/ALTERNATE DEPLOYMENT | Present, but current runtime is bare local SQLite; Render worker/beat comments in prior report indicate risk. |
| ngrok/Cloudflare/nginx artifacts | DORMANT/TEMPLATE/LEGACY | Prior startup audit found no active tunnel; current process scan found none. |
| Multiple caches: L1 data cache, Django Redis cache, option-chain caches, page-specific stale caches | ACTIVE/DUPLICATE DATA PATHS | `optionchain/data_cache.py`, `marketdata/views.py`, FastAPI deps. |
| Groww/Sensibull/TrueData-style readers | SUPPORTING/UNKNOWN | Code references exist; active production use not proven. |

No component was deleted or modified.

## 25. Performance Risks

| Location | Evidence | Measured or inferred | Severity | Possible future action |
|---|---|---|---|---|
| Per-client Redis Pub/Sub | `stream.py:43-55` | Inferred | P0/P1 | Shared subscription/fanout layer and measured connection/memory limits. |
| React polling observers | `realtime.ts:7-16`; many callers | Inferred | P1 | Consolidate query ownership and verify WS fallback behavior. |
| Missing `/ws` Vite proxy | `vite.config.ts` lacks `/ws`; client uses `/ws/stream` | Code-confirmed | P1 | Validate/provide one explicit WS route in deployment. |
| SQLite concurrent writes | `settings.py:402-416`; many capture/signal tasks | Inferred/known architecture | P0 | PostgreSQL plus query/transaction/load validation. |
| External calls inside views/tasks | `marketdata/views.py`, yfinance/RSS/provider modules | Inferred | P1 | Bound all calls, isolate queues, cache and measure. |
| Full payload diff/publish | `data_cache.py:214-224` loops all chain rows per refresh | Inferred | P1/P2 | Profile payload size and diff cost at live chain breadth. |
| FastAPI state recovery SCAN per WS | `stream.py:57-67` | Code-confirmed | P1 | Shared snapshot or bounded index-state fetch. |
| In-process Channels publisher queue | `upstox_ws.py:608-654` maxsize 2000 | Inferred | P1 | Measure drops/backpressure and use shared broker fanout. |
| Celery worker/Beat topology | `start_trading.sh:91-94`; broad schedule | Inferred | P1 | Separate beat, dedicated queues, time limits, worker autoscaling. |
| Large `marketdata/views.py` | 16k+ line surface and many APIs | Code-confirmed | P2 | Profile only after behavior/authority decisions. |
| AI in slow plane | `mbie/tasks.py:35-40`, provider adapter | Code-confirmed safe separation | INFO | Preserve outside tick/execution path; measure async queue. |

## 26. Architecture Maturity

| Subsystem | Classification |
|---|---|
| Market data | NEEDS_HARDENING |
| Realtime | NEEDS_HARDENING |
| Option Chain | MOSTLY_READY for development, NEEDS_HARDENING for scale |
| Signal generation | MOSTLY_READY with authority/legacy overlap |
| Risk | NEEDS_HARDENING |
| AutoTrade | NEEDS_HARDENING; code gates are substantial but live proof absent |
| Broker reconciliation | NEEDS_HARDENING |
| TradeMemory | UNKNOWN/NEEDS_HARDENING; small corpus and limited runtime evidence |
| News | MOSTLY_READY as advisory/RSS feature |
| AI/NVIDIA | MOSTLY_READY as advisory adapter; observability missing |
| Database | NEEDS_REDESIGN before production scale (SQLite active) |
| Redis | NEEDS_HARDENING |
| Celery | NEEDS_HARDENING |
| Frontend | NEEDS_HARDENING |
| Authentication | NEEDS_HARDENING |
| Observability | NEEDS_REDESIGN for production SLI coverage |
| Startup/deployment | NEEDS_HARDENING |

These are engineering classifications, not product scores.

## 27. Future Scale Requirements

### Current

Single-host local development: SQLite, Redis, one Daphne producer process, one FastAPI process, one Celery worker/embedded Beat, Vite dev server, and mixed Django/FastAPI/Channels surfaces.

### Measured

Only targeted unit/frontend tests and current DB counts are measured in this audit. No capacity number, live latency number, or 1,000-user result is measured.

### Required for scale

- PostgreSQL as the authoritative operational database, with connection limits/pooling and hot-table retention/partition planning.
- Redis capacity/ACL/TLS/monitoring, bounded key TTLs, and a shared Pub/Sub/fanout design rather than one client/subscription per user.
- Horizontal FastAPI/WebSocket scaling with explicit connection ownership and shared broadcast state.
- One market-data producer per instrument universe, with duplicate-producer fencing and external heartbeat.
- Separate Celery Beat from workers; dedicated queues for signal, execution, capture, external-data, AI and research work; task time limits/retries/idempotency.
- CDN/static asset serving and production build, not Vite dev server.
- HTTP/WebSocket authentication and tenant isolation tests.
- Provider, Redis, Celery, DB, broker and AI metrics with P50/P95/P99 and recovery/drop counters.
- Load/soak tests for 1,000 HTTP/WS users, same-index fanout, option-chain payloads, dashboard refresh and reconnect storms.
- AI asynchronous advisory processing with hard prohibition on execution/risk mutation.

### Future option

Kafka/NATS or managed streaming, Redis Streams, dedicated quote services, read replicas, event-sourced execution/audit logs, and RAG/vector retrieval may be evaluated later. None is required or installed by this audit.

## 28. Gap Matrix

| Area | Current state | Evidence | Problem | Severity | Future action |
|---|---|---|---|---|---|
| Planned changes | Many foundations implemented in code; reports sometimes describe earlier states | current source + dated reports | Chronology/state drift can mislead decisions | P1 | Maintain one current evidence ledger. |
| Signal logic | Master/TREND path active; legacy/supporting engines coexist | `accounts/signal_engine.py`, `marketdata/secondary_signal_tasks.py` | Universal authority contract not proven across every route | P1 | Trace and test every execution-capable entry point. |
| Stop-loss | Broker SL, monitor, T1 confirmation/resize/trail implemented | `autotrade/tasks.py:778-828,1297-1438` | Live quote outage/broker divergence/runtime behavior unmeasured | P0 | Live-safe validation and broker reconciliation evidence. |
| Execution | Fail-closed normal path with durable intent | `autotrade/tasks.py:645-828` | Multiple manual/strategy/webhook paths | P0/P1 | Prove common guard boundary. |
| Realtime | Redis cache/Pub/Sub and WS code | `data_cache.py`, `stream.py`, `upstox_ws.py` | Duplicate WS protocols; missing Vite WS proxy | P1 | Choose one canonical browser stream and load-test. |
| Database | SQLite WAL active, indexed models | `settings.py`, current counts | Writer contention and no production scale | P0 | PostgreSQL migration/validation. |
| Redis | Central dependency with TTLs/locks/queues | `settings.py`, code | Runtime unavailable; per-client Pub/Sub scale | P0/P1 | Capacity/connection/memory measurement. |
| Celery | Broad schedule and safety tasks | `settings.py:468-853` | No current topology/queue duration evidence | P1 | Separate queues/Beat and limits. |
| Frontend | React Query + Zustand + WS/polling | `frontend/src/api/realtime.ts` | Duplicate polling, reconnect hammer, route mismatch | P1 | Browser E2E/load profiling. |
| News | RSS/cache/DB and signal adjustment | `news_engine.py`, `accounts/signal_engine.py` | Keyword false positives/freshness not live-proven | P2 | Validate source/freshness and keep advisory boundaries. |
| NVIDIA | OpenAI-compatible advisory adapter | `ai_provider.py:231-273` | Actual use/latency/cost unmeasured; no tools/search | P2 | Async observability and output evaluation. |
| Security | Auth/CSRF/rate-limit controls mixed with exceptions | `settings.py`, `autotrade/api_views.py` | DEBUG/dev defaults; webhook/WS surfaces need review | P0/P1 | Production config and endpoint threat model. |
| Observability | Logs, health, process-local diagnostics | `settings.py`, diagnostics/live_ticks | No durable end-to-end SLIs | P1 | Add measurement only after contracts are fixed. |
| 1,000 users | No load result | no load-test evidence | Capacity claim unsupported | P0 | Build safe non-broker load tests. |

## 29. Recommended Investigation Order

This is an investigation order, not an implementation authorization:

1. Reconcile one authoritative deployment/runtime topology and current report chronology.
2. Validate all execution-capable routes against one canonical authority and guard contract.
3. Validate broker/internal reconciliation and outage/restart behavior without placing real orders.
4. Establish PostgreSQL schema/query/transaction readiness using an isolated validation database.
5. Prove one browser realtime route, then measure provider→Redis→FastAPI→browser stages.
6. Measure Celery queue/task behavior and Redis connection/memory/fanout under safe synthetic load only.
7. Perform authenticated frontend E2E and browser performance profiling.
8. Evaluate NVIDIA/News quality only on advisory/offline paths with cost/latency/error metrics.
9. Run a staged 1,000-user load test after the above evidence exists.

## 30. Explicitly NOT Implemented by This Audit

- No application code, templates, CSS, JavaScript, React, tests, migrations, settings or business logic was changed.
- No migration was run by this audit.
- No database row was inserted, updated, deleted, backfilled or rewritten by this audit.
- No Redis key was changed or cleared by this audit.
- No Celery task was manually dispatched.
- No broker API call, order placement, cancellation, modification, or broker reconciliation call was made.
- No NVIDIA/LLM call, News fetch, Upstox quote/feed call, Angel call, payment call or notification call was made.
- No strategy, signal, risk, stop-loss, target, quantity, CE/PE, threshold, formula, outcome, AI, News or SLI behavior was changed.
- No legacy file/component was deleted.
- No implementation task was created automatically.

## Explicit Answers

1. **What does it do today?** It serves a hybrid Django/React trading dashboard, ingests/caches market and option data, generates persisted TREND option signals, shows supporting intelligence/news/research, simulates paper trades, and contains guarded live broker execution paths.
2. **Tick to screen?** Provider/refresh or WS tick → in-process/Redis cache → publish → FastAPI or Channels WS and/or 2-second React polling → query-cache patch/render. Live end-to-end proof is absent now.
3. **Market state to signal?** Cache/provider inputs → master engine → no-trade/confidence/levels → dedup/identity capture → TREND `TradeSignal` → paper/live dispatch.
4. **Signal to execution?** Celery task → per-user readiness/risk/quote/idempotency/margin gates → durable intent → broker BUY → accepted state → broker SL; ambiguous/failure cases are recorded/reconciled.
5. **Which planned changes are implemented?** Canonical TREND dispatcher, immutable identity fields, durable intent/idempotency, T1 fill-confirmed resize/trail, provider watchdog/freshness, news engine, AI adapter, capture contracts and tests are materially present.
6. **Which are missing/partial?** Production PostgreSQL runtime, 1,000-user proof, live latency, universal execution authority, unified WS, complete observability, and live provider/recovery validation.
7. **Is stop-loss behavior implemented as planned?** The current code implements broker SL, monitor checks, confirmed T1 handling, SL resize and trail. Live correctness and outage/broker divergence remain unproven.
8. **Is market-up/down acceptance implemented?** Partially in trigger/intelligence code; no universal acceptance/rejection contract spans every entry surface.
9. **Can supporting signals accidentally execute?** Not through the standard TREND dispatcher, but multiple separate manual/strategy/webhook/FastExec paths mean global impossibility is not proven.
10. **Can AI influence execution?** No direct code authority was found; AI is advisory. Keep it outside order/risk mutation.
11. **Can News influence trading?** Yes: News sentiment adjusts/blocks the local signal path and feeds safety/intelligence. It does not directly place orders.
12. **Is realtime genuinely live?** Code supports live operation, but current audit runtime is down/closed and prior evidence recorded no genuine ticks in validation windows. Current live status: UNMEASURABLE.
13. **Where is latency measured?** Local route `perf_counter`, process-local live-tick ring, and FastAPI delivery marker exist.
14. **Where unmeasurable?** All current P50/P95/P99 end-to-end stages, browser render, active queue/task duration, broker and AI latency.
15. **Major defects?** Duplicate WS contracts, missing dev WS proxy, SQLite scale boundary, unvalidated Celery/Redis topology, hybrid polling fanout, weak webhook/WS evidence, and no current capacity proof.
16. **Legacy/duplicate?** Django/FastAPI realtime, Django/FastAPI overlapping APIs, template/React overlap, deprecated-but-active signal module, many strategy/research engines, alternate startup/deployment/tunnel artifacts.
17. **Performance risks?** SQLite writes, per-client Redis Pub/Sub, polling observers, full payload fanout, SCAN-on-connect, external calls in views/tasks, broad Celery schedule.
18. **What breaks at 1,000 users?** Redis connection/fanout and WebSocket CPU/memory, SQLite writes, Celery backlog, repeated dashboard polling, browser rendering and auth/tenant edge cases are the primary risks; no numeric capacity is claimed.
19. **SQLite good/bad?** WAL, busy timeout and local simplicity are useful; concurrent write serialization and weak row-lock semantics make it unsuitable for production scale.
20. **What must move to PostgreSQL?** Operational Django data and hot capture/execution tables before production scale, with pooling/query/load validation.
21. **What is NVIDIA doing?** Optional/default LLM text generation through an OpenAI-compatible adapter with rules fallback.
22. **Where add value?** Explanation, summarization, research, post-trade analysis, offline backtest review and advisory chat.
23. **Does NVIDIA have web/search?** No code evidence of tools/search/browser capability.
24. **Does Google need integration?** No for current NVIDIA capability; Google OAuth/Gemini are separate. Add only for a validated data requirement.
25. **Which external APIs are needed?** Existing Upstox/Angel market/broker paths, RSS/news, Redis and payments/auth are already the material dependencies. No new API is justified by this audit alone.
26. **What must not change?** The canonical execution safety boundary, fail-closed quote/risk gates, broker-confirmed fill accounting, immutable identity/outcome semantics, and AI/News non-execution boundary.
27. **What next?** Reconcile authority/routes, PostgreSQL/readiness, unified realtime, live observability, safe load tests, and broker reconciliation validation.
28. **What implement only after validation?** Production topology changes, cache/WS redesign, execution-path consolidation, SLI changes and AI expansion—only after evidence and owner approval.

## Mandatory Safety Accounting

```text
CODE_CHANGED = NO
DATABASE_CHANGED = NO (by this audit; current DB contains pre-existing applied migrations)
MIGRATIONS_RUN = NO
REDIS_CHANGED = NO
REAL_BROKER_CALLS = 0
AI_CALLS = 0
STRATEGY_CHANGED = NO
SIGNAL_GENERATION_CHANGED = NO
EXECUTION_CHANGED = NO
RISK_CHANGED = NO
STOP_LOSS_CHANGED = NO
OUTCOME_SEMANTICS_CHANGED = NO
CE_PE_RULE_CHANGED = NO
THRESHOLDS_CHANGED = NO
FORMULAS_CHANGED = NO
AI_CHANGED = NO
NEWS_CHANGED = NO
SLI_CHANGED = NO
HISTORICAL_ROWS_REWRITTEN = NO
GIT_STAGED = NO
GIT_COMMITTED = NO
```

