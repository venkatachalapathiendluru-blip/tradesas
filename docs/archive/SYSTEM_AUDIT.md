# TRADEASSIST PRO — COMPLETE SYSTEM AUDIT
# (Backend / Infrastructure / Security / Financial Correctness / Reliability)

> **Date:** 2026-09-08
> **Scope:** Full backend + architecture (`trading_assistant/` + React integration)
> **Mode:** READ-ONLY. No files modified. Evidence-based analysis only.
> **Companion:** `RESPONSIVE_UI_UX_AUDIT.md` (frontend UI audit — separate artifact)

---

## 1. SECURITY / HACKER PROTECTION

### 1.1 CRITICAL — Live production secrets on disk
- **File:** `.env`
- **Evidence:** Contains LIVE Razorpay keys (`rzp_live_...`, `nng4M0...RSSrs`), a Razorpay webhook secret, full Anthropic API key, Upstox API key/secret, Angel One credentials (API key, client ID, MPIN, TOTP secret), Telegram bot token, Fast2SMS key, Gemini key, Google OAuth client secret.
- **Risk:** If this file or git history was ever exposed, all these credentials are compromised. Razorpay keys are labeled LIVE (real money).
- **Recommended:** Rotate all listed credentials immediately. Verify `.env` is not in git history.

### 1.2 CRITICAL — SECRET_KEY falls back to a public hardcoded value in DEBUG
- **File:** `trading_assistant/settings.py:19`
- **Evidence:** `SECRET_KEY = _SECRET_KEY or "dummy-dev-only-key-not-for-production"`. In DEBUG mode (the `.env` default `DEBUG=true`), this public key signs session cookies, CSRF tokens, and Fernet-encrypted broker tokens.
- **Risk:** Attacker can forge sessions and decrypt stored broker access tokens (Upstox, Angel One, etc.) if deployed with DEBUG=True.

### 1.3 HIGH — DEBUG=True is the default
- **File:** `.env` line 6 (`DEBUG=true`)
- **Evidence:** When DEBUG=True: no HTTPS enforcement, no HSTS, no secure headers, DRF uses `AllowAny` permission, SQLite allowed.

### 1.4 HIGH — Unauthenticated + CSRF-exempt endpoints (cost/DoS vector)
| Endpoint | File | Risk |
|---|---|---|
| `claude_analysis_api` | `marketdata/views.py:13729` | Anyone can trigger paid Anthropic API calls (financial cost) |
| `analyst_refresh_api` | `marketdata/analyst_views.py:45` | Forces AI cache refresh, triggers AI calls |
| `scan_patterns_api` | `marketdata/views.py:3965` | Unauthenticated DB scan trigger |
| `today_data_api` | `marketdata/views.py:4160` | Unauthenticated market data exposure |

These are `@csrf_exempt` AND have no `@login_required`. The `claude_analysis_api` is the highest risk (exhausts paid API quota).

### 1.5 MEDIUM — Open redirect via `next` parameter
- **File:** `accounts/views.py:188, 2087-2089, 2113, 2129, 2199`
- **Evidence:** Uses `next_url.startswith("/")` which allows `//evil.com` (protocol-relative). `_safe_redirect_url` exists but is not used consistently.

### 1.6 MEDIUM — CSRF-exempt internal endpoints
**Justified:** Razorpay webhook, TradingView webhook (external providers).
**Unjustified:** `scan_patterns_api`, `today_data_api`, `claude_analysis_api`, `analyst_refresh_api`, `save_strategy`.
**Combined with auth bypass:** CSRF exemption + no login = fully open attack surface.

### 1.7 MEDIUM — XSS surface via `|safe` filter
- **File:** `marketdata/templates/marketdata/unified_setup.html:1698,1709,1720`
- **Evidence:** `{{ why_content|safe }}`, `{{ night_plan|safe }}`, `{{ reversal_detail|safe }}` render AI-generated HTML unescaped. `|safe` on JSON in `<script>` tags across multiple templates.

