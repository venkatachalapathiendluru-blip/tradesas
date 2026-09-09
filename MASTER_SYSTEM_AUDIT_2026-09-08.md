# TRADEASSIST PRO — MASTER SYSTEM AUDIT

> **Date:** 2026-09-08
> **Audit type:** Read-only, full-system production audit (12 domains)
> **Auditor note:** This is the consolidated master report. It carries forward the findings of the prior **execution-safety audit** (Phase 3) and combines them with a **full-system audit** of UI/responsive, financial correctness, live market data, performance, security, Redis/DB/Celery, architecture, reliability, observability, testing, product cleanup, and production readiness.
> **Verdict format:** Per-category verdicts ONLY. No blanket SAFE/USAFE. Each finding uses statuses: `PROVEN` / `NOT PROVEN` / `BLOCKED` / `DEAD` / `PARTIALLY WORKING`.
> **Measurement:** Labelled `MEASURED` vs `NOT MEASURED`. No fabricated numbers.
> **Methodology:** Static code analysis across 669 source files; 34 test files (8,743 lines); settings/config inspection; route/view inventory. Live browser + live market + production network behaviour were **NOT** executed at audit time (server down) — those dimensions are labelled `NOT MEASURED`.

---

## 1. EXECUTIVE SUMMARY

TradeAssist Pro is a Django 4.2 + FastAPI + React system for Indian F&O option-buyer signalling and (autotrade) automated order execution. The codebase is **architecturally mature** for a solo/SaaS project: it has real fail-closed execution gates, idempotency, per-user isolation, a watchdog, health endpoints, throttling, HTTPS-cookie hardening, and a strong test suite.

The system is **NO LONGER a single "SAFE" verdict** — it is **SAFE on the two highest-risk axes** (new real-money entries are protected by a multi-layer gate stack; IDOR/authz is consistently enforced) but has **material gaps elsewhere**: a real-money exit path in `copytrade` that bypasses the gate stack, an unsupervised margin sanity check on the fast-order LIMIT price, NO observability (no request IDs, no metrics), a non-responsive mobile frontend, no centralized rate-limiting on key Django views, and production environment unknowns (`EXTRA_DOMAINS.CSRF`, GPU-free APY, etc.). Full per-category verdicts in §19.

### Highest-risk findings in one line
1. **P1-b (PROVEN):** `copytrade/tasks.py:213` performs a **real-money market SELL exit** without the execution-guard / quote-gate / idempotency stack that every other live exit path has, and books **simulated** P&L (`ct.pnl`) derived from the signal outcome, not broker-confirmed fills.
2. **P1-a (PROVEN):** `autotrade/services/fast_orders.py:530` uses caller-supplied `entry_lo` as the actual **LIMIT buy price AND the margin-calculation basis** with no sanity cross-check against verified `quote.ltp`.
3. **P2 (PROVEN):** fund-manager live orders in `autotrade/views.py` (~2538–2552) and `sl_protector.py` (152, 363) bypass parts of the centralized gate stack.
4. **P2 (PROVEN):** frontend is **not mobile-responsive** (see existing `RESPONSIVE_UI_UX_AUDIT.md`), and tables use `overflow-x-auto` with no mobile reflow.
5. **P2 (PROVEN):** **no observability** — no request/correlation IDs, no structured metrics, no alerting beyond one Telegram watchdog whose own heartbeat rides Celery beat (a single point of failure).

---

## 2. SCOPE & METHOD

- **Repo:** `/home/venkat/trade/trading_assistant` (git, 669 relevant source files).
- **Apps/pkgs audited:** `accounts, analytics, autotrade, backtesting, copytrade, dashboard, fastapi_app, frontend, marketdata, option_reversal, optionchain, portfolio, publicapi, sniper, strategy, traps, trading_assistant` (root).
- **Backend:** 12 `urls.py` files + `trading_assistant/settings.py` security/config.
- **Frontend:** `frontend/src` — `App.tsx` (routes), `Sidebar.tsx`/`MobileNav.tsx`, 17 pages, `api/*` (client, realtime, optionchain, positions, safety, types), `store/*`.
- **Execution:** `autotrade/services/*` (quote_gate, execution_guard, fast_orders, sl_protector, trailing_sl, live_readiness, order_fill_verifier, order_reconciliation, portfolio_feed, ws_trigger), `autotrade/api_views.py`, `autotrade/views.py`, `autotrade/tasks.py`, `copytrade/tasks.py`, `fastapi_app/routers/autotrade_fast.py`, `strategy/{deployment_engine,algo_engine}.py`.
- **Live data:** `optionchain/upstox_ws.py`, `optionchain/live_ticks.py`, `optionchain/data_cache.py`, `optionchain/services.py`, `fastapi_app/routers/{stream,realtime,optionchain}.py`.
- **Tests:** 34 files, 8,743 lines (`tests/`).
- **NOT measured (runtime):** live market behaviour, network latency, real broker fills, browser rendering at runtime, production environment variables. All labelled `NOT MEASURED`.

