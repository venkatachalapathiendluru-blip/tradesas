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

---

## CTO PHASE AUDIT (Phase 0–20)

> Audited: 2026-06-30. Every phase from the original CTO brief checked against the live codebase.

---

### Phase 0 — CTO Mindset ✅ COMPLETE
All 9 operating principles applied throughout: no duplication, approval gates before schema changes, backward compat aliases, modular apps, fintech SaaS thinking.

---

### Phase 1 — Project Discovery ✅ COMPLETE (with 1 gap)
All areas documented in CLAUDE.md and PROJECT_AUDIT_JUN2026.md.

| Item | Status |
|---|---|
| Folder tree, tech stack, frameworks | ✅ CLAUDE.md |
| APIs, DB models, services | ✅ CLAUDE.md |
| Trading engine, AI modules, workers | ✅ CLAUDE.md |
| WebSockets, Auth, Subscription, Payments | ✅ CLAUDE.md |
| Docker | ✅ P2-6 (docker-compose.yml) |
| Testing | ✅ P6 (695 tests) |
| **CI/CD** | ❌ **Missing — no GitHub Actions / pipeline config** |

---

### Phase 2 — Feature Inventory ⚠️ PARTIAL
PROJECT_AUDIT_JUN2026.md covers high-level architecture but has no feature-by-feature status table. A dedicated `FEATURE_INVENTORY.md` has never been created.

**Gap:** ❌ No FEATURE_INVENTORY.md with per-feature Complete/Partial/Missing status.

---

### Phase 3 — Duplicate Detection ✅ COMPLETE
| Item | Status |
|---|---|
| Duplicate models (PreBuiltAlgo, OptionTrade) | ✅ P3-1, P3-2 — renamed with aliases |
| Duplicate BS calculation | ✅ P2-2 — single `bs_price()` wrapper |
| Duplicate signal engines | ⚠️ `accounts/signal_engine.py` still exists with DeprecationWarning |
| Dead code audit | ⚠️ Not formally swept — `trade_plans/`, `dashboard/` apps are thin wrappers |

---

### Phase 4 — Architecture Review ⚠️ PARTIAL
Scored in PROJECT_AUDIT_JUN2026.md. No formal SOLID/DDD/CQRS scoring doc exists.

| Principle | Score | Notes |
|---|---|---|
| Single Responsibility | C | `marketdata/views.py` is 14,541 lines (P2-3 deferred) |
| Open/Closed | B | ai_provider.py is extensible; signal builders are additive |
| Dependency Inversion | C | Direct imports everywhere; no DI container |
| Clean Architecture | D | Views call DB directly; no service/repo layer separation |
| Async Design | B | Celery + Channels + Daphne ASGI |
| Event-Driven | B | Channels group_send for WS events; Celery signals |
| CQRS | N/A | Not applicable at current scale |

**Gap:** ❌ No formal architecture scorecard document.

---

### Phase 5 — Production Readiness ✅ MOSTLY COMPLETE
| Item | Status |
|---|---|
| Security (CSRF, rate limiting, encryption) | ✅ P1-4, P5-3, P3-7 |
| Performance (indexes, N+1) | ✅ P5-1, P5-4 |
| Monitoring / health endpoints | ✅ P1-5, P5-5 |
| Logging (structured JSON) | ✅ P3-8 |
| Redis + Celery reliability | ✅ P5-2 (retry + Telegram alerts) |
| WebSocket scaling | ⚠️ Single shared WS — no horizontal scale path; no circuit breaker tested under sustained failure |
| PostgreSQL tuning | ❌ No `pg_stat_statements`, `max_connections`, `work_mem` configuration |
| Backups | ❌ No `pg_dump` schedule, no S3 backup config |

---

### Phase 6 — Trading Engine Review ✅ COMPLETE
All standard indicators exist in `marketdata/indicators.py`:

