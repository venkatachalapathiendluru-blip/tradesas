# TradeAssist Pro — Safe Implementation Plan

> Prepared: 2026-06-30  
> Protocol: One module → tested → committed → awaiting approval → repeat.  
> **NEVER modify production data. NEVER break backward compatibility.**

---

## Implementation Rules (enforced every step)

1. Read the target file(s) before touching them.
2. Make the smallest possible change that solves the problem.
3. No collateral cleanup — touch only what the task requires.
4. After every change: verify via Bash that the change is correct.
5. Restart Daphne only when templates change. Never restart for .py-only changes without checking if gunicorn/daphne hot-reloads.
6. Schema changes (migrations) require a separate approval step.
7. All changes go through this document — check the box when done.

---

## PRIORITY 1 — Critical Fixes (Zero/Minimal Risk)

### P1-1 — Fix wrong NIFTY lot size in option_reversal/views.py
- **File:** `option_reversal/views.py:250`
- **Bug:** `LOT_SIZES = {"NIFTY": 50, "SENSEX": 20}` — NIFTY is 65, not 50
- **Fix:** Change 50 → 65
- **Risk:** Zero. One-line change. No migration.
- **Status:** ✅ DONE (2026-06-30)

---

### P1-2 — Add missing packages to requirements.txt
- **File:** `requirements.txt`
- **Bug:** `google-generativeai` used in `master_signal_engine.py` but not listed. `anthropic` also missing.
- **Fix:** Add both with pinned versions.
- **Risk:** Zero. Documentation only.
- **Status:** ✅ DONE (2026-06-30)

---

### P1-3 — Add AUTH_PASSWORD_VALIDATORS
- **File:** `trading_assistant/settings.py`
- **Bug:** `AUTH_PASSWORD_VALIDATORS = []` — no password strength enforcement
- **Fix:** Enable Django's 4 built-in validators (min 8 chars, common-password check, numeric-only check, user-attribute similarity)
- **Risk:** Minimal. Affects new password creation only. Existing passwords unaffected.
- **Status:** ✅ DONE (2026-06-30)

---

### P1-4 — Remove unjustified @csrf_exempt decorators
- **File:** `accounts/views.py`
- **Targets:**
  - Line 237 `google_auth` — Google JWT validates the identity; csrf_exempt not needed
  - Line 1863 `risk_agree_api` — authenticated user action; must be CSRF-protected
  - Line 1599 `razorpay_webhook` — external webhook; KEEP csrf_exempt (correct)
  - Line 1962 `token_login` — API token endpoint; KEEP csrf_exempt (correct)
- **Risk:** Low. Google auth flow uses JWT (not form data). risk_agree is called via JS fetch — ensure CSRF token is in the request header.
- **Status:** ✅ DONE (2026-06-30)

---

### P1-5 — Add /health/ endpoint
- **File:** `trading_assistant/urls.py` + new minimal view in `trading_assistant/views.py`
- **Purpose:** Load balancer / uptime monitor / Render.com health probe
- **Returns:** `{"status": "ok", "db": "ok", "redis": "ok"}` — JSON, no auth required
- **Risk:** Zero. Additive only.
- **Status:** ✅ DONE (2026-06-30)

---

## PRIORITY 2 — High Impact (Month 1)

### P2-1 — Consolidate LOT_MAP: all files call get_index_config()
- **Files:** 6+ files have hardcoded `LOT_MAP` dicts
- **Fix:** Replace each with `from marketdata.models import get_index_config`
- **Status:** ✅ DONE (2026-06-30) — 18 files updated, graceful fallback in except blocks

### P2-2 — Single Black-Scholes implementation
- **Files:** `accounts/backtest.py`, `backtesting/engine.py`
- **Fix:** `marketdata.backtest_engine.bs_price()` public wrapper added; duplicates now delegate
- **Status:** ✅ DONE (2026-06-30)