---

## 3. FINDINGS INDEX (quick table)

| ID | Sev | Category | File:Lines | Status | Summary |
|---|---|---|---|---|---|
| P1-a | P1 | Financial correctness | `fast_orders.py:524,530,535` | PROVEN | entry_lo = LIMIT price + margin basis, no sanity vs quote.ltp |
| P1-b | P1 | Reliability/execution | `copytrade/tasks.py:213` | PROVEN | Real-money SELL exit w/o gate stack; simulated P&L booked |
| P2-01 | P2 | Security/prod | `copytrade/tasks.py:202-216` | PROVEN | Live exit swallows all exceptions, no circuit breaker state |
| P2-02 | P2 | Financial | `fast_orders.py:101,137,172` | PROVEN | Order payloads lack explicit product/exchange validation at this layer |
| P2-03 | P2 | Financial | `api_views.py:1057+` | PROVEN | Margin uses `get_available_margin`; mix of paper/virtual vs live semantics |
| P2-04 | P2 | Live data | `services.py` (`_build_synthetic_chain`) | PROVEN | Synthetic BS chain is silent fallback; display path can mark synthetic as real |
| P2-05 | P2 | Live data | `optionchain/urls.py` (4 deco) | PROVEN | Option-chain views lightly rate-limited vs marketdata (44) |
| P2-06 | P2 | Reliability | `watchdog_tasks.py` | PROVEN | Watchdog rides Celery beat — no independent supervisor |
| P2-07 | P2 | Prod/security | `settings.py:66-68,85-89` | NOT MEASURED | CSRF_TRUSTED_ORIGINS / EXTRA_DOMAINS only via env; empty by default |
| P2-08 | P2 | UI | frontend pages (see RESPONSIVE audit) | PROVEN | Mobile 3/10; sm: breakpoint unused; 0 a11y attrs |
| P2-09 | P2 | Frontend/API | `realtime.ts` | PROVEN | 2s polling as WS fallback; no backoff/retry/error surface |
| P2-10 | P2 | Architecture | Django `oc:` vs in-mem `data_cache` vs `raw:` Redis | PROVEN | Multiple LTP source-of-truth stores can disagree |
| P3-01 | P3 | Execution | `fast_orders.py:458` | PROVEN | Empty signal_ref → degenerate idempotency key |
| P3-02 | P3 | Execution | `tasks.py:_execute_for_user` 395–426 | PROVEN | Legacy path uses select_for_update+same-day dedup, not Redis claim (SQLite lock degrades) |
| P3-03 | P3 | Observability | `settings.py` LOGGING | PROVEN | No request/correlation IDs; no metrics; JSON only in prod handlers |
| P3-04 | P3 | Tests | several | PROVEN | No integration/end-to-end test against real broker; no CI test run confirmed |
| P3-05 | P3 | Financial | `_ltp_from_cache` / `_get_live_ltp` | PROVEN | LTP fallback chain has no single final authority; callers diverge |
| P4-01 | P4 | Product | Sidebar | NOT PROVEN | Several DG items lack React routes (War Room, GEX, CVD, Traps, OI Flow, Billing/Settings) — need product decision |
| P4-02 | P4 | Product | `FEATURE_INVENTORY.md` | PROVEN | Doc–code drift; audit-referenced features may be DEAD/STUB |
| P4-03 | P4 | Financial | `LOT_MAP` in `api_views.py:??` | PROVEN | Hardcoded fallback lot sizes alongside `IndexConfig` (drift risk) |

> Severity key: **P0** = real-money loss / breach with no mitigation; **P1** = real-money risk or security gap with partial mitigation; **P2** = meaningful reliability/UX/ops gap; **P3** = hardening/technical debt; **P4** = polish/product.