### 1.8 MEDIUM — RATELIMIT_FAIL_OPEN
- **File:** `trading_assistant/settings.py:389`
- **Evidence:** If Redis is down, ALL rate limiting silently disabled. Intentional for trading (don't block trades), but a Redis outage = zero throttling.

### 1.9 MEDIUM — Known vulnerable deps
- **File:** `requirements.txt`
- `Django==4.2.11` (multiple CVEs fixed since; current 4.2.16+), `gunicorn==21.2.0` (request smuggling CVE-2024-1135), `newspaper3k==0.2.8` (unmaintained since 2020, pull in old Pillow/lxml), `lxml==5.1.0`.

### 1.10 Good — Session security
`SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SECURE=not DEBUG`, `CSRF_COOKIE_SECURE=not DEBUG`, `SameSite=Lax`. Production HTTPS headers (HSTS 1yr, X-Frame DENY, nosniff) — but only when DEBUG=False.

---

## 2. FINANCIAL CORRECTNESS

### 2.1 CRITICAL — LOT_MAP inconsistency across 13+ files
- **Evidence:** DB-backed `IndexConfig` model is the single source of truth, but only `paper_trade_signal()` reads from `get_index_config()`. At least 13 files use hardcoded `LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}`:
  - `marketdata/backtest_engine.py:25`
  - `optionchain/upstox.py:57`, `optionchain/views.py:475`
  - `autotrade/api_views.py:899`, `autotrade/views.py:2006,2128`
  - `copytrade/tasks.py:46,207`
  - `strategy/deployment_engine.py:217`
  - `marketdata/views.py:15481,16561`
  - `marketdata/harmonics_engine.py:26`
  - `autotrade/services/sl_protector.py:354` (imports from backtest_engine)
- **Risk:** An admin updating lot size via `/admin/marketdata/indexconfig/` only affects ONE code path. All other paths use stale values → wrong P&L, wrong position sizing, wrong margin checks. A NSE lot-size change silently propagates wrong throughout.
- **Note:** CLAUDE.md's own F&O table says BANKNIFTY lot=30, but `backtest_engine.py` LOT_MAP says BANKNIFTY=15, and `futures_config.py` uses 15 too — internal contradiction.

### 2.2 CRITICAL — SENSEX mapped to NIFTY for NSE API
- **File:** `optionchain/services.py:37`
- **Evidence:** `NSE_SYMBOL_MAP = {"NIFTY": "NIFTY", "SENSEX": "NIFTY", "BANKNIFTY": "NIFTY"}`. When fetching SENSEX option chain via NSE live path, it passes `symbol="NIFTY"`, so strikes/premiums/OI/max pain/PCR computed from NIFTY data masquerading as SENSEX.
- **Mitigation:** Groww BSE fallback tried first for SENSEX. Only when Groww fails does NSE live return wrong data silently.

### 2.3 MEDIUM — Backtest vs live premium divergence (optimistic backtests)
- **Backtest:** `backtest_engine.py:647-650` uses raw `vix/100` as sigma.
- **Live:** `signal_engine.py:800-831` applies IV-skew correction (up to 1.30x near-expiry) and clamps sigma to `[0.10, 0.80]`.
- **Impact:** Backtest premiums systematically lower for near-expiry = cheaper entry = inflated win rate. Backtest window differs from live reality.

### 2.4 MEDIUM — SL-Limit gap risk (3% vs 0.5% buffers)
- `tasks.py:641` (legacy): `sl_limit = sl_price * 0.97` (3% buffer)
- `fast_orders.py:567` (fast path): `sl_limit = sl_price * 0.995` (0.5% buffer)
- `sl_protector.py:144`: `sl_limit = sl_price * 0.97`
- **Risk:** Fast path's 0.5% buffer can gap-through (not fill) in fast markets, leaving position unexited.

### 2.5 MEDIUM — Margin check uses stale signal entry price
- **File:** `autotrade/tasks.py:556`
- `required = entry_price * qty * 1.25` — uses signal-time entry, not live LTP. If live price higher, order may pass check then be rejected by broker.

### 2.6 MEDIUM — Opening-range protection blocks LOSS resolution 40 min
- **File:** `accounts/tasks.py:508` — from 9:15–9:55 AM, LOSS signals not resolved even if LTP below SL (stop-hunt protection rationale). During this window auto-trade monitor may act on stale PENDING status.

### 2.7 LOW — Risk-free rate mismatch
`signal_engine.py:315` uses `r=0.05`; backtest/optionchain use `RISK_FREE=0.065`. Systematically slightly-cheaper premium estimates in signal engine.

### 2.8 Duplicated Black-Scholes / normal-CDF across 3 files
Identical `_ncdf`/`_norm_cdf` implementations in `backtest_engine.py:31`, `optionchain/services.py:312`, `signal_engine.py:304`. Maintenance risk.

---

## 3. EXECUTION SAFETY & ORDER LIFECYCLE

### 3.1 CRITICAL — Broker order placed before DB write, no atomicity/compensation
- **File:** `autotrade/tasks.py:578→618` (live path)
- **Evidence:** `buy_order_id = adapter.place_market_buy(...)` (broker side effect) happens first; `AutoTrade.objects.create(...)` happens after, OUTSIDE any transaction. If `create()` throws (DB down, SQLite lock), the broker holds a live BUY with no DB row → no SL order, no monitoring, no EOD close, no reconciliation reference. A retry of `execute_auto_trade` (which has `autoretry_for=(ConnectionError, TimeoutError)`) could place a **duplicate broker order**.

### 3.2 CRITICAL — T1 partial exit leaves full-size broker SL
- **Files:** `tasks.py:641-649, 1042-1077`, `sl_protector.py:145`, `trailing_sl.py:121-146`
- **Evidence:** Broker SL placed for full `qty`, never halved after T1 50% exit. `recreate_sl_order` also uses full `qty`. If LTP gaps below SL after first half sold, broker sells full qty → **unintended net-short position**. (`_execute_live_market_exit` correctly halves qty, but passive SL path does not.)

### 3.3 CRITICAL — OAuth IDOR / account takeover (Upstox callback)
- **File:** `marketdata/views.py:15332-15406` (`upstox_callback`)
- **Evidence:** For `state=autotrade_{user_id}`, reads `user_id` from state param and binds the Upstox token to that user + `auth_login(user)` — no session/CSRF/ownership check. `state` is attacker-controllable. Attacker triggers OAuth authorization with `state=autotrade_{victim_id}` → their broker token bound to victim's profile + victim auto-logged-in. **Broken object-level authorization + account takeover.**

### 3.4 HIGH — SL enforcement gap during feed outage (NRML / no-SL trades)
- **File:** `autotrade/tasks.py:966-970, 1092-1109`
- **Evidence:** `_check_trade` early-returns if LTP is `None` (feed down). For NRML/overnight or no-SL-order trades, this means ZERO SL enforcement (broker DAY SL already dead from prior close, software SL skipped). Position unmanaged during outage.

### 3.5 HIGH — EOD close is DB-only, no market-sell verification
- **File:** `autotrade/tasks.py:1495-1509`
- **Evidence:** EOD live close reads LTP then `_close_trade(trade, ltp, "EOD")` — marks DB CLOSED but does NOT place a broker market SELL. Relies on MIS auto square-off at 3:20. If broker fails to auto-square, DB shows CLOSED while broker holds real position → risk of overnight F&O position masked as closed. Timing 3:28 is after square-off.

### 3.6 HIGH — Concurrency race in fast path (max_open_trades)
- **File:** `autotrade/fast_orders.py:273-298`
- **Evidence:** Plain `count()` + `exists()` with no lock/transaction (legacy path uses `select_for_update`, correct). Two different signals for same user can both pass `open_count` → exceed `max_open_trades`. Live in FastAPI/async context.

### 3.7 HIGH — `select_for_update` silently falls back on SQLite
- **File:** `autotrade/tasks.py:397-400`
- **Evidence:** `except Exception: _locked = profile` — on SQLite (dev default) the lock is silently downgraded to unlocked read, so the max_open_trades race window exists in dev too.

### 3.8 HIGH — Webhook EXIT doesn't place real sell
- **File:** `autotrade/api_views.py:1625-1634`
- **Evidence:** `EXIT` action only sets `t.status="CLOSED"` in DB, never sends broker market SELL nor cancels SL. Live position orphaned at broker, monitoring stops.

### 3.9 HIGH — `place_option_order` broken (TradingView webhook non-functional)
- **File:** `autotrade/api_views.py:1613-1614`, `autotrade/views.py:2125-2131`
- **Evidence:** Imported function `place_option_order` **does not exist anywhere** in repo (zero definitions). Live BUY via webhook raises `ImportError` at runtime → feature silently non-functional.

### 3.10 HIGH — TradingView webhook security
- **File:** `autotrade/api_views.py:1579-1636`
- **Evidence:** Auth = single 64-char `webhook_token` in POST body. No signature verification, no rate limit, no IP allowlist. Token leak = anyone can trigger live BUY/EXIT.

### 3.11 MEDIUM — `cancel_order` doesn't check HTTP status
- **File:** `upstox_orders.py:130-140` — returns `r.json()` directly without 401/429/>400 handling (inconsistent with `_post`/`_get`). Failed cancel silently treated as OK → double-exit risk.

### 3.12 MEDIUM — Paper-mode virtual-balance race
- **File:** `fast_orders.py:375-415` — non-locked read-modify-write on `virtual_balance`; under `asyncio.gather` two paper trades could double-spend virtual balance.

### 3.13 MEDIUM — Emergency/SL-fail notifications log-only
- **File:** `autotrade/tasks.py:676-688` — "URGENT CHECK BROKER MANUALLY" written to `trade.notes` + `logger.critical`, but no Telegram/email/user push.

### 3.14 MEDIUM — `user.autotrade_profile` DoesNotExist unguarded
- **Files:** `tasks.py:1139, 1243`, etc. Reverse OneToOne accessor raises in an unguarded spot in `_execute_live_market_exit`.

### 3.15 Positive — Strong protections present
- SL failure → immediate market force-close (fail-closed).
- `BROKER_FAILED` status with explicit "CHECK BROKER MANUALLY" note.
- Execution guard blocks orders on synthetic/stale data.
- Redis SET NX idempotency for same-key live order dedup.
- Legacy path uses `select_for_update` transactions.

---

## 4. LIVE MARKET DATA

### 4.1 MEDIUM — Upstox platform token single point of failure
- **File:** `optionchain/upstox.py:157`
- **Evidence:** Single platform-wide `upstox_access_token` in Redis with midnight TTL. Must re-auth daily before 9:15. Redis restart at 10 AM forces re-auth; feed dies until then.
- **Also:** Two `/ws/stream/{index}` endpoints (Django Channels `accounts/routing.py:6` AND FastAPI `stream.py:17`). Vite proxies `/ws/stream` → port 8003 (FastAPI). The Django Channels twin is effectively dead for the React app but still open on 8002, with divergent payload shapes (`ticks` vs `ltp` envelopes). **Ambiguity risk.**

### 4.2 MEDIUM — Expiry heuristic ignores holidays in instrument lookup
- **File:** `autotrade/services/instrument_lookup.py:33-46`
- **Evidence:** `_upcoming_expiries()` uses weekday heuristic (Tue/last-Tue/Thu) with no holiday calendar. When NSE shifts expiry for a holiday, cache populated for wrong dates, strikes unresolvable → no auto-trades that index (fail-closed but silently "nothing happened").

### 4.3 Instrument match requires exact strike
- **File:** `instrument_lookup.py:195-217` — exact `strike=float(strike)` match. If strike not cached → `(None, default_lot_size)` → order skipped/Failed.

### 4.4 Circuit breaker for WS feed — GOOD
- `optionchain/upstox_ws.py:60` — 20 consecutive failures → dead-man Telegram alert. Backpressure via `queue.Full` (maxsize 2000).

---

## 5. WEBSOCKETS

### 5.1 HIGH — `TradeConsumer` completely unauthenticated
- **File:** `accounts/consumers.py:12-17`
- **Evidence:** `connect()` does `group_add + accept` with zero auth. Any anonymous client subscribes to live tick stream + signal orchestrator state for any index.

### 5.2 HIGH — No error handling in WS `connect()`
- **File:** `accounts/consumers.py:12-17` — Redis down during `group_add` propagates exception → handshake fails, no graceful degradation, no logging.

### 5.3 HIGH — Redis down = all WebSockets dead (no fallback channel layer)
- **File:** `settings.py:297-308` — single Redis host, no InMemoryChannelLayer fallback.

### 5.4 MEDIUM — No WS message size limit configured
Neither Django Channels nor FastAPI WS has `websocket_max_size`/size middleware. FastAPI sends whole chain batch ticks at 250ms.

### 5.5 MEDIUM — Frontend reconnect hammer (3s, no backoff/cap)
- **File:** `frontend/src/api/realtime.ts:69-72` — infinite reconnect every 3s, no exponential backoff, no attempt cap. `onerror` unhandled.

### 5.6 MEDIUM — No token auth for WebSockets
API tokens mint sessions but there's no `TokenAuthMiddleware`, no query-string token check, no header check. `/ws/stream` fully anonymous.

### 5.7 LOW — Dead consumer handlers
`signal_update` and `health_update` handler names never published to (only `trade_update` used). `receive()` no-op on both consumers.

### 5.8 Positive — `PositionConsumer` properly authenticated (close code 4001), `disconnect` guards group existence. Dual polling fallback keeps UI alive.

---

## 6. BACKEND PERFORMANCE

### 6.1 HIGH — No cache.get_or_set (cache-stampede risk)
Zero uses of `cache.get_or_set` in codebase. Hot computed-heavy caches (analytics 300s, engine-weights 15min) recompute fully on expiry under concurrent load.

### 6.2 HIGH — No Celery task time limits anywhere
No `soft_time_limit`, `time_limit`, `CELERY_TASK_SOFT_TIME_LIMIT`, or `CELERY_TASK_TIME_LIMIT`. `run_single_backtest` is a synchronous 90-day yfinance backtest with no timeout — a hung task blocks a worker forever.

### 6.3 MEDIUM — Redundant data fetching (WS + 2s polling)
Frontend runs both WebSocket push AND 2s polling (`useRealtime`), doubling network requests. Polling isn't disabled when WS connected.

### 6.4 MEDIUM — Option chain renders 21 strikes × 7 cols = 147+ DOM cells, no virtualization.

### 6.5 N+1 — No blocking N+1 found. Indexes are well designed (`ts_outcome_idx`, `at_user_status_idx`, composite index migration `0066`).

**Positive:** Good index coverage. `monitor_positions` uses `select_related("user__autotrade_profile")`. All cache keys bounded with TTLs.

---

## 7. DATABASE

### 7.1 Clean migration state
`makemigrations --dry-run --check` → "No changes detected". Nothing pending. Accounts→0030, autotrade→0030, marketdata→0066.

### 7.2 Good index design (no finding)
Hot-path queries well covered (TradeSignal outcome/index/generated_at; AutoTrade status/user). Dedicated "add_db_indexes_hotpath" migration exists.

### 7.3 No raw SQL in production (safe).
SQLite in dev (no FK locking — see 3.7). `select_for_update` degraded on SQLite.

---

## 8. CELERY

### 8.1 HIGH — `generate_trade_signals` (core 5-min task) no retry/acks_late
- **File:** `accounts/tasks.py:12`
- **Evidence:** No retry, no `acks_late`, no bind. If it raises, the 5-min signal beat is lost permanently, and because it fans out `send_telegram_alerts.delay()`, copy-trade dispatch, and webhook fire inside its body, a single failure silently drops alerts + copytrade + webhooks.

### 8.2 MEDIUM — Backtest RUNNING rows never auto-recover
`run_single_backtest`/`run_all_backtests` leave `BacktestRun(status="RUNNING")` forever if worker dies (requires manual reset — the exact snippet in CLAUDE.md).

### 8.3 MEDIUM — `monitor_positions` bundles options+drawdown+futures with no timeout isolation, no soft_time_limit.

### 8.4 HIGH — Default early-ack (task_acks_late=False)
- **File:** `start_trading.sh:91-94` runs `celery -A trading_assistant worker -B` with defaults. A hard `pkill` during an in-flight order-placement task loses the task with no redelivery.

### 8.5 Celery beat embedded in worker (`-B`) — separate beat recommended for production.

### 8.6 MEDIUM — Celery runs at `--loglevel=warning` (start_trading.sh:92) — all INFO task logs invisible.

**Positive:** `celery.py` `task_failure` signal + Telegram `_alert_owner`. `resolve_signal_outcomes`/`send_telegram_alerts` DO have autoretry.

---

## 9. WEBSOCKETS PERFORMANCE / CHANNEL LAYER (covered in §5)

---

## 10. ARCHITECTURE

### 10.1 HIGH — Cyclic coupling accounts↔autotrade↔marketdata
- **Graph:** `accounts → autotrade → marketdata → accounts` and `autotrade ↔ marketdata`.
- **Only saved by 100% lazy (function-scoped) imports.** Any eager-import refactor detonates. `fastapi_app/main.py:22` sets `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS=1` before `django.setup()` — evidence of ordering fragility.

### 10.2 Dual `/ws/stream` implementations (dead twin) — see §4.1.

### 10.3 Two parallel frontends both live
React serves `/app/*` (13 routes); Django templates serve `/marketdata/*` etc. Overlap: React `/app/daily-setup` + `/app/decision` vs Django `/marketdata/war-room/`. Confusion about canonical pages.

### 10.4 MEDIUM — Route collisions/ambiguity
`dashboard` name defined twice (accounts + dashboard namespaces). `/ws/stream` on both 8002 (Channels) and 8003 (FastAPI).

### 10.5 LOW — `trade_plans` app deleted but documented (see §21). `portfolio/` app has models but no `urls.py`.

---

## 11. RELIABILITY / FAILURE RECOVERY

### 11.1 CRITICAL — Broker order before DB create (orphan) — see §3.1.

### 11.2 HIGH — Duplicate broker order on task retry after DB failure — see §3.1.

### 11.3 HIGH — Feed outage → zero SL enforcement on NRML/no-SL — see §3.4.

### 11.4 MEDIUM — 8 bare `except:` in marketdata + widespread silent `except Exception` swallowing (SingleSessionMiddleware). Trading-critical paths lean fail-closed+logged (positive).

### 11.5 GOOD — Full circuit-breaker subsystem (`execution_guard.py`): broker/redis/ws/celery, auto-reset 300s, Redis-persisted, fail-closed, tripped/reset from Celery every 1 min. Synthetic-data blocking for real orders.

### 11.6 No warm-shutdown/drain handling; `-B` embeds beat in worker.

---

## 12. OBSERVABILITY

### 12.1 MEDIUM — "JSON" logging is fake (string-interpolated)
- **File:** `settings.py:806-808` — `logging.Formatter` with `'{"time":"%(asctime)s",...}'`. Any `"` in message breaks JSON. Not real structured logging (no python-json-logger, no trace/span IDs).

### 12.2 MEDIUM — No metrics collection
No Prometheus/StatsD/Datadog, no `/metrics` endpoint. System observability = logs only (+ 2 health endpoints).

### 12.3 Sentry configured (optional) — integration + DSN env-guarded. Good.

### 12.4 Health endpoints present — GOOD
`/health/` (DB + Redis round-trip, 200/503), `/health/tasks/` (Celery ping + last-24h failures + beat tick, staff-only), FastAPI `/health` (Redis). Missing: WS/channel-layer health probe.

### 12.5 `ws_diagnostics()` exists (upstox_ws.py:38-41) but has NO HTTP endpoint exposing it — dead observability surface.

---

## 13. API SECURITY / AUTHORIZATION / IDOR

- **CRITICAL:** Upstox OAuth callback IDOR/account-takeover (§3.3).
- **HIGH:** Unauthenticated + CSRF-exempt cost-driven endpoints (§1.4).
- **MEDIUM:** `api_backtest` and `api_events` (publicapi) missing `@ratelimit` decorator (unlike siblings).
- **MEDIUM:** Open redirects (§1.5).
- **HIGH:** TradingView webhook single-token auth, no signature/rate-limit/IP check (§3.10).
- **DRF:** `AllowAny` default when DEBUG=True (§1.3).
- **Good:** Atomic signal save with `select_for_update`, per-user broker token isolation, kill-switch + audit log, `SingleSessionMiddleware`.

---

## 14. WEBHOOK SECURITY (ROOT-CAUSE OF #3)

| Webhook | Auth | Signature | Real Orders? | Risk |
|---|---|---|---|---|
| Razorpay (accounts/views.py:1803) | `@csrf_exempt` | Yes (validates signature/secret) | No (payment state) | SAFE |
| TradingView (autotrade/api_views.py:1579) | single token in body | No | **Yes (BUY/EXIT)** | **HIGH** |
| TradingView (strategy/views.py:447) | token in URL | No | Paper only | MEDIUM |
| Upstox callback (marketdata/views.py:15332) | none | No | Binds tokens + auto-login | **CRITICAL (IDOR)** |

---

## 15. TEST COVERAGE / 16. API SECURITY / 17. WEBHOOK SECURITY — consolidated

### 15.1 CRITICAL — App-level tests excluded from CI
- **Files:** `accounts/tests.py`, `autotrade/tests.py`, `traps/tests.py` (~22 real Django TestCase methods)
- **Evidence:** `pytest.ini:3-4` sets `python_files = tests/test_*.py` and `testpaths = tests`. CI runs `python -m pytest tests/`. So the app-level TestCase tests **never run in CI**.

### 15.2 Test coverage overall: ~830 test methods (785 pytest + ~24 app TestCase)
Good targeted coverage of signal generation, SL logic, execution guard, P&L, risk. **NO tests** for `resolve_signal_outcomes` (WIN_T1/WIN_T2/LOSS/EXPIRED, the 3:35 PM core P&L feature). **NO tests** hitting real `upstox_orders.py` broker API contract.

### 15.3 CI: `.github/workflows/ci.yml` — flake8 (E9/F7/F821) + pytest with `--cov-fail-under=12` (12% floor — LOW bar for money routing).
### 15.4 Deploy CI: `.github/workflows/deploy.yml` with `needs: []` + comment admitting CI is not gating the deploy.

---

## 16. DEPLOYMENT / PRODUCTION HARDENING

### 16.1 CRITICAL — render.yaml: Celery worker + beat entirely commented out
- **File:** `render.yaml:88-196`
- **Evidence:** Comment "staying on free plan". If Render is the production target: **no signal generation, no autotrade execution, no SL/target monitoring, no EOD close, no signal resolution**. `.delay()` calls queue unread in Redis. A `PRODUCTION_LIKE=true` flag bypasses boot-time config checks — platform ships demo-like, not production-ready. **A trading platform deployed with no Celery = no execution at all.**

### 16.2 MEDIUM — Dockerfile `collectstatic --noinput || true` swallows failures.
### 16.3 MEDIUM — docker-compose `web` service mounts `.` over `/app` as volume (line 56), overwriting image-collected static files at runtime.
### 16.4 LOW — Orphaned `frontend/Dockerfile.build` (no compose/CI stage builds it).
### 16.5 GOOD — .env.example comprehensive (58 lines). Migrations auto-applied (compose + render). whitenoise + manifest storage correctly configured. Non-root user in Dockerfile.

---

## 17. FEATURE COMPLETENESS vs CLAUDE.md

| CLAUDE.md feature | Status | Evidence |
|---|---|---|
| Signal engine v2 | ⚠️ **DEPRECATED** (and located at `optionchain/signal_engine_v2.py`, not `accounts/`) | Live engine = `marketdata/signal_engine.py`, `master_signal_engine.py` |
| Safety calculations | ✅ | `marketdata/safety_calculations.py` |
| Pattern detection | ✅ | `pattern_detector.py` (14 patterns) |
| Backtest engine | ⚠️ **TWO copies** | `marketdata/backtest_engine.py` + `option_reversal/backtest_engine.py` |
| Night engine | ✅ | `night_engine.py` |
| Sniper | ✅ | full app |
| Option reversal | ✅ | full app (4 mgmt commands) |
| Trade plans | ❌ **DELETED** | `marketdata/alert_engine.py:61` "trade_plans app deleted"; URL 301s to daily-setup |
| CVD/GEX/Order blocks | ✅ | `traps/` (GEX inside smart_money.py) |
| Telegram | ✅ | `accounts/telegram_service.py` |
| AutoTrade | ✅ | 30+ modules |
| Trailing SL | ✅ | `trailing_sl.py` (TRAIL_DISTANCE_PCT=20, MIN_TRAIL_STEP=5.0) |

### 17.1 Payment/subscription — Plan evolution beyond CLAUDE.md (lifetime tier + coupons tested in accounts/tests.py).

---

## 18. DEAD / BROKEN / UNUSED FEATURES

| # | Item | Status |
|---|---|---|
| 1 | `place_option_order` (TradingView live BUY) | **BROKEN** — imported, doesn't exist → ImportError |
| 2 | Webhook `EXIT` (autotrade) | **BROKEN** — DB-close only, no real sell |
| 3 | Django Channels `/ws/stream` | **DEAD** — FastAPI twin handles React traffic |
| 4 | `signal_update`/`health_update` WS handlers | **DEAD** — never published to |
| 5 | `ws_diagnostics()` | **DEAD** — no HTTP endpoint exposes it |
| 6 | `optionchain/signal_engine_v2.py` | **DEPRECATED** — replaced by marketdata engines |
| 7 | `marketdata/alert_engine.py` | **DEAD** — shell with "removed" note |
| 8 | `trade_plans` app | **DELETED** (docs stale) |
| 9 | `frontend/Dockerfile.build` | **ORPHANED** |
| 10 | `portfolio/` views.py | **DEAD** — no urls.py; models used by other apps |
| 11 | Legacy 301 redirect pages | ~30+ historical routes in `marketdata/urls.py` redirecting to new locations (2-hop chains like `/market-intelligence/trade-plans/` → `/marketdata/daily-setup/` → `/marketdata/war-room/`) |

**Zero** TODO/FIXME/HACK markers in project source (clean).

---

## 19. MISSING SAFETY FEATURES

| Safety feature | Status |
|---|---|
| Daily loss limit | ✅ ENFORCED (₹3000 default, `_enforce_drawdown_limits`) |
| Position size limit | ✅ ENFORCED (rms.py 40% capital cap, risk_based_lots) |
| Max drawdown circuit breaker | ✅ ENFORCED (15% of ₹1L notional + 4 named circuit breakers) |
| Emergency kill switch | ✅ ENFORCED (kill_switch field, run_emergency_stop, /autotrade/kill-switch/, audit log) |
| Market hours check | ✅ ENFORCED (9:15–15:30 IST, multi-layer) |
| Slippage protection | ⚠️ PARTIAL/GOOD (buy-side chase+collapse+3% spread guards, limit orders; no explicit market-exit max-slippage rejection) |
| **Order rate limiter** | ⚠️ **MISSING** — cooldowns + daily cap exist, but **no per-minute broker order-throttle**. Signal storms could fire many orders in quick succession (protected only by position-count caps, which the fast-path race can bypass). **This is the notable gap.** |
| **Per-user real-time alerts on execution failures** | **MISSING** — emergency/SL-fail logged + notes only, no Telegram/push to user/operator |

### Strong safety: kill-switch, circuit breakers, fail-closed guard, synthetic-data blocking, buy-side slippage guards, SL verification.

---

## 20. SIDEBAR / NAVIGATION CLEANUP

- **Sidebar:** 16 nav links, all match `/app/*` routes exactly. ✓ (No broken links.)
- **Workspace** links `<a href="/profile/">`, `<a href="/guide/">` → resolve to Django pages. ✓
- **MobileNav:** 6 links, valid, but only a subset of sidebar (missing Sniper, Reversals, Patterns, Night Plan, Backtest, Historical) — UX gap (already flagged in UI audit).
- **CLAUDE.md sidebar is stale** — documents old Django-template sidebar (`/marketdata/daily-setup/`, `/option_chain/`) which now 301-redirect to new locations / React routes.

---

## 21. DOCUMENTATION VS CODE (CLAUDE.md discrepancies)

1. **`accounts/signal_engine_v2.py` doesn't exist** — it's `optionchain/signal_engine_v2.py`, DEPRECATED. HIGH.
2. **`trade_plans` app deleted** but documented as live with URL. HIGH.
3. **BANKNIFTY lot size contradiction** — CLAUDE.md says 30; `backtest_engine.py` LOT_MAP + `futures_config.py` use 15. **Internal contradiction** for a real-money platform. HIGH.
4. Route names documented as `/option_chain/`, `/option-reversals/`, `/market-intelligence/trade-plans/` — all now 301.
5. "12 /app/* pages" — App.tsx defines 13 (+TradeTerminal, HistoricalData).
6. Tech stack — **verified accurate** (Django 4.2.11, Daphne 4.0, Channels 4.0, Celery 5.3.4, FastAPI 0.115, React 19.2, Vite 8, TS 6, Zustand 5, Razorpay √, Sentry √, whitenoise √).

---

## 22. SEVERITY ROLLUP

### CRITICAL (7)
1. `.env` live production secrets on disk — rotate immediately
2. SECRET_KEY public fallback in DEBUG
3. Broker order placed before DB write, no compensation → orphan/duplicate order
4. T1 partial exit leaves full-size broker SL → unintended net-short
5. Upstox OAuth callback IDOR/account takeover
6. render.yaml: Celery worker+beat commented out → production = no execution
7. App-level tests excluded from CI (accounts/autotrade/traps tests.py)

### HIGH (16)
1. DEBUG default; DRF AllowAny
2. Unauthenticated+csrf_exempt cost endpoints (claude_analysis_api etc.)
3. `place_option_order` broken → TradingView live buy non-functional
4. Webhook EXIT DB-only, orphaned position
5. TradingView webhook single-token auth
6. Concurrency race fast path (max_open_trades)
7. `select_for_update` SQLite fallback race
8. EOD close DB-only, no market-sell verify
9. SL enforcement gap on feed outage (NRML/no-SL)
10. No Celery task time limits
11. `generate_trade_signals` no retry/durability
12. No cache.get_or_set (stampede)
13. Early-ack Celery loses in-flight tasks
14. `TradeConsumer` unauthenticated
15. Cyclic coupling (lazy-import only)
16. CLAUDE.md docs point to dead/deleted features + BANKNIFTY lot contradiction

### MEDIUM (20+)
SL gap buffer, margin stale price, opening-range delay, upstox token SPOF, expiry holiday heuristic, dual /ws/stream, reconnection hammer, WS size limits, no WS token auth, open redirects, RATELIMIT_FAIL_OPEN, rate-limit gaps, fake-JSON logging, no metrics, N+1 scope, backtest RUNNING recovery, embed beat, `cancel_order` status, paper balance race, notification gap, autoTrade_profile DoesNotExist, CSRF-exempt internal, XSS `|safe`, vulnerable deps, lot-size docs contradiction.

---

## 23. STRENGTHS (preserve)

- **Fail-closed execution guard + 4 named circuit breakers** (broker/redis/ws/celery, Redis-persisted, auto-reset)
- **Kill switch** with audit log; **per-user isolation**; **SL-failure force-close**
- **Synthetic-data blocking** for real orders (prevents trading on estimates)
- **Order idempotency** (Redis SET NX) for same-key live orders
- **Good DB indexing** (composite indexes on hot paths)
- **Bounded cache keys** (no unbounded Redis growth)
- **Health endpoints** + Sentry + task_failure alerting
- **786-test safety suite** covering signal engine, execution guard, risk

---

## 24. PRIORITIZED RECOMMENDATIONS (in order)

**P0 — Money/security risk:**
1. Rotate ALL credentials in `.env` (assume compromised)
2. Fix Upstox OAuth callback IDOR (bind to authenticated session user, not `state` param)
3. Fix broker-order-before-DB-create (wrap in transaction; compensate/rollback on failure; dedup on retry)
4. Halve broker SL quantity after T1 partial exit (all SL paths)
5. Enable Celery worker+beat in render.yaml (or document clearly it's demo-only)
6. Add `@login_required` + remove `@csrf_exempt` from the 4 cost/DB endpoints
7. Resolve BANKNIFTY lot-size contradiction (single source via `get_index_config()`)

**P1 — Reliability/trading:**
8. Add Celery task time limits (global soft+hard)
9. Add retry/durability to `generate_trade_signals`
10. Fix EOD close to actually place broker market-sell (or verify broker square-off)
11. Fix TradingView webhook (implement `place_option_order` or remove; make EXIT place real sell + cancel SL)
12. Add `cache.get_or_set` on hot expiry caches
13. Add per-minute order rate limiter + user execution-failure alerts
14. Authenticate `TradeConsumer`; add Redis fallback channel layer / WS error handling
15. Consolidate ALL LOT_MAP usages → `get_index_config()`

**P2 — Quality:**
16. Update CLAUDE.md docs (dead features, lot sizes, current engine locations)
17. Remove/fix dead code (dual /ws/stream, dead handlers, ws_diagnostics, signal_engine_v2, redirect chains)
18. Real structured logging; add metrics endpoint
19. Add tests for `resolve_signal_outcomes` + broker API contract
20. Fix fast-path concurrency race + paper balance lock
21. Close CSRF/redirect/rate-limit gaps; rotate/upgrade vulnerable deps

---

*End of backend/system audit. Read-only. No files modified, staged, or committed.*