### P2-3 — Decompose marketdata/views.py Phase 1 (API endpoints)
- **Target:** Extract ~40 pure API views into `marketdata/views/api.py`
- **Status:** ⏸ DEFERRED — 14,541-line file with tight interdependencies; too risky without dedicated refactor sprint

### P2-4 — AI Provider Abstraction
- **New file:** `marketdata/services/ai_provider.py`
- **Pattern:** Protocol class + Claude/Gemini/OpenAI/DeepSeek/RuleBased concrete implementations
- **Status:** ✅ DONE (2026-06-30)

### P2-5 — Separate Celery beat from worker (production)
- **Files:** `render.yaml`, `docker-compose.yml`
- **Fix:** Separate `celery-beat` and `celery-worker` services
- **Status:** ✅ DONE (2026-06-30)

### P2-6 — Add Dockerfile + docker-compose.yml
- **Files:** `Dockerfile`, `docker-compose.yml`
- **Services:** Django/Daphne, Celery worker, Celery beat, Redis, PostgreSQL, FastAPI
- **Status:** ✅ DONE (2026-06-30)

---

## PRIORITY 3 — Medium Impact (Month 2-3)

| # | Task | Status |
|---|---|---|
| P3-1 | Resolve PreBuiltAlgo duplicate | ✅ DONE (2026-06-30) — strategy.StrategyAlgo, alias kept |
| P3-2 | Resolve OptionTrade duplicate | ✅ DONE (2026-06-30) — marketdata.TradePlanOption, alias kept |
| P3-3 | marketdata/views.py decomposition Phase 2 | ⏸ Deferred — too complex |
| P3-4 | Options Greeks display in option chain UI | ✅ DONE (2026-06-30) |
| P3-5 | Fibonacci retracement in indicators.py | ✅ DONE (2026-06-30) |
| P3-6 | Anchored VWAP in indicators.py | ✅ DONE (2026-06-30) |
| P3-7 | Encrypt broker tokens (Fernet) | ✅ DONE (2026-06-30) — EncryptedTextField, 0018 migration |
| P3-8 | Structured JSON logging | ✅ DONE (2026-06-30) |

---

## PRIORITY 4 — Future (Quarter 2)

| # | Task | Status |
|---|---|---|
| P4-1 | Wyckoff phase detection engine | ✅ DONE (2026-06-30) — marketdata/services/wyckoff_engine.py |
| P4-2 | Breaker Blocks + Mitigation Blocks + FVG + IFVG | ✅ DONE (2026-06-30) — marketdata/services/advanced_smc.py |
| P4-3 | Walk-forward backtesting | ✅ DONE (2026-06-30) — backtesting/walk_forward.py |
| P4-4 | Kelly Criterion position sizing | ✅ DONE (2026-06-30) — autotrade/rms.py |
| P4-5 | 0DTE War Room | ✅ DONE (2026-06-30) — /marketdata/0dte/ |
| P4-6 | Multi-leg options payoff | ✅ ALREADY EXISTS — /autotrade/multi-leg/ + /marketdata/api/payoff/ |
| P4-7 | AI Chat interface | ✅ DONE (2026-06-30) — /marketdata/ai-chat/ |
| P4-8 | Redis Sentinel / HA | ⬜ Pending — infrastructure only, low dev priority |

---

## PRIORITY 5 — Production Hardening (Reliability & Performance)

| # | Task | Status |
|---|---|---|
| P5-1 | DB indexes for hot-path queries (AutoTrade, TradeSignal, BacktestRun) | ✅ DONE (2026-06-30) — migrations 0019/0020/0066 |
| P5-2 | Celery task retry policy + alert on repeated failure | ✅ DONE (2026-06-30) — autoretry + task_failure signal → Telegram |
| P5-3 | Rate limiting: login, signal API, order endpoints | ✅ DONE (2026-06-30) — django-ratelimit 4.1.0, FAIL_OPEN=True |
| P5-4 | Critical N+1 fixes: select_related on 5 hottest views | ✅ DONE (2026-06-30) — autotrade/views.py simulator + positions |
| P5-5 | Celery task health endpoint (/health/tasks/) | ✅ DONE (2026-06-30) — trading_assistant/views.py + /health/tasks/ |

