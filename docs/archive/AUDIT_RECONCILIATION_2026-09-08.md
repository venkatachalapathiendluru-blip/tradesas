# AUDIT RECONCILIATION — 2026-09-08

**Scope:** Reconcile four audits against the **current working tree**:
1. `MASTER_SYSTEM_AUDIT_2026-09-08.md` (backend master)
2. `SYSTEM_AUDIT.md` (backend/infra/security/financial/reliability)
3. `RESPONSIVE_UI_UX_AUDIT.md` (frontend responsive)
4. `PRODUCTION_READINESS_AUDIT` (delivered in prior conversation; no file)

**Mode:** READ-ONLY. No source files modified. Report only.

**Tree state:** `git checkout main @ 1896a21`; 71 tracked files modified (WIP, +1711/−503), 96 porcelain entries incl. untracked audit docs. All verdicts below were re-verified against live source in this tree on 2026-09-08.

**Verdict keys:** `CONFIRMED` (true in current tree) · `ALREADY FIXED` (audit was stale; tree is safe) · `FALSE POSITIVE` (audit claim incorrect) · `CONTEXTUAL` (depends on deployment/env) · `NOT PROVEN` (needs live broker/auth/runtime).

---

## 1. P0 / CRITICAL FINDINGS RECONCILIATION

| ID | Finding | Verdict | Evidence (current tree) | Real-money impact | Audit source | Next phase |
|---|---|---|---|---|---|---|
| P0-1 | Live production secrets in `.env` (Razorpay LIVE, Upstox, Angel, Anthropic, Telegram, Google) | **CONFIRMED** (class: operational) | `.env` contains live keys; `git check-ignore .env` → IGNORED; `git ls-files .env` → untracked; `git log --all -- .env` → **never committed**. Risk = local-disk/backup exposure only, NOT repo history | Credential compromise if disk/backup leaks | SYSTEM §1.1 / PROD | **Phase 1 — rotate keys**, keep ignored |
| P0-2 | Broker BUY placed before `AutoTrade` DB row; no transaction/compensation | **CONFIRMED** | `autotrade/tasks.py:578` `buy_order_id = adapter.place_market_buy(...)` → `:618` `AutoTrade.objects.create(...)` outside any `atomic()`; failure/create raises → live BUY with no DB row → no SL, no monitor, no EOD. `@autoretry_for((ConnectionError, TimeoutError))` can duplicate broker order | High — orphaned/duplicate live position | SYSTEM §3.1 / MASTER / PROD | **Phase 1** |
| P0-3 | T1 50% exit leaves full-size broker SL | **CONFIRMED** | T1 handler `tasks.py:1042-1055` halves in DB only (`half_exited=True`), never cancels/recreates broker SL. `recreate_sl_order` (`sl_protector.py:114`) uses `qty = trade.quantity` (full) for trails. `_execute_live_market_exit` (`tasks.py:1154-1177`) correctly sells remaining qty, but the *passive* SL stays full → gap below SL sells full qty vs half position = **unintended net-short** | High — net-short short position | SYSTEM §3.2 / MASTER / PROD | **Phase 1** |
| P0-4 | FastAPI `/api/v2/autotrade/execute` guaranteed 500 | **CONFIRMED** | `fastapi_app/routers/autotrade_fast.py:112` passes `idempotency_key=req.idempotency_key`; `autotrade/services/fast_orders.py:617` `execute_all_users(signature)` has **no `idempotency_key` param** → TypeError → 500. Feature non-functional | Kills the flagship fast-execute path (silently broken) | MASTER / PROD / prior audit | **Phase 1** |
| P0-5 | Unauthenticated + `@csrf_exempt` cost/DB endpoints | **CONFIRMED** | `claude_analysis_api` `marketdata/views.py:13731`, `analyst_refresh_api` `marketdata/analyst_views.py:47`, `scan_patterns_api` `views.py:3966`, `today_data_api` `views.py:4161` — all `@csrf_exempt`, none `@login_required`. `claude_analysis_api` = paid Anthropic quota exhaustion (cost/DoS) | Financial (paid API) + DB scan DoS | SYSTEM §1.4 / PROD | **Phase 1** |
| P0-6 | Upstox OAuth callback IDOR / account takeover | **ALREADY FIXED** | `marketdata/views.py:15355-15388` now rejects unsigned state (`signing.loads(state, salt="upstox-oauth-state", max_age=600)`), requires session binding (`stored_state == state`), and requires `uid == request.user.id` when authenticated. `connect_upstox` (`autotrade/views.py:371-433`) issues signed `signing.dumps({"uid", "nonce"})`. Legacy `state=autotrade_{uid}` branch **removed** (grep: zero `startswith("autotrade_")`). Docstring documents the IDOR fix | None (mitigated) | SYSTEM §3.3 / §14 / MASTER / PROD | None — regression test recommended |
| P0-7 | render.yaml: Celery worker + beat commented out → production = no execution | **CONFIRMED — CONTEXTUAL** | `render.yaml:88-167` worker/beat fully commented, "staying on free plan (2026-07-17)", `PRODUCTION_LIKE=true` flag bypasses config checks. If Render is the production target → no signals, no autotrade, no SL/target monitor, no EOD, no resolution. **No evidence any Render service is live**; local deploy (`start_trading.sh`) runs Celery | Depends on deploy reality | SYSTEM §16.1 / PROD | **Product decision (F-1)** |
| P0-8 | App-level TestCase tests excluded from CI | **CONFIRMED — reclassify P1** | `pytest.ini:3-4` `python_files=tests/test_*.py`, `testpaths=tests`; CI `ci.yml:82` `python -m pytest tests/`. `accounts/tests.py` (11), `autotrade/tests.py` (6), `traps/tests.py` (7) = **24 methods never run**. `--cov-fail-under=12` floor | No direct money risk; gates quality | SYSTEM §15.1 / PROD | Phase 2 |
| P0-9 | Webhook `EXIT` DB-only, live position orphaned at broker | **CONFIRMED** | `autotrade/api_views.py:1625-1634` sets `status="CLOSED"` + `exit_reason="WEBHOOK"`, no broker SELL, no SL cancel → orphan position, monitoring stops | High — unmanaged live position | SYSTEM §3.8 / PROD | **Phase 1** |