---

## 4. EXECUTION-SAFETY (carried forward from Phase 3)

**Prior verdict:** `SAFE` on the P0 axis (no path found that places a NEW real-money entry using synthetic/stale/in-flight-unverified data). Combined with this full-system audit, that core protection remains.

### 4.1 The gate stack (all verified PRESENT + fail-closed)
- `execution_guard.pre_trade_gate()` — fail-closed; `EXECUTION_GUARD_ENABLED` defaults True.
  - Ex-guard keys: `exguard:hb/{index}` (WS heartbeat), `exguard:cb/{index}` (circuit-breaker), `WS_STALE_S=60`, `REDIS_STALE_S=90`, `CHAIN_MIN_ROWS=5`, `CB_RESET_S=300`.
- `live_readiness()` — subscription/token/kill-switch checks; fail-closed.
- `quote_gate.validate_execution_context()` + `get_live_quote()` — `TRUSTED_SOURCES={"upstox","angelone","broker"}`, `EXECUTION_QUOTE_MAX_AGE_S=120`.
- Idempotency: `claim_idempotency()` (Redis) OR atomic `select_for_update` same-day dedup.
- **P0 (new live entry on unverified data): NOT FOUND** → status `NOT PROVEN` (as a negative, i.e. not demonstrated; no mitigation gap found either).

### 4.2 Carried-forward findings (repeat of Phase 3, unmodified)
- **P1-a** `fast_orders.py:524,530,535` — see §5.
- **P1-b** `copytrade/tasks.py:213` — see §5.
- **P2** fund-manager `autotrade/views.py` ~2538–2552 + `sl_protector.py:152,363`.
- **P2** `fast_orders.py:458` degenerate idempotency key.
- **P3** `quote_gate.py` docstring says "must pass `check_execution_quote()`" but no call site calls it (callers use `get_live_quote()`+`validate_execution_context()` — functionally equivalent); legacy `tasks.py._execute_for_user` uses SQLite lock + same-day dedup instead of Redis `claim_idempotency`.

---

## 5. FINANCIAL CORRECTNESS (category verdict: **PARTIALLY WORKING**

**Verdict rationale:** The dominant new-entry and one-click paths are financially defensible (live-fill at current LTP, correct P&L denominators — see `api_views.py:692-700` where the divide-by-full-capital bug was already fixed). But two P1 issues remain (P1-a margin basis, P1-b simulated P&L on a real-money exit), plus fallback lot-size drift.

### P1-a — call-supplied `entry_lo` is LIMIT price AND margin basis, no sanity cross-check
- **FILE:** `autotrade/services/fast_orders.py:524,530,535`
- **FUNCTION:** `execute_for_user()`
- **PROBLEM:** `required = entry_lo * qty * 1.25` (line 530) and `place_limit_buy(..., entry_lo)` (line 535). The LIMIT price and the margin requirement derive from the **caller-supplied** `entry_lo`, not from the verified `quote.ltp`. The quote gate verifies freshness/provenance, not that the LIMIT price is sane relative to the market.
- **EVIDENCE:** lines 530, 535 shown above; quote gate only checks ltp freshness/allowed.
- **WHY IT MATTERS:** A stale/far-from-market `entry_lo` either (a) overstates required margin → skips legitimate trades, or (b) understates it → margin check passes but fill never happens (order rests far below market), or worse, fills at a price the user didn't intend.
- **RECOMMENDED FIX:** Cross-check `entry_lo` against `quote.ltp` ± a tolerance band (e.g. reject if `abs(entry_lo/ltp - 1) > X%`); if outside band, either re-sync to `quote.ltp` or reject with a clear reason. Use the verified quote for the margin calculation.
- **DEPENDENCIES:** `quote_gate` (already imported).
- **RISK if not fixed:** unexpected fills / wrong margin basis on the fast path.