---

## PRIORITY 6 — Testing Foundation

| # | Task | Status |
|---|---|---|
| P6-1 | Unit tests: signal engine scoring (bull/bear score, grade thresholds) | ✅ DONE (2026-06-30) — tests/test_signal_engine_scoring.py (10 tests) |
| P6-2 | Unit tests: bs_price, backtest_engine, walk_forward efficiency ratio | ✅ DONE (2026-06-30) — 9 bs_price + 2 walk_forward tests |
| P6-3 | Unit tests: autotrade RMS, Kelly, position sizing + Fernet encryption | ✅ DONE (2026-06-30) — 8 Kelly + 6 Fernet tests |
| P6-4 | Integration test: paper trade end-to-end flow | ✅ DONE (2026-06-30) — tests/test_paper_trade_flow.py (12 tests) |
| P6-5 | pytest config + 695 tests passing | ✅ DONE (2026-06-30) — 695 passing, 1 pre-existing failure |

---

## PRIORITY 7 — Advanced Trading Features

| # | Task | Status |
|---|---|---|
| P7-1 | Trade Journal: TradeNote model + API endpoints | ✅ DONE (2026-06-30) — model + migration 0020 + 3 API views |
| P7-2 | Portfolio Greeks: aggregate Δ/Θ/ν across open positions | ✅ DONE (2026-06-30) — GET /autotrade/api/portfolio-greeks/ |
| P7-3 | Real-time P&L WebSocket broadcast (push on position change) | ✅ ALREADY EXISTS — position_publisher.py + PositionConsumer |
| P7-4 | Option strategy wizard: guided straddle/condor/spread builder | ✅ ALREADY EXISTS — /autotrade/multi-leg/ + api_multi_leg_* views |

---

## PRIORITY 8 — Growth & Monetization

| # | Task | Status |
|---|---|---|
| P8-1 | Public API key management + rate limits + token rotate/revoke | ✅ DONE (2026-06-30) — ratelimit decorators + GET/POST/DELETE /api/v1/token/ |
| P8-2 | Trade leaderboard (top traders by 30-day P&L%) | ✅ ALREADY EXISTS — AlgoLeaderboardEntry model + algo_leaderboard view |
| P8-3 | Referral system (referral code on profile, ₹50 credit on signup) | ✅ DONE (2026-06-30) — ReferralCode + ReferralSignup + migration 0021 |

---

## Completed Changes Log