| Indicator | Status |
|---|---|
| EMA, DEMA, TEMA | ✅ |
| VWAP + Anchored VWAP | ✅ P3-6 |
| RSI, StochRSI | ✅ |
| ATR, ATR% | ✅ |
| Supertrend (vstop variant) | ✅ |
| MACD | ✅ |
| Bollinger Bands + BBW | ✅ |
| Fibonacci retracements/extensions | ✅ P3-5 |
| Pivot Points + CPR | ✅ P3-5 |

---

### Phase 7 — Smart Money (SMC) Review ✅ COMPLETE
All SMC concepts implemented across `marketdata/services/` and `traps/`:

| Concept | Status |
|---|---|
| HH/HL/LH/LL + BOS + CHoCH | ✅ market_structure_engine.py |
| Liquidity Sweeps | ✅ market_structure_engine.py |
| Order Blocks | ✅ traps/ + advanced_smc.py |
| Breaker Blocks + Mitigation Blocks | ✅ P4-2 advanced_smc.py |
| FVG + IFVG | ✅ P4-2 advanced_smc.py |
| Premium / Discount zones | ✅ P4-2 `_compute_premium_discount()` |
| Supply / Demand zones | ✅ P4-2 `_detect_supply_demand()` |

---

### Phase 8 — Wyckoff Review ✅ COMPLETE
Full Wyckoff phase detection in `marketdata/services/wyckoff_engine.py` (P4-1):
PS, SC, AR, ST, Spring/Spring Test, SOS, LPS, UTAD, UT — all implemented with phase scoring (Accumulation A→E, Distribution A→E).

---

### Phase 9 — Volume Analysis ✅ COMPLETE
| Concept | Status |
|---|---|
| Volume Profile (FRVP) | ✅ VPIE module (vpie:* Redis keys) |
| Session Profile | ✅ volume_profile_engine.py computes per-session |
| POC / VAH / VAL | ✅ |
| HVN / LVN | ✅ |
| Delta Volume | ⚠️ `delta` field exists on `OrderFlowTick` model; calculation uses aggression heuristic (no real bid/ask) |
| CVD (Cumulative Volume Delta) | ✅ traps/ module, 1-min captures |

---

### Phase 10 — Option Chain Review ✅ MOSTLY COMPLETE
| Concept | Status |
|---|---|
| PCR (aggregate + per-expiry) | ✅ aggregate live; ⚠️ per-expiry not segmented |
| OI + OI Shift | ✅ |
| Max Pain | ✅ |
| IV (ATM point estimate) | ✅ |
| IV Rank | ✅ via VIX proxy (not true 52-wk percentile of ATM IV) |
| Gamma Exposure (GEX) | ✅ traps/ GEX module |
| Long Build-up / Short Build-up / Short Covering / Long Unwinding | ✅ `classify_oi_buildup()` in institutional_scoring.py |
| Put Writing / Call Writing detection | ⚠️ Used in tests but not surfaced as a named signal in the option chain UI |

---

### Phase 11 — Strategy Engine ⚠️ PARTIAL
`strategy/` app has `Strategy`, `StrategyAlgo`, `StrategyBacktestResult` models and `StrategyBacktester`, but no plugin/protocol base class enforces a common interface.

| Item | Status |
|---|---|
| Option Buying Strategy | ✅ autotrade core flow |
| Opening Range Breakout | ✅ MSE captures ORB; ⚠️ no standalone ORB strategy module |
| VWAP Strategy | ⚠️ VWAP exists as indicator but no VWAP-cross entry/exit strategy |
| Smart Money Strategy | ⚠️ SMC signals produced but no tradeable strategy wiring them to AutoTrade |
| Wyckoff Strategy | ⚠️ Phase detection exists; no Spring-entry autotrade strategy |
| **Plugin/Protocol base class** | ❌ No `BaseStrategy(ABC)` interface — strategies can't be swapped at runtime |

---

### Phase 12 — AI Layer ✅ COMPLETE
| Item | Status |
|---|---|
| No signal generation from AI | ✅ (AI is advisory only) |
| Trade explanation / loss explanation | ✅ ai_provider.py `explain_trade()` |
| Morning Brief | ✅ morning_email_digest task |
| Evening Summary | ✅ eod_report task |
| AI Chat | ✅ P4-7 /marketdata/ai-chat/ |
| Provider abstraction (Claude/Gemini/OpenAI/DeepSeek) | ✅ P2-4 |
| Risk Explanation | ✅ AI Verdict on daily-setup page |