---

## 2. P1 / HIGH FINDINGS RECONCILIATION

| ID | Finding | Verdict | Evidence | Real-money impact | Audit source | Next phase |
|---|---|---|---|---|---|---|
| P1-1 | `DEBUG=true` default + DRF `AllowAny` | **CONFIRMED** (class: env) | `settings.py:13` default `"True"`; `.env:6` `DEBUG=true`; `settings.py:890-898` `AllowAny` iff DEBUG else `IsAuthenticated` | Only exposed if a DEBUG box is reachable | SYSTEM §1.3, §13 / PROD / MASTER | Phase 2 |
| P1-2 | `SECRET_KEY` public fallback | **CONFIRMED — mitigated** | `settings.py:25` `_SECRET_KEY or "dummy-dev-only-key-not-for-production"`, but `:22-23` **hard-fails in production** (`not DEBUG` or `PRODUCTION_LIKE`). Only falls back when DEBUG=true | Cookie/CSRF/Fernet forge if DEBUG public | SYSTEM §1.2 / PROD | Phase 2 (fold into P1-1) |
| P1-3 | `place_option_order` broken → TradingView live BUY non-functional | **CONFIRMED** (fail-closed by luck) | Zero `def place_option_order` in repo (grep exit 1). Imported at `autotrade/api_views.py:1613`, `autotrade/views.py:2125` → ImportError caught (`api_views.py:1618`) → `{"ok": false}`. No live order can fire → **safe, but feature dead** | None (can't fire); must remove or implement | SYSTEM §3.9 / §18 / PROD | Phase 2 |
| P1-4 | TradingView webhook single-token auth | **CONFIRMED** | `autotrade/api_views.py:1579-1622` `@csrf_exempt`; auth = `webhook_token` in body; no signature/rate-limit/IP. Current blast radius limited by P1-3 (BUY broken) + P0-9 (EXIT DB-only) | Medium once BUY fixed | SYSTEM §3.10 / §14 / PROD | Phase 2 (fix or disable webhook) |
| P1-5 | Fast-path `max_open_trades` race | **CONFIRMED** | `fast_orders.py:273-276` plain `count()` no lock/transaction (legacy uses `select_for_update`, correct) | Over-open positions on concurrent signals | SYSTEM §3.6 / PROD | Phase 2 |
| P1-6 | `select_for_update` SQLite fallback | **CONFIRMED** | `tasks.py:397-400` `except Exception: _locked = profile` — lock silently dropped on SQLite | Race window in dev | SYSTEM §3.7 / PROD | Phase 2 |
| P1-7 | EOD close DB-only, no market-sell verification | **CONFIRMED** | EOD path `tasks.py:1495-1509` `_close_trade(trade, ltp, "EOD")`; status set BROKER_FAILED on exception; relies on MIS auto square-off | Overnight F&O masked as closed if broker doesn't square | SYSTEM §3.5 / PROD | **Phase 1** (verify square-off or sell) |
| P1-8 | SL enforcement gap on feed outage (NRML/no-SL trades) | **CONFIRMED** | `_check_trade` early-return when LTP None (`tasks.py:966-970,1092-1109`) | Unmanaged NRML position during outage | SYSTEM §3.4 / PROD | Phase 2 |
| P1-9 | `TradeConsumer` unauthenticated | **CONFIRMED** | `accounts/consumers.py:9-17` `connect()` = group_add + accept, zero auth; also `/ws/trade/` route exposes same | Live tick data + state for any index; ambient | SYSTEM §5.1 / §13 / MASTER | Phase 2 |
| P1-10 | Duplicate live `/ws/stream` (Channels 8002 + FastAPI 8003) | **CONFIRMED** | `accounts/routing.py:6` (`ws/stream/{index}` → TradeConsumer) **and** `fastapi_app/routers/stream.py:17` (FastAPI). React proxies 8003 → Channels twin dead-but-open; divergent payload shapes (`ticks` vs `ltp`) | Data-shape ambiguity; anonymous surface | SYSTEM §4.1 / MASTER / PROD | Phase 2 (delete dead twin) |
| P1-11 | No Celery task time limits | **CONFIRMED** | No `soft_time_limit`/`time_limit`/`CELERY_TASK_*` anywhere; `run_single_backtest` = unbounded 90-day sync backtest | Hung task wedges worker | SYSTEM §6.2 / PROD | Phase 2 |
| P1-12 | `generate_trade_signals` no retry/durability | **CONFIRMED** | `accounts/tasks.py:12-13` `@shared_task(name=...)` no bind/autoretry/acks_late; fans out telegram + copytrade + webhook inside → single loss drops all | Missed signal beat + fan-out | SYSTEM §8.1 / PROD | Phase 2 |
| P1-13 | Futures lot sizes `strategy/views.py:478` `{"BANKNIFTY_FUT":15,"SENSEX_FUT":10}` | **CONFIRMED — the one real lot-size bug** | `strategy/views.py:478` wrong vs canonical `futures_config.py:49-63` (BANKNIFTY_FUT=30, SENSEX_FUT=20) and `backtest_engine.py:25` LOT_MAP (30/20). Paper path `FuturesPosition.create(..., paper_trade=True)` → wrong paper P&L/sizing | Paper-only (wrong sizing skews paper, harmless to real) but must fix before reuse | SYSTEM §2.1 (partial) / PROD | Phase 2 |
| P1-14 | SENSEX silently mapped to NIFTY in NSE live chain | **CONFIRMED** | `optionchain/services.py:37` `NSE_SYMBOL_MAP={"SENSEX":"NIFTY",...}`; also `:38` `NSE_ALL_NAME={"SENSEX":"INDIA VIX","NIFTY":"NIFTY 50"}` (name mapping reversed). Groww BSE tried first; silent wrong SENSEX data if Groww fails | Wrong strikes/OI/max-pain/PCR for SENSEX | SYSTEM §2.2 / PROD | Phase 2 |
| P1-15 | WebSocket client reconnect hammer (3s, no backoff/cap) | **CONFIRMED** | `frontend/src/api/realtime.ts:71` `setTimeout(connect, 3000)`, no backoff, `onerror` unhandled | Server load on outage | SYSTEM §5.5 / RESPONSIVE | Phase 2 |
| P1-16 | Night Plan page unresponsive (P0 per UI audit) | **CONFIRMED** | `frontend/src/pages/NightPlanPage.tsx:381,390,400` three `fixed inset-0` full-screen overlays; `:73-79` fixed `w-[65%]`/`w-[35%]`, `overflow-hidden`, `h-full flex flex-col`; 375px → 244px card + 131px panel | Usability (page unusable on mobile) | RESPONSIVE NP-1..NP-5 | Phase 2 (UI) |
| P1-17 | MobileNav only 6 of 14 pages | **CONFIRMED** | `frontend/src/components/layout/MobileNav.tsx:15` `grid grid-cols-6`; misses Sniper, Reversals, Backtest, Night Plan, Patterns, Historical, Decision | Feature discoverability on mobile | RESPONSIVE L-4/L-5 | Phase 2 (UI) |
| P1-18 | Fixed `grid-cols-3` metrics on mobile (Signals, Safety, Patterns, DailySetup tables) | **CONFIRMED** | `Signals.tsx:33,94`, `PatternAIPage.tsx:124` `grid-cols-3` on all breakpoints; DailySetup 7-col table in 3-col layout | Usability on phones | RESPONSIVE SG-1/DS-1/PA-1 | Phase 2 (UI) |
| P1-19 | Option chain table: no sticky strike, no mobile card view | **CONFIRMED** (spot-checked CSS-structural) | `OptionChainTable` 7-col, `overflow-x-auto`, no scroll hint / frozen column / mobile alternative | Usability | RESPONSIVE OC-1..OC-3 | Phase 2 (UI) |
| P1-20 | Landing hero 480px min overflow on phones | **CONFIRMED** (CSS-structural) | `.landing-hero` `grid-template-columns: minmax(0,1fr) minmax(480px,.95fr)` | Usability | RESPONSIVE LP-1 | Phase 2 (UI) |

---

## 3. P2 / MEDIUM+ BACKLOG (verbatim status)

| Finding | Verdict | Notes |
|---|---|---|
| Risk-free rate divergence 5.0% (`marketdata/signal_engine.py:315,320` hardcoded `0.05`) vs 6.5% (`backtest_engine.py:27` `RISK_FREE=0.065`) | **CONFIRMED** | Minor uniform pricing skew per engine; consolidate to one constant |
| VIX term-scale divergence DTE=1 → 1.05 (`marketdata/views.py:80`) vs 1.10 (`optionchain/services.py:227`) | **CONFIRMED** | Two `_vix_term_scale` implementations; unify |
| SL-Limit gap buffer 3% (tasks.py:641, sl_protector.py:144) vs 0.5% (fast_orders.py:567) | **CONFIRMED** | 0.5% can gap-through in fast markets |
| Margin check uses signal-time entry, not live LTP (`tasks.py:556` ×1.25) | **CONFIRMED** | Reject risk if price moved up |
| Opening-range 40-min LOSS resolution delay (`accounts/tasks.py:508`) | **CONFIRMED** | Intentional stop-hunt guard; document |
| No `cache.get_or_set` (stampede) | **CONFIRMED** | Zero usages repo-wide |
| Celery early-ack / `-B` embedded beat / `--loglevel=warning` | **CONFIRMED** | `start_trading.sh:91-94` |
| `cancel_order` doesn't raise on 4xx/5xx (`upstox_orders.py:130-140`) | **CONFIRMED** | Failed cancel silently OK → double-exit risk |
| Paper `virtual_balance` race (`fast_orders.py:375-415`) | **CONFIRMED** | Unlocked read-modify-write |
| Emergency/SL-fail notifications log-only (`tasks.py:676-688`) | **CONFIRMED** | No Telegram/push to owner |
| `user.autotrade_profile` reverse accessor unguarded (`tasks.py:1139,1243`) | **CONFIRMED** | DoesNotExist can raise |
| Open redirect via `next` (`accounts/views.py:188,2088,2129,2199`) | **CONFIRMED** | `startswith("/")` allows `//evil.com`; `_safe_redirect_url` unused here |
| `RATELIMIT_FAIL_OPEN=True` (`settings.py:392`) | **CONFIRMED** | Intentional; Redis down = zero throttle |
| Fake "JSON" logging (`settings.py:806-808`), no metrics endpoint | **CONFIRMED** | Not real structured logging |
| Cyclic coupling accounts↔autotrade↔marketdata | **CONFIRMED** | Only safe via lazy imports; `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS` |
| Backtest `RUNNING` rows never auto-recover | **CONFIRMED** | Manual reset needed |
| Upstox platform token single-POF, midnight TTL (`optionchain/upstox.py:157`) | **CONFIRMED** | Redis restart = feed down till re-auth |
| Expiry holiday heuristic in instrument lookup (`instrument_lookup.py:33-46`) | **CONFIRMED** | Holiday-shifted expiries unresolvable (fail-closed) |
| `|safe` on AI-generated HTML (`unified_setup.html:1698,1709,1720`) | **CONFIRMED** | XSS surface if AI output tainted |
| Vulnerable deps (Django 4.2.11, gunicorn 21.2.0, newspaper3k, lxml) | **CONFIRMED** | Upgrade |

---

## 4. ALREADY-FIXED (audit was written against an older tree)

1. **Upstox OAuth callback IDOR/account takeover (P0-6)** — signed state + session binding + uid check + legacy `autotrade_{uid}` branch removed. (SYSTEM §3.3, §14; MASTER; PROD)
2. **`.env` in git history** — never committed; `check-ignore` clean. (SYSTEM §1.1 tail)

## 5. FALSE POSITIVES / CONFLICTS / AUDIT ERRORS (corrected here)

1. **SYSTEM §2.1 + §21.3: "backtest_engine LOT_MAP + futures_config use BANKNIFTY=15 → internal contradiction with CLAUDE.md (30)"** — **FALSE POSITIVE.** Verified: `marketdata/backtest_engine.py:25` `LOT_MAP = {"NIFTY": 65, "SENSEX": 20, "BANKNIFTY": 30}` and `autotrade/futures_config.py:49-52` `BANKNIFTY_FUT.lot_size = 30`, `SENSEX_FUT = 20`. Options LOT_MAP, futures config, and CLAUDE.md **all agree (30/20)**. The only genuine lot-size defect is `strategy/views.py:478` (15/10, P1-13).
2. **SYSTEM §2.1: "13+ files hardcode LOT_MAP"** — exaggeration. Verified hardcodes carry the **same correct values** (65/20/30): `optionchain/upstox.py:57`, `harmonics_engine.py:26`, `autotrade/api_views.py:899`, `autotrade/views.py:2021,2143,2548`. Not a correctness bug; a DRY/maintenance concern only. Reclassify P2.
3. **SYSTEM §3.9 nuance** — `place_option_order` ImportError is **caught** by the webhook's `except Exception` (returns `{"ok": false}`), not an unhandled crash. Finding stands (feature dead) but blast radius = benign.
4. **PROD "liquidity/weights" caveat** — master `_W` sum = 105 (8+6+15+12+12+10+4+8+5+5+6+5+9), not 100. **CONFIRMED as arithmetic.** Normalization denominator is consistent within the engine → scoring scale note, not a bug by itself. Mark product decision (F-4).
5. **MASTER "staleness guard fail-open"** — CONFIRMED at `master_signal_engine.py:3210-3212` (`except Exception: pass` after refusing stale >120s on the success path). Fail-open only if `get_age` *raises*; narrow edge. Reclassify P3/informational.
6. **NSE_ALL_NAME `SENSEX → "INDIA VIX"`** (`optionchain/services.py:38`) — extra oddity beyond the mapped finding; inconsistent name lookup. Add to P2 backlog with P1-14.

## 6. CONTEXTUAL (need a product decision before severity is final)

- **F-1** Is Render the production target? If yes → P0-7 is blocking; if local/dev-server → demote to P2 docs. (`render.yaml` free-plan demo comment; no evidence a Render service is live.)
- **F-2** Keep the TradingView webhook at all? It's currently: token-only auth, BUY dead (P1-3), EXIT orphan (P0-9). Either implement properly (authenticated, halved-SL, real sell) or delete the endpoint + deprecate docs.
- **F-3** strategy/views.py paper futures lot sizes (15/10) — intended experiment values, or typo vs NSE 30/20? Fix to match `futures_config.py`.
- **F-4** Master engine `_W` sum = 105 — keep as-is (document), or rebalance to a clean 100 so 0–100 scale is exact for the UI /10 display?
- **F-5** SENSEX → NIFTY NSE-live fallback (P1-14): accept degraded silently, or hard-fail with visible "data unavailable" when BSE/Groww unavailable?

## 7. RUNTIME ITEMS NOT PROVABLE WITHOUT REAL BROKER / AUTH (NOT PROVEN)

- Actual broker fill/SL gap-through behavior of the 0.5% fast-path SL limit and the full-qty SL-vs-half-position scenario (needs live Upstox with money).
- End-to-end Upstox OAuth round-trip (signed state → Upstox dialog → callback) — requires a reachable redirect URI; local `127.0.0.1` can't complete against live Upstox.
- Render deploy topology (worker/beat presence) — cannot introspect.
- Real-world behavior of `DEBUG=true` if the site is publicly reachable (env-specific).
- Celery time-limit starvation and broker-side MIS auto square-off at 3:20 IST.
- `.env` credential rotation status (operational, not verifiable from code).

## 8. RECOMMENDED IMPLEMENTATION ORDER

**Phase 1 — P0 money/security (do before any further live trading):**
1. Broker-order↔DB atomicity (P0-2): wrap in one transaction; place order inside tx with compensation/reconciliation; idempotency key on retry (`autoretry_for` already present → dedup).
2. Halve broker SL on T1 in ALL passive SL paths: `tasks.py` T1 handler + `sl_protector.recreate_sl_order` (honor `half_exited`) + trail promotions (P0-3).
3. Fix FastAPI `execute_all_users` signature — accept `idempotency_key` (or drop the kwarg) (P0-4).
4. Webhook `EXIT`: place real broker market sell + cancel SL before marking CLOSED; or delete webhook (P0-9, F-2).
5. EOD: verify broker square-off / place market sell for MIS leftovers (P1-7).
6. Authorize the 4 `@csrf_exempt` endpoints (`@login_required` + remove exemption; rate-limit the paid-AI one) (P0-5).
7. Rotate all `.env` credentials (P0-1, operational).

**Phase 2 — P1 reliability/security/UX:**
8. DEBUG→False guardrails + DRF `IsAuthenticated` (P1-1/2).
9. Fast-path open-count lock + paper virtual-balance lock (P1-5/6).
10. `TradeConsumer` auth + delete Channels `/ws/stream` twin; keep FastAPI (P1-9/10).
11. Celery global time limits + `acks_late` on order tasks + retry on `generate_trade_signals` (P1-11/12).
12. Fix strategy/views.py lot sizes (P1-13, F-3); resolve SENSEX mapping decision (P1-14, F-5).
13. CI: include app `tests.py` suites; raise `--cov-fail-under`; add `resolve_signal_outcomes` tests (P0-8).
14. UI: NightPlanPage responsive rewrite; MobileNav; grid-cols tables; option-chain sticky/mobile (P1-16..20).
15. TradingView webhook resolution per F-2; WS reconnect backoff (P1-15, P1-4/3).

**Phase 3 — P2 backlog (section 3):** consolidate LOT_MAP→`get_index_config()`, risk-free/VIX constants, SL buffers, cache stampede, structured logging, dead-code cleanup, dep upgrades, docs (CLAUDE.md) refresh.

---

*Read-only reconciliation. No source files were modified, staged, or committed. All line refs verified against the current working tree on 2026-09-08.*

*Key deltas vs the four audits: (1) OAuth IDOR already fixed and hardened; (2) BANKNIFTY/SENSEX lot-size "contradiction" is a FALSE POSITIVE — the only real defect is `strategy/views.py:478`; (3) the FastAPI `idempotency_key` TypeError and webhook-EXIT orphan are confirmed live-money findings re-verified in this tree.*