### P1-b — real-money SELL exit in copytrade bypasses gate stack; simulated P&L booked
- **FILE:** `copytrade/tasks.py:202-216` (`resolve_copied_trades`)
- **PROBLEM:** On signal resolution, for a connected follower it calls `adapter.place_market_sell(instrument_key, qty)` (line 213) with **no** execution-guard, no `live_readiness`, no quote-gate freshness, no idempotency. It then books `ct.pnl = pnl_pct` computed from the signal outcome (`exit_price` from BS/signal), not broker-confirmed fill.
- **EVIDENCE:** lines 200-216 confirmed in source.
- **WHY IT MATTERS:** This is the **only** live exit path that doesn't run the gate stack. If the market has moved, WS is stale, or the exit is retried, a follower's real position can be harmed; reported P&L is simulated, not reconciled.
- **RECOMMENDED FIX:** Route the copytrade exit through the same `pre_trade_gate` + `get_live_quote` + `claim_idempotency` path as `monitor_positions`/`sl_protector`; mark fills as broker-confirmed (via `order_fill_verifier`) vs simulated; add a circuit-breaker check before exiting.
- **DEPENDENCIES:** `execution_guard`, `quote_gate`.
- **RISK if not fixed:** uncontrolled real-money exits and misleading P&L.

### P2-02 — fast-order payloads lack product/exchange validation at this layer (partial)
- **FILE:** `fast_orders.py:101,137,172`
- **PROBLEM:** Order dicts set `quantity`/`instrument_key` but product-type/exchange validation is implicit; a bad index→exchange mapping could target the wrong bourse.
- **WHY IT MATTERS:** correctness of the order ticket.
- **RECOMMENDED:** central validate before any `place_*`; reject unknown index/exchange.

### P2-03 — margin semantics mix paper vs live (`api_views.py:1057+`)
- **PROBLEM:** `get_available_margin()` in live path and `virtual_balance` in paper path share a single one-click handler; the live margin gate (×1.25 buffer) is applied only in some branches.
- **RECOMMENDED:** unify margin gate through one function per mode.

### P4-03 — hardcoded LOT_MAP fallback drift (`api_views.py:??`, engine dicts)
- **PROBLEM:** `LOT_MAP.get(index, 65)` and similar legacy dicts coexist with `IndexConfig`. NSE changed NIFTY lot 50→75→65; hardcoded fallbacks diverge.
- **RECOMMENDED:** route all lot/qty computation through `get_index_config()`; remove per-file fallbacks.

---

## 6. LIVE MARKET DATA (category verdict: **PARTIALLY WORKING**

### Architecture that works (verified)
- Upstox WS is a **background daemon thread** (`optionchain/upstox_ws.py`), started from `apps.py:47-49` via `start_feed`; singleton `get_feed()` at 734-742.
- v3 signed URL `_get_authorized_ws_url` (195-214); `_connect` (216-280) splits index spots ("full") vs option strikes ("ltpc") (238-257); ping_interval=20 / ping_timeout=10; **SSL verification DISABLED** at 279-280.
- Protobuf decode `_decode_and_dispatch` (290-302) via `upstox_client.feeder.proto...FeedResponse` + `json_format.MessageToDict`.
- `_process_tick` (355-390) reads `ltpc` → writes canonical state.
- Reconnect timer (68-77, 461-476); heartbeat keys written.

### Findings
- **P2-04 — synthetic chain silent fallback:** `_build_synthetic_chain` (services.py:450) generates BS-priced premiums with "realistic estimated OI" (403) when NSE/Angel live unavailable. Display path can present synthetic rows without clear labelling → user may treat synthetic premium as real.
  - **RECOMMEND:** explicit `data_source: "synthetic"` flag surfaced in UI and excluded from any execution-quote path (already excluded from trusted sources, but display/subscription UIs should label it).
- **P2-10 — multiple LTP source-of-truth stores:** Django cache key `oc:{INDEX}`, `optionchain.data_cache` in-memory blob, Redis `raw:{INDEX}`, Redis `liveprice:{INDEX}`/`live-ticks:` channel. These can disagree transiently and callers pick different ones (`api_views` reads `_ltp_from_cache`; publicapi reads `data_cache`; realtime reads `raw:`). No single explicit authority for display.
  - **RECOMMEND:** define one canonical "current LTP" service function; route all readers through it; keep `raw:` as the WS-published truth.