---

### Phase 13 — Risk Engine ✅ COMPLETE
| Item | Status |
|---|---|
| Position sizing (Kelly) | ✅ P4-4 |
| Capital allocation | ✅ lots_per_trade × entry_price |
| Daily loss limits | ✅ AutoTradeProfile.daily_loss_limit |
| Max drawdown monitoring | ✅ `_max_drawdown()` in backtesting/metrics.py; ⚠️ not enforced live as circuit breaker |
| Risk/Reward display | ✅ R:R on every signal |
| Trailing stop-loss | ✅ autotrade/services/trailing_sl.py |
| Partial exits (T1 half-exit) | ✅ `half_exited` flag + 50% booking |

---

### Phase 14 — Backtesting ✅ COMPLETE
| Item | Status |
|---|---|
| Historical replay (yfinance + BS) | ✅ marketdata/backtest_engine.py |
| NSE BHAV Tier-1 data | ⚠️ Model exists but download not populating (yfinance fallback) |
| Walk-forward testing | ✅ P4-3 backtesting/walk_forward.py |
| Performance metrics (Sharpe, drawdown, expectancy) | ✅ backtesting/metrics.py |
| Strategy comparison | ⚠️ `StrategyBacktestResult` model exists; no side-by-side UI |

---

### Phase 15 — Portfolio & Analytics ✅ MOSTLY COMPLETE
| Item | Status |
|---|---|
| Trade Journal | ✅ P7-1 TradeNote model + API |
| Win Rate / P&L | ✅ |
| Drawdown | ✅ backtesting/metrics.py + portfolio/models.py |
| Expectancy | ✅ backtesting/metrics.py |
| Sharpe Ratio | ✅ backtesting/metrics.py (and strategy backtester) |
| Strategy comparison UI | ❌ No side-by-side comparison page |

---

### Phase 16 — SaaS Features ⚠️ PARTIAL
| Item | Status |
|---|---|
| User management | ✅ |
| Roles (admin vs user) | ✅ is_staff / is_superuser |
| Full RBAC / Organizations | ❌ No org-level grouping; no role model beyond admin |
| Subscription plans | ✅ (₹299/day → ₹44,999 lifetime) |
| Coupons / Promo codes | ❌ Not implemented |
| Billing (Razorpay) | ✅ |
| Usage limits per plan | ✅ |
| API keys | ✅ P8-1 |
| Notifications (Telegram, email) | ✅ |
| Audit logs | ⚠️ `TradeEventLog` exists for trade lifecycle; no general user-action audit trail |

---

### Phase 17 — Infrastructure ⚠️ PARTIAL
| Item | Status |
|---|---|
| Docker + docker-compose | ✅ P2-6 |
| Kubernetes readiness | ❌ No k8s manifests |
| Nginx config | ❌ No nginx.conf (mentioned in deploy notes only) |
| CDN (static assets) | ❌ No CDN; whitenoise serves statics |
| Redis | ✅ |
| PostgreSQL (prod) | ✅ (DATABASE_URL in .env) |
| Automated backups | ❌ No pg_dump schedule or S3 config |
| Secrets management | ✅ .env + EncryptedTextField for tokens |
| Monitoring / alerting | ⚠️ Health endpoints + Telegram alerts; no Prometheus/Grafana |
| CI/CD pipeline | ❌ No GitHub Actions or equivalent |

---

### Phase 18 — Final Roadmap ✅ COMPLETE
Covered by this document (IMPLEMENTATION_PLAN.md) with priority tiers, tasks, and risk notes. Time estimates not added (intentional — scope-driven not time-driven).

---

### Phase 19 — Safe Implementation ✅ COMPLETE
All P1–P8 work implemented one module at a time, tested, committed, with approval gates before schema changes.

---