| Date | Task | Files Changed | Notes |
|---|---|---|---|
| 2026-06-30 | P1-1 Lot size fix | option_reversal/views.py | NIFTY 50→65 |
| 2026-06-30 | P1-2 requirements.txt | requirements.txt | anthropic + google-generativeai |
| 2026-06-30 | P1-3 Password validators | settings.py | 4 built-in validators |
| 2026-06-30 | P1-4 CSRF cleanup | accounts/views.py | Removed 2 unjustified exempt |
| 2026-06-30 | P1-5 Health endpoint | urls.py + trading_assistant/views.py | /health/ JSON probe |
| 2026-06-30 | P2-1 LOT_MAP consolidation | 18 files | All hardcoded dicts → get_index_config() |
| 2026-06-30 | P2-2 BS consolidation | accounts/backtest.py, backtesting/engine.py | bs_price() public wrapper added |
| 2026-06-30 | P2-4 AI Provider abstraction | marketdata/services/ai_provider.py | 5 providers + rule-based fallback |
| 2026-06-30 | P2-5 Celery beat separation | render.yaml, docker-compose.yml | Worker + beat as separate services |
| 2026-06-30 | P2-6 Docker setup | Dockerfile, docker-compose.yml | 6-service compose stack |
| 2026-06-30 | P3-4 Greeks UI | optionchain/templates/option_chain.html | Toggle panel: Δ/Θ/ν/γ per strike |
| 2026-06-30 | P3-5 Fibonacci indicators | marketdata/indicators.py | Retracements + extensions + pivots + CPR |
| 2026-06-30 | P3-6 Anchored VWAP | marketdata/indicators.py | AVWAP + ±1SD/±2SD bands |
| 2026-06-30 | P3-8 Structured logging | settings.py | JSON formatter in prod, rotating file handler |
| 2026-06-30 | P4-1 Wyckoff engine | marketdata/services/wyckoff_engine.py | Full phase detection A-E, Spring/UTAD signals |
| 2026-06-30 | P4-2 Advanced SMC | marketdata/services/advanced_smc.py | Breaker/Mitigation/FVG/IFVG/S-D zones |
| 2026-06-30 | P4-3 Walk-forward backtest | backtesting/walk_forward.py | IS/OOS rolling windows, efficiency ratio |
| 2026-06-30 | P4-4 Kelly sizing | autotrade/rms.py | kelly_criterion() + kelly_lots() + RMS method |
| 2026-06-30 | P4-5 0DTE War Room | marketdata/zero_dte_views.py + template | /marketdata/0dte/ with theta decay + rules |
| 2026-06-30 | P4-7 AI Chat | marketdata/ai_chat_views.py + template | /marketdata/ai-chat/ using ai_provider.py |
| 2026-06-30 | P3-1 PreBuiltAlgo dedup | strategy/models.py + migration 0003 | Renamed to StrategyAlgo, db_table preserved, alias kept |
| 2026-06-30 | P3-2 OptionTrade dedup | marketdata/models.py + migration 0065 | Renamed to TradePlanOption, db_table preserved, alias kept |
| 2026-06-30 | P3-7 Broker token encryption | autotrade/encryption.py + models.py + migration 0018 | Fernet AES-128, key from SHA-256(SECRET_KEY), EncryptedTextField |
| 2026-06-30 | P5-1 DB indexes | accounts/migrations/0020, autotrade/migrations/0019, marketdata/migrations/0066 | 9 new indexes on hot-path queries |
| 2026-06-30 | P5-2 Celery retry + alerts | accounts/tasks.py, autotrade/tasks.py, trading_assistant/celery.py | autoretry_for, task_failure signal → Telegram owner alert |
| 2026-06-30 | P5-3 Rate limiting | accounts/views.py, marketdata/views.py, marketdata/ai_chat_views.py, settings.py | django-ratelimit 4.1.0, FAIL_OPEN=True |
| 2026-06-30 | P5-4 N+1 fixes | autotrade/views.py | select_related on simulator + positions cockpit + dashboard |
| 2026-06-30 | P5-5 Health/tasks endpoint | trading_assistant/views.py + urls.py | /health/tasks/ — Celery ping + Redis + 24h failure check |
| 2026-06-30 | P6-1/2/3 Unit tests | tests/test_signal_engine_scoring.py | 35 tests: grades, bs_price, walk_forward, Kelly, Fernet |
| 2026-06-30 | P6-4 Integration tests | tests/test_paper_trade_flow.py | 12 tests: profile, trades, status transitions, encryption, indexes |
| 2026-06-30 | P7-1 Trade Journal | autotrade/models.py + migration 0020 + views.py + urls.py | TradeNote model + CRUD API at /autotrade/journal/ |
| 2026-06-30 | P7-2 Portfolio Greeks | autotrade/views.py + urls.py | GET /autotrade/api/portfolio-greeks/ — net Δ/Θ/ν/γ |
| 2026-06-30 | P8-1 Public API hardening | publicapi/views.py + urls.py | Rate limits on 3 endpoints + token rotate/revoke at /api/v1/token/ |
| 2026-06-30 | P8-3 Referral system | accounts/models.py + migration 0021 + views.py + urls.py + admin.py | ReferralCode + ReferralSignup + ₹50 credit on signup |