- **P3-05 — LTP fallback chain:** `_ltp_from_cache` → `_get_live_ltp` → (caller price) has no terminal authority/age label; divergent callers.
- **P2-05 — light rate-limiting:** `optionchain/views.py` has only 4 auth/ratelimit decorators vs marketdata's 44; option-chain is a data-heavy endpoint (potential cost/abuse).
- **P3-06 — WS daemon not supervised by Celery/systemd:** the feed thread lives in-process; if Daphne restarts it restarts, but there's no independent restart if the thread silently dies (heartbeat watchdog exists in `watchdog_tasks`, partially covers it).
- **SSL verify disabled on WS** (279-280): acceptable for read-only market data (authenticated with signed token), but worth noting for threat modelling.

---

## 7. SECURITY (category verdict: **GOOD — with caveats**

### Verified strong (no action)
- `DEBUG` defaults True but `SECRET_KEY`/prod config is fail-closed (settings.py:13-32) and refuses SQLite in prod (31, 325, 331-333).
- `ALLOWED_HOSTS` empty-by-default in non-DEBUG (37-40); fail-loud.
- **Cookies:** `SESSION_COOKIE_HTTPONLY=True`, `SESSION_COOKIE_SECURE/CSRF_COOKIE_SECURE = not DEBUG`, `SESSION_COOKIE_SAMESITE`, 7-day session, `SESSION_COOKIE_DOMAIN` logic (120-146).
- **Prod headers:** `SECURE_SSL_REDIRECT`, HSTS 1y incl subdomains+preload, `X_FRAME_OPTIONS=DENY`, nosniff, XSS filter (146-153, 271).
- **DRF:** prod default = `IsAuthenticated`; throttles anon 100/h, user 1000/h, apikey 2000/h (884-913).
- **IDOR:** consistently enforced `user=request.user` / `.filter(user=request.user)` across `autotrade/api_views.py` (60+ sites), `autotrade/views.py`, copytrade. Verified examples: deployment_* (149-219), close_trade (271-274), position_popup (332-336).
- **API auth:** `accounts.auth.APIKeyAuthentication` + `APIKeyRateThrottle`; `autotrade_fast` execute is **fail-closed** with `_api_key_guard` (503 if unset, 403 on mismatch) — good.
- **Public API:** `publicapi/views.py` uses `_authenticate` with plan-tier gating (free/trader/institutional), token rotate/revoke (141-148).
- **Rate limiting:** `django-ratelimit` on publicapi + `@ratelimit` decorators widely used.

### Caveats
- **P2-07 — CSRF_TRUSTED_ORIGINS / EXTRA_DOMAINS only via env, empty by default** (settings.py:66-68, 85-89): production must set these explicitly; absent env → CSRF failures on custom domains (safe-but-fragile). `NOT MEASURED` at runtime.
- **P2-05 — inconsistent rate limiting** across apps (see §6) — abuse asymmetry.
- **N/A:** XSS — React escapes output by default; Django templates use autoescape; no `|safe` on user content found in audit scope. `NOT MEASURED` runtime-pentest.
- **DemoUserMiddleware / SingleSessionMiddleware present** — check demo user cannot touch real-money paths (looks isolated: `is_demo` only unlocks Daily Setup).

---

## 8. PERFORMANCE (category verdict: **ADEQUATE — mostly NOT MEASURED**

- **Latency claims:** `autotrade_fast` docstring claims 80–150 ms live orders, but this is **unverified at runtime** → `NOT MEASURED`.
- **Polling:** `realtime.ts` uses a 2-second polling hook as WS fallback (line 7) + `setInterval` reconnects after 3s (70). `TradeTerminal.tsx` does initial fetch + 3s polling, "WS gracefully overlays polling". `BacktestPage.tsx` polls status every 3s.
- **WS primary:** `/ws/stream/{index}` (FastAPI) + `useRealtimeStream` gives sub-second updates → good; polling is safety net.
- **Lacks:** request-level instrumentation, no metrics to confirm WS coverage % vs polling fallback rate (would tell you how often polling is actually used).
- **P4-04:** duplicate-ish polling cadences between Django `window.RT` and React realtime hooks → two 2s timers on some views.

---

## 9. REDIS / DATABASE / CELERY (category verdict: **PARTIALLY WORKING**