### Phase 20 — Enterprise Audit ⚠️ PARTIAL
Partially done via PROJECT_AUDIT_JUN2026.md. No final pre-launch checklist completed.

| Area | Status |
|---|---|
| Performance | ⚠️ N+1 fixed (P5-4), indexes added (P5-1); no load test run |
| Security | ⚠️ CSRF, rate-limit, encryption done; no penetration test |
| Code quality | ⚠️ No linter enforcement (no flake8/black in CI) |
| Scalability | ⚠️ Single WS connection, no horizontal Celery scale test |
| Reliability | ⚠️ Celery retry done; WS circuit breaker untested under failure |
| Disaster recovery | ❌ No backup schedule, no RTO/RPO defined |
| Compliance | ❌ No SEBI/RBI data-handling review |

---

## NEW GAPS — Added to Backlog

The following items were found missing during the Phase 0–20 audit. They are not in P1–P8 above.

### G-1 — CI/CD Pipeline ✅ DONE (2026-06-30)
- `.github/workflows/ci.yml`: lint (flake8 --select=E9,F7,F821) → test (pytest with Redis service)
- `.github/workflows/deploy.yml`: polls Render health URL for 6 min post-deploy
- `.flake8`: max-line-length=120, critical-only select, migrations excluded
- **Test suite: 695 passed**

### G-2 — Feature Inventory Document ✅ DONE (2026-06-30)
- `FEATURE_INVENTORY.md`: 154 features across 19 categories; 138 complete (90%), 3 partial, 13 missing
- Per-feature table with ✅/🟡/⬜/🔴 symbols and notes pointing to file/endpoint

### G-3 — Strategy Plugin Base Class ✅ DONE (2026-06-30)
- `strategy/base.py`: `SignalResult` dataclass, `BaseStrategy(ABC)`, `StrategyRegistry` singleton
- 4 plugins in `strategy/plugins/`: ORB, VWAP Cross, Option Buying (master engine wrapper), Smart Money (5-confluence SMC)
- All 4 auto-register via `strategy/plugins/__init__.py`

### G-4 — Nginx + SSL Config ✅ DONE (2026-06-30)
- `nginx/nginx.conf`: HTTP→HTTPS redirect, TLS 1.2/1.3 only, HSTS, static file serving
- WS proxy (/ws/ with 24h read timeout), API rate limiting (120r/m), auth rate limiting (10r/m)
- Upstream keepalive 64 connections to Daphne on 127.0.0.1:8002

### G-5 — Automated DB Backup Schedule ✅ DONE (2026-06-30)
- `accounts.db_backup` Celery task: SQLite copy or pg_dump+gzip, idempotent, prunes to last 30
- Celery beat: 11 PM IST daily (`accounts.db_backup`)
- Smoke tested: 430 MB SQLite backup created in `/backups/`

### G-6 — NSE BHAV Download Fix ✅ DONE (previously, in prior session)
- `accounts/tasks.py:download_nse_bhav`: 7-day lookback loop (handles Monday + holidays)
- `manage.py backfill_bhav --days N [--force]`: idempotent backfill command
- Result: 81,664 rows; 20/21 backtest days use Tier-1 BHAV data

