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

### G-1 — CI/CD Pipeline
- **What:** GitHub Actions workflow: lint (flake8) → test (pytest) → deploy to Render on merge to main
- **Why:** Currently zero automation. A bad push can break production silently.
- **Risk:** Low. Additive only. No code changes.
- **Status:** ❌ Not started

### G-2 — Feature Inventory Document
- **What:** `FEATURE_INVENTORY.md` — one row per feature with Complete/Partial/Missing status
- **Why:** Phase 2 of the CTO brief. Enables prioritization and scope communication.
- **Risk:** Zero. Documentation only.
- **Status:** ❌ Not started

### G-3 — Strategy Plugin Base Class
- **What:** `BaseStrategy(ABC)` in `strategy/base.py` with abstract methods: `generate_signal()`, `validate_entry()`, `get_exit_rules()`. Existing ORB/VWAP/SMC/Wyckoff strategies implement it.
- **Why:** Phase 11. Strategies currently can't be swapped at runtime. No shared interface.
- **Risk:** Low. New file; existing strategies extended, not replaced.
- **Status:** ❌ Not started

### G-4 — Nginx + SSL Config
- **What:** `nginx/nginx.conf` for production with SSL termination, static file serving, WebSocket proxy
- **Why:** Phase 17. Daphne should not be internet-facing directly.
- **Risk:** Infrastructure only. No app code changes.
- **Status:** ❌ Not started

### G-5 — Automated DB Backup Schedule
- **What:** Celery beat task or cron to run `pg_dump` → S3/local archive daily at 11 PM
- **Why:** Phase 17. No disaster recovery path currently.
- **Risk:** Low. Additive Celery task.
- **Status:** ❌ Not started

### G-6 — NSE BHAV Download Fix
- **What:** `marketdata.tasks.download_nse_bhav` runs at 4:30 PM but `HistoricalOptionSnapshot` is empty — backtest uses yfinance fallback instead of real option chain data
- **Why:** Phase 14. Tier-1 backtest data never flowing. Root cause: download task likely failing silently.
- **Risk:** Low. Debug + fix download → data quality improvement.
- **Status:** ❌ Not started

### G-7 — Coupon / Promo Code System
- **What:** `Coupon` model (code, discount_pct/amount, max_uses, expiry) + Razorpay coupon integration at checkout
- **Why:** Phase 16. No way to run promotions or trial offers.
- **Risk:** Low. New model + migration. No existing billing code modified.
- **Status:** ❌ Not started

### G-8 — General Audit Log (User Actions)
- **What:** `AuditLog` model capturing user-login, subscription-change, API-token-rotate, trade-exit events. `TradeEventLog` exists for trade lifecycle only.
- **Why:** Phase 16. No compliance trail for user actions.
- **Risk:** Low. New model + signal hooks. No existing code broken.
- **Status:** ❌ Not started

### G-9 — Max Drawdown Live Circuit Breaker
- **What:** In `autotrade/tasks.py:monitor_positions`, check daily P&L against max-drawdown threshold (e.g. -15% of capital). If breached, call kill_switch automatically.
- **Why:** Phase 13. `max_drawdown()` exists in backtesting metrics but never enforced live.
- **Risk:** Medium. Touches live trade monitoring loop. Requires approval before schema change.
- **Status:** ❌ Not started

### G-10 — WS Reconnect Circuit Breaker
- **What:** In `optionchain/upstox_ws.py`, add exponential backoff cap + dead-man alert after N consecutive reconnect failures (currently reconnects indefinitely at 15s intervals)
- **Why:** Phase 5. Under sustained WS failure the option chain shows stale data with no alert.
- **Risk:** Low. Logic change only; no migration.
- **Status:** ❌ Not started