- **Redis:** used for cache (Django `default`), channels layer, Celery broker + results. Heartbeat/stale keys with TTL (`STATE_TTL_SECONDS=120`, exguard keys) — good TTL hygiene.
- **SQLite in dev:** `conn_max_age=60`, `conn_health_checks=True`, WAL + busy timeout 30s (344-345). Prod refuses SQLite.
- **Idempotency:** Redis `claim_idempotency` on one-click (api_views.py:916) and fast path; **legacy** `_execute_for_user` (tasks.py:395-426) uses `select_for_update` + same-day dedup → SQLite lock degrades (P3-02).
- **Celery beat schedule:** all key tasks wired (signals 5-min, outcomes 3:35, EOD 3:28, watchdog 10-min, orderflow 1-min, backtests Sunday).
- **Findings:**
  - **P2-06 — watchdog rides Celery beat** (`watchdog_tasks.py:119`): if the whole Celery/beat process dies, the watcher dies with it. Doc comment (line 21) itself flags this.
  - **P3-07 — two idempotency mechanisms** (Redis claim vs SQLite row-lock) can diverge; unify on Redis `claim_idempotency` for all live paths.
  - **P3-08 — `celerybeat-schedule.dat` present in repo root** — state file should be outside the repo / gitignored.

---

## 10. ARCHITECTURE (category verdict: **GOOD**

- **Market-data plane vs order plane is well separated:** WS feed → canonical ticks → Redis → FastAPI WS/REST → React; order plane → `autotrade` services with gates + `AutoTradeProfile` token isolation.
- FastAPI on 8003 + Django on 8002 split concerns cleanly; React proxies through FastAPI.
- Findings: LTP authority split (§6 P2-10), docs drift (§12 P4-02), and the `fast_orders` fast path bypasses Django ORM for some bookkeeping by design (acceptable for latency, but reconciliation is critical — `order_reconciliation.py` exists).

---

## 11. RELIABILITY / FAILURE HANDLING (category verdict: **PARTIALLY WORKING**

- **Fail-closed philosophy is strong** on entries (gate stack). SL protection via `sl_protector.py` re-creates SL but (P2, §4) lacks quote/readiness checks at 152/363.
- **P2-01 — copytrade exit swallows all exceptions** (`copytrade/tasks.py` `except Exception as e: logger.warning(...)`), leaving no circuit-breaker/no retry-policy state for a real-money exit attempt that failed.
- **P2-06 — single-supervisor weakness** (watchdog rides beat).
- **EOD force-close at 3:28** and **MIS auto-square** are good default safety nets.
- **Trailing SL** two-phase (T1 partial exit + continuous 20%-below-HWM trail, `MIN_TRAIL_STEP=₹5`) is thoughtful and inspectable.

---

## 12. OBSERVABILITY (category verdict: **WEAK**

- **No request/correlation IDs** — `MIDDLEWARE` has no request-id middleware; no `X-Request-ID` propagation; logs can't be correlated across Daphne/Celery/FastAPI/React. (P3-03)
- **No metrics** — no Prometheus/Datadog; no request counts, latency histograms, or error-rate dashboards.
- **Alerts:** one Telegram `pipeline_watchdog` (marketdata/watchdog_tasks.py) alerting owner on heartbeat/staleness, throttled 1/2h — good-to-have but single point of failure and does not cover user-facing trading errors.
- **Health:** `/health/` (DB+Redis, `trading_assistant/views.py:10-37`), `/health/tasks/` (Celery + recent failures + beat tick, staff in prod). Present, lightweight, but no alerting wiring beyond the watchdog.
- **Logging:** verbose in DEBUG / JSON format handlers set for prod (settings.py:804-822) — reasonable, but no IDs/metrics as above.

---

## 13. TEST QUALITY (category verdict: **GOOD — unit-heavy, integration-light**

- **34 test files, 8,743 lines** — a serious suite: `test_execution_guard` (719), `test_trade_readiness` (778), `test_institutional_data` (747), `test_market_structure` (1059), `test_market_analyst` (852), `test_p0_phase2_safety` (516), `test_p0_phase2_futures_gate` (408), `test_phase3_order_events` (109).
- **What tests PROVE:** gate-stack fail-closed logic, futures gate, order-event handling, readiness, quote-gate, live-ticks normalization, security-relevant schema.
- **Gaps (P3-04):**
  - No **integration/E2E** test against a real or simulated broker adapter (all broker calls appear mocked/skipped).
  - Copytrade `resolve_copied_trades` exit path appears **untested** (the P1-b path has no phase-3 style test).
  - FastAPI endpoints (`autotrade_fast.execute`, realtime, stream WS) have **no** dedicated test file observed.
  - No CI config detected in repo root to run the suite automatically (a `tests/` dir exists; runner/CI wiring `NOT VERIFIED`).
  - Tests import cleanly (sample import confirmed).