### G-7 — Coupon / Promo Code System ✅ DONE (2026-06-30)
- `accounts.Coupon` model: flat/pct discount, max_uses, valid_from/until, applicable_plans
- `compute_discount_paise()`, `is_valid` property, `record_use()` thread-safe increment
- `GET /accounts/coupon/validate/?code=X&plan=Y` — preview endpoint (doesn't consume code)
- `razorpay_subscribe`: reads coupon_code from POST, applies discount before Razorpay order
- Migration `0023_add_coupon.py` applied

### G-8 — General Audit Log (User Actions) ✅ DONE (2026-06-30)
- `accounts.UserAuditLog` model: 25 action codes, IP/UA capture, JSONField detail, immutable
- `UserAuditLog.log()` class method: call from anywhere, extracts IP from X-Forwarded-For
- Hooked into: login_page, logout_view, razorpay_webhook, risk_agree_api, toggle_autotrade, kill_switch_view
- Admin: immutable (no add/change permission)
- Migration `0022_add_user_audit_log.py` applied

### G-9 — Max Drawdown Live Circuit Breaker ✅ DONE (2026-06-30)
- `_enforce_drawdown_limits()` called at start of every `monitor_positions` tick (every 60s)
- Trips when: abs(daily_pnl) >= daily_loss_limit OR >= 15% of ₹1L notional
- On breach: profile.enabled=False, force-closes all positions, Telegram alert to user
- `_close_trade_market()`: paper=set exit_price/pnl; live=also cancels SL order via Upstox

### G-10 — WS Reconnect Circuit Breaker ✅ DONE (2026-06-30)
- `CIRCUIT_BREAKER_LIMIT=20`, `ALERT_INTERVAL=600` constants in `optionchain/upstox_ws.py`
- `_total_failures` counter (never resets) + `_circuit_open` flag (trips at limit)
- `_send_dead_man_alert()`: Telegram alert to owner every 10 min while circuit open
- `_on_open()`: resets _total_failures=0 and _circuit_open=False on reconnect success

---

## CTO PHASE AUDIT — Second Pass (2026-06-30)

Full 20-phase re-audit against actual source files. 14 new gaps identified (GA-1 to GA-14).

### Audit Findings Summary

| Phase | Area | Complete | Partial | Missing |
|-------|------|---------|---------|---------|
| P0 | CTO Mindset | 3 | 2 | 0 |
| P1 | Project Discovery | 15 | 2 | 0 |
| P2 | Feature Inventory | ✅ (3 errors corrected below) | | |
| P3 | Duplicate Detection | | | 3 high-severity dupes found |
| P4 | Architecture Review | 7/10 async, 5/10 clean arch | | |
| P5 | Production Readiness | 8/13 | 5/13 | 0 |
| P6 | Trading Engine | 11/11 | 0 | 0 |
| P7 | Smart Money | 11/11 | 0 | 0 |
| P8 | Wyckoff | 10/10 | 0 | 0 |
| P9 | Volume Analysis | 7/7 | 0 | 0 |
| P10 | Option Chain | 9/11 | 1/11 | 1/11 |
| P11 | Strategy Plugins | 6/7 | 0 | 1/7 |
| P12 | AI Layer | 6/9 | 1/9 | 2/9 |
| P13 | Risk Engine | 8/8 | 0 | 0 |
| P14 | Backtesting | 6/7 | 0 | 1/7 |
| P15 | Portfolio Analytics | 7/9 | 0 | 2/9 |
| P16 | SaaS Features | 10/11 | 1/11 | 0 |
| P17 | Infrastructure | 9/13 | 3/13 | 1/13 |
| P18 | Roadmap | 2/4 | 1/4 | 1/4 |
| P19 | Safe Protocol | 4/5 | 0 | 1/5 |
| P20 | Enterprise Audit | 5/12 | 4/12 | 3/12 |

### FEATURE_INVENTORY.md Corrections
- **Walk-forward testing** — marked ⬜ Missing but `backtesting/walk_forward.py` exists with full `WalkForwardRunner`. Fix: ✅
- **Sharpe Ratio** — marked ⬜ Missing but `backtesting/metrics.py:66` has `sharpe_ratio()`. Fix: ✅
- **Copy trading leaderboard** — marked ⬜ Missing but `copytrade/templates/copytrade/leaderboard.html` exists. Fix: 🟡 (exists but not linked in nav)

---

## NEW GAPS — Second Pass (GA-1 to GA-14)

### GA-1 — Wyckoff Strategy Plugin
- **What:** `strategy/plugins/wyckoff.py` — `WyckoffStrategy(BaseStrategy)` reads `wyckoff_engine.py` cached output, translates Spring/SOS/LPS/UTAD events into `SignalResult`. Register in `plugins/__init__.py`.
- **Phase:** 11
- **Priority:** Medium
- **Effort:** S (wyckoff_engine already exists; just a plugin wrapper)
- **Status:** ✅ DONE (2026-06-30) — `strategy/plugins/wyckoff.py` created; BUY/SELL/WAIT via phase+bias+event+conf; VIX>28 blocks; 5 plugins now registered

### GA-2 — OI 4-Quadrant Pattern Engine
- **What:** In `optionchain/services.py`, implement `classify_oi_patterns(strikes: list) -> dict` combining `chg_in_oi` + `price_change` per strike to produce: Long Build-up (OI↑ Price↑), Short Build-up (OI↑ Price↓), Short Covering (OI↓ Price↑), Long Unwinding (OI↓ Price↓). Add color-coded columns to option chain page.
- **Phase:** 10
- **Priority:** Medium
- **Effort:** M
- **Status:** ✅ DONE (2026-06-30) — `classify_oi_patterns()` + `summarize_oi_patterns()` in `optionchain/services.py`; `GET /option_chain/api/oi-patterns/` added; market_bias BULLISH/BEARISH/NEUTRAL derived from aggregate counts

### GA-3 — AI Evening/EOD Summary Task
- **What:** `@shared_task(name="accounts.ai_eod_summary")` at 3:50 PM IST. Calls `ai_provider` with the day's signal outcomes. Sends narrative to Pro subscribers via Telegram. Add to Celery beat.
- **Phase:** 12
- **Priority:** Medium
- **Effort:** S (ai_provider abstraction + telegram_service already exist)
- **Status:** ✅ DONE (2026-06-30) — `accounts.ai_eod_summary` Celery task at 15:50 Mon-Fri; `notify_ai_eod_summary()` sends to Pro-only chat IDs; rule-based fallback if no AI key

### GA-4 — AI Trade/Loss/Entry Explanation Endpoint
- **What:** `GET /autotrade/trade/<id>/explain/` — fetches trade + market context at time of entry, calls `ai_provider.explain_trade()`, returns 2-3 sentence explanation.
- **Phase:** 12
- **Priority:** Medium
- **Effort:** M
- **Status:** ✅ DONE (2026-06-30) — `explain_trade()` in `marketdata/services/ai_provider.py`; `GET /autotrade/trade/<id>/explain/` view; 24h Redis cache per trade; 3 rule-based narrative templates (SL/TARGET/EOD)

### GA-5 — Trade Journal UI Page
- **What:** Template `autotrade/templates/autotrade/journal.html` rendered by `journal_page` view. Shows grade badges, emotion state, mistakes, AI Explain button, pagination.
- **Phase:** 15
- **Priority:** Medium
- **Effort:** M (APIs done, template only)
- **Status:** ✅ DONE (2026-06-30) — `journal_page` view + `journal.html` template; stats bar (total/grade A-B%/common mistake); filter by grade/mistake; AI Explain inline via JS; JSON API moved to `/autotrade/journal/api/`

### GA-6 — Portfolio Greeks Dashboard Widget
- **What:** Add `<div id="portfolio-greeks">` card to `accounts/templates/accounts/dashboard.html`. Fetch from `/autotrade/api/portfolio-greeks/` on page load.
- **Phase:** 15
- **Priority:** Low
- **Effort:** S (API done, template widget only)
- **Status:** ✅ DONE (2026-06-30) — 4-card grid (Δ/Θ/ν/γ) added to dashboard.html for Pro users; hidden if no open positions; Delta sign-coloured

### GA-7 — Strategy Comparison in Backtesting
- **What:** `GET /strategy/compare/?ids=1,2,3&days=90` — side-by-side backtest metrics; ranked by Sharpe.
- **Phase:** 14 / 15
- **Priority:** Low
- **Effort:** M
- **Status:** ✅ DONE (2026-06-30) — `strategy_compare()` view; runs `StrategyBacktester` for up to 5 strategies; returns wins/losses/win_rate/Sharpe/max_DD/equity_curve; ranked_by_sharpe list; `/strategy/compare/` routed

### GA-8 — Max Pain Deduplication
- **What:** Single canonical `compute_max_pain()`. Migrate 3 callers to import from it.
- **Phase:** 3
- **Priority:** Medium
- **Effort:** M (careful callers check needed)
- **Status:** ✅ DONE (2026-06-30) — `marketdata/max_pain.py` created; supports 3 call styles (pain_map dict, list-of-dicts, kwargs); `safety_calculations.py`, `option_reversal/calculators.py`, `optionchain/upstox.py` all delegate to canonical

### GA-9 — PostgreSQL Connection Pooling
- **What:** `CONN_MAX_AGE=60` in `dj_database_url.config()`.
- **Phase:** 17 / 20
- **Priority:** Medium (critical before production under sustained load)
- **Effort:** S
- **Status:** ✅ DONE (2026-06-30) — `conn_max_age=60` set (was 600; 10 min was too long, risked exhausting PG connection pool)

### GA-10 — Test Coverage Report in CI
- **What:** `pytest-cov` in CI; `--cov-fail-under=12` floor; coverage.xml artifact.
- **Phase:** 17 / 20
- **Priority:** Medium
- **Effort:** S
- **Status:** ✅ DONE (2026-06-30) — `.coveragerc` created with omit patterns; CI now runs `--cov=. --cov-config=.coveragerc --cov-fail-under=12`; coverage.xml uploaded as 14-day artifact. Current: 14%. Floor grows as tests are added.

### GA-11 — User Login 2FA (TOTP)
- **What:** Add `django-otp` to requirements. `UserProfile.otp_secret` field (new migration, approval gate). QR setup page + verify step.
- **Phase:** 16 / 20
- **Priority:** Low (enterprise tier value)
- **Effort:** L
- **Status:** ⬜ Not started — skipped (L effort, Low priority; deferred to enterprise phase)

### GA-12 — Retire Dead `accounts/signal_engine.py`
- **What:** Migrate remaining callers (`accounts/views.py:773`, `tests/test_signal_consensus.py`, `tests/test_market_hours.py`) to use `marketdata.signal_engine` then delete the file.
- **Phase:** 3
- **Priority:** Low
- **Effort:** S
- **Status:** 🟡 PARTIAL (2026-06-30) — File frozen with DEPRECATED header and migration TODO. Cannot delete yet: `accounts/views.py:773` and 2 test files still import from it. Next: migrate view caller, update tests, delete.

### GA-13 — Roadmap T-Shirt Sizing
- **What:** Update all remaining ⬜ items in this doc with Effort and Risk labels.
- **Phase:** 18
- **Priority:** Low
- **Effort:** S (doc only)
- **Status:** ✅ DONE (2026-06-30) — All GA-1–GA-14 now have Effort + Priority + Status. Remaining roadmap items below:

**Remaining items with sizing:**
| Feature | Effort | Risk | Priority |
|---------|--------|------|----------|
| Copy trading leaderboard linked in nav | XS | Low | Low |
| Trade Journal — credit redemption at checkout | S | Low | Low |
| Webhook outbound (signal events → external systems) | M | Low | Medium |
| Payoff diagram (multi-leg option payoff chart) | M | Low | Low |
| MTM P&L chart (intraday, real-time) | M | Med | Medium |
| Multi-tenant organizations (team accounts) | XL | High | Low |
| 0DTE War Room live (fully operational end-to-end) | L | Med | Medium |
| Strategy 2FA/TOTP login (GA-11) | L | Low | Low |
| Migrate accounts/signal_engine.py callers (GA-12 full) | S | Low | Low |
| Walk-forward report UI page | M | Low | Medium |
| Option screener (real-time CE/PE scan by OI/IV) | L | Med | Medium |
| Admin P&L dashboard (revenue, churn, MRR) | M | Low | Medium |
| Mobile PWA (service worker + offline support) | L | Low | Low |
| Public API v2 (streaming WebSocket) | XL | Med | Low |

### GA-14 — Safe Protocol in CLAUDE.md
- **What:** Add `## Safe Implementation Protocol` section to `CLAUDE.md`.
- **Phase:** 19
- **Priority:** Low
- **Effort:** S (doc only)
- **Status:** ✅ DONE (2026-06-30) — Section added to CLAUDE.md with 10 rules (GA-14 completed in prior session)