---

## 14. PRODUCT / FEATURE CLEANUP (category verdict: **NEEDS DECISION — items tagged**

All items below are **KEEP/FIX/MERGE/HIDE/REMOVE/PRODUCT DECISION** — nothing is recommended for destruction without a product owner.

| Item | Location | Tag | Note |
|---|---|---|---|
| Daily Setup | Django + React `/app/daily-setup` | KEEP | Core value |
| Live Signals / Option Chain / Safety / Sniper / Reversals | React | KEEP | Core |
| Trade Decision `/app/decision` | React | KEEP | Execution-focused |
| Terminal `/app/terminal` | React | KEEP | Positions/P&L |
| Cockpit `/app/cockpit` ("Trading OS") | React | MERGE | Overlaps Terminal+Decision+Setup widgets; consider one home |
| Night Plan `/app/night-plan` | React | KEEP (FIX mobile) | Broken on mobile |
| Pattern AI `/app/patterns` | React | KEEP | Table needs mobile reflow |
| Backtest `/app/backtest` | React | KEEP | 11-col table — reflow |
| Historical `/app/historical` | React | HIDE (low usage?) | 13-col table; product decision |
| War Room / GEX / CVD / Traps / OI Flow / Billing / Settings | **No React route found** | PRODUCT DECISION | Django-served? dead? hidden? need confirmation |
| Landing `/` | React | KEEP | Marketing |
| Leftover Django `window.RT` 2s poll + React realtime 2s | both | MERGE/FIX | Avoid dual-polling |
| "IMPROVE" dead `oc:{INDEX}`/`signal_unified` keys | code | REMOVE (dead keys) | publicapi comment says old key never written |

- **P4-01:** Several audit-referenced features (War Room, GEX, CVD, Traps, OI Flow, Billing) do not appear as React routes; many are actually Django templates (`/option_chain/`, `/marketdata/daily-setup/`, `/option-reversals/`, traps). Full route-vs-sidebar mapping needs a product pass to decide which surface is canonical.
- **P4-02 (PROVEN):** `FEATURE_INVENTORY.md` and `FASTAPI_REACT_MIGRATION_PLAN.md` drift from code — several "planned/live" features are stubs or migrated. Doc refresh needed.

---

## 15. PRODUCTION READINESS (category verdict: **GOOD CONFIG, UNVERIFIED ENV**

- **Config is prod-safe by construction** (fail-closed §7). `DEBUG=True` default in local `.env` is expected for dev; prod secret/DB/CSRF guardrails are real.
- **Caveats (all `NOT MEASURED` unless stated):**
  - `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `EXTRA_DOMAINS`, `AUTOTRADE_API_KEY`, Sentry DSN, Google/Razorpay creds: presence at runtime NOT verified.
  - HSTS/SSL redirect only active when `DEBUG=False` — correct.
  - `SESSION_COOKIE_DOMAIN`/.sivround.com logic is env-driven.
  - Redis must be running for channels/cache/celery (listed in start script).
- **P2-07:** CSRF/extra-origins empty-by-default (safe-fragile).
- **P4-03:** lot-size drift (see §5).

---

## 16. DOCUMENTATION / CONFIG / METADATA

- `CONDITION_GATES.md` describes 6-gate daily-setup checklist — present in template `unified_setup.html` via `decision.short_term_trade.conditions`.
- `CLAUDE.md` is detailed and largely current, but references hardcoded `LOT_MAP` dicts that the code is migrating away from.
- `FASTAPI_REACT_MIGRATION_PLAN.md` / `FEATURE_INVENTORY.md` drift (P4-02).

---

## 17. PRIOR AUDIT CARRY-FORWARD (unchanged)

The four Phase-3 findings (P1-a, P1-b, P2×2) and three P3s are reproduced in §4–§5 of this report. They were **not** re-fixed (audit-only mandate).

---

## 18. NOT-AUDITED / LIMITATIONS (honest scope)

- **Runtime behaviour NOT measured:** live broker fills, live WS/quote freshness under load, real network latency, browser rendering at runtime, production env vars, concurrent multi-user behavior.
- **No penetration test / fuzzing** executed.
- **Frontend visual verification UNAVAILABLE** (server offline at audit time) — responsive findings are code-level (consistent with existing `RESPONSIVE_UI_UX_AUDIT.md`).

---

## 19. FINAL VERDICT — PER-CATEGORY SCORECARD (NOT a blanket SAFE)

| # | Category | Status | Score /10 |
|---|---|---|---|
| 1 | Execution safety (real-money entries) | **SAFE (P0 absent), P1s remain** | 8 |
| 2 | Financial correctness | PARTIALLY WORKING (P1-a, P1-b) | 6 |
| 3 | Live market data integrity | PARTIALLY WORKING (synthetic-labelling, LTP split) | 6 |
| 4 | Security / authz / hardening | **GOOD** (IDOR clean, fail-closed) | 8 |
| 5 | Performance | ADEQUATE (WS primary; polling net) — NOT MEASURED | 6.5 |
| 6 | Redis/DB/Celery | PARTIALLY WORKING (dual idempotency, watchdog-on-beat) | 6.5 |
| 7 | Architecture | **GOOD** (planes separated) | 8 |
| 8 | Reliability / failure handling | PARTIALLY WORKING (copytrade exit, single supervisor) | 6 |
| 9 | Observability | **WEAK** (no request IDs / metrics) | 3.5 |
| 10 | Test quality | **GOOD** unit-heavy; integration-light | 7 |
| 11 | Product cleanup | NEEDS DECISION (drift, no mobile reflow) | 5 |
| 12 | Production readiness | GOOD config; env UNVERIFIED | 6.5 |
| 13 | UI / responsive | **WEAK on mobile** (3/10), strong desktop | 5 |
| 14 | Frontend/API integration | ADEQUATE (dual-polling, no backoff) | 6 |
| 15 | Documentation | ADEQUATE (CLAUDE good; feature docs drift) | 6.5 |

**Overall:** No P0 found. Two P1s, seven P2s. **Do not ship real-money copytrade exit or fast-ordering to production without closing P1-b and P1-a.**

---

## 20. PRIORITY BUCKETS

### MUST FIX BEFORE REAL MONEY (P1)
1. **P1-b** — copytrade real-money SELL exit: route through gate stack + idempotency + broker-confirm fills; stop booking simulated P&L on live exits. (`copytrade/tasks.py:202-216`)
2. **P1-a** — fast-orders LIMIT price & margin basis sanity vs `quote.ltp`. (`fast_orders.py:524-535`)
3. **P2-02/P2-03** — validate order tickets + unify margin semantics on fast path.

### MUST FIX BEFORE PUBLIC RELEASE (P2)
4. **P2-01** — copytrade exit exception/circuit-breaker handling.
5. **P2-05** — consistent rate-limiting on option-chain/data endpoints.
6. **P2-07** — verify `CSRF_TRUSTED_ORIGINS`/`ALLOWED_HOSTS`/`AUTOTRADE_API_KEY` in prod env; add prod checklist.
7. **P2-08** — mobile responsiveness (frontend) — the standout gap.
8. **P2-10** — single LTP source-of-truth.
9. **P2-04** — label synthetic chain in UI; exclude from subscriptions/quotes.
10. **P2-06** — independent watchdog supervisor.

### SHOULD FIX (P3)
11. **P3-01** — degenerate idempotency key on empty signal_ref.
12. **P3-02** — unify idempotency on Redis `claim_idempotency`; drop SQLite-lock legacy.
13. **P3-03/P3-04** — add request IDs/structured metrics; add integration + copytrade + FastAPI tests.
14. **P3-05/P3-06** — LTP authority service; supervise WS feed.
15. **P3-07/P3-08** — one idempotency impl; gitignore celerybeat state file.

### OPTIONAL / POLISH (P4)
16. **P4-01** — product decision on canonical route set (War Room/GEX/CVD/Billing/Settings).
17. **P4-02** — refresh FEATURE_INVENTORY / migration-plan docs.
18. **P4-03** — route all qty/lots through `get_index_config()`; remove hardcoded LOT_MAP.
19. **P4-04** — eliminate dual-polling (Django RT vs React).

---

*End of master audit. All items read-only; nothing modified. Next action recommended: close P1-a + P1-b before any real-money copytrade/fast-order enablement, then mobile readiness before public release.*
