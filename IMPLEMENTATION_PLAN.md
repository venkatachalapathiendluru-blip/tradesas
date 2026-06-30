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
- **Approval needed:** Yes — medium change touching 6 files
- **Status:** ⬜ Pending approval

### P2-2 — Single Black-Scholes implementation
- **Files:** `accounts/backtest.py`, `optionchain/services.py`, `management/commands/historical_backtest.py`
- **Fix:** Remove 3 duplicates; all import from `marketdata.backtest_engine._bs()`
- **Approval needed:** Yes
- **Status:** ⬜ Pending approval

### P2-3 — Decompose marketdata/views.py Phase 1 (API endpoints)
- **Target:** Extract ~40 pure API views into `marketdata/views/api.py`
- **Approval needed:** Yes — high-impact refactor
- **Status:** ⬜ Pending approval

### P2-4 — AI Provider Abstraction
- **New file:** `marketdata/services/ai_provider.py`
- **Pattern:** Protocol class + Claude/Gemini/RuleBased concrete implementations
- **Approval needed:** Yes
- **Status:** ⬜ Pending approval

### P2-5 — Separate Celery beat from worker (production)
- **Files:** `render.yaml`
- **Fix:** Add dedicated `celery-beat` service; remove `-B` from worker command
- **Approval needed:** Yes — touches production config
- **Status:** ⬜ Pending approval

### P2-6 — Add Dockerfile + docker-compose.yml
- **Files:** New `Dockerfile`, `docker-compose.yml`
- **Services:** Django/Daphne, Celery worker, Celery beat, Redis, PostgreSQL
- **Approval needed:** Yes
- **Status:** ⬜ Pending approval

---

## PRIORITY 3 — Medium Impact (Month 2-3)

| # | Task | Status |
|---|---|---|
| P3-1 | Resolve PreBuiltAlgo duplicate (migration required) | ⬜ Pending |
| P3-2 | Resolve OptionTrade duplicate (migration required) | ⬜ Pending |
| P3-3 | marketdata/views.py decomposition Phase 2 | ⬜ Pending |
| P3-4 | Options Greeks display in option chain UI | ⬜ Pending |
| P3-5 | Fibonacci retracement in indicators.py | ⬜ Pending |
| P3-6 | Anchored VWAP in indicators.py | ⬜ Pending |
| P3-7 | Encrypt broker tokens (Fernet) | ⬜ Pending |
| P3-8 | Structured JSON logging | ⬜ Pending |

---

## PRIORITY 4 — Future (Quarter 2)

| # | Task | Status |
|---|---|---|
| P4-1 | Wyckoff phase detection engine | ⬜ Pending |
| P4-2 | Breaker Blocks + Mitigation Blocks | ⬜ Pending |
| P4-3 | Walk-forward backtesting | ⬜ Pending |
| P4-4 | Kelly Criterion position sizing | ⬜ Pending |
| P4-5 | 0DTE War Room | ⬜ Pending |
| P4-6 | Multi-leg options payoff | ⬜ Pending |
| P4-7 | AI Chat interface | ⬜ Pending |
| P4-8 | Redis Sentinel / HA | ⬜ Pending |

---

## Completed Changes Log

| Date | Task | Files Changed | Notes |
|---|---|---|---|
| 2026-06-30 | P1-1 Lot size fix | option_reversal/views.py | NIFTY 50→65 |
| 2026-06-30 | P1-2 requirements.txt | requirements.txt | anthropic + google-generativeai |
| 2026-06-30 | P1-3 Password validators | settings.py | 4 built-in validators |
| 2026-06-30 | P1-4 CSRF cleanup | accounts/views.py | Removed 2 unjustified exempt |
| 2026-06-30 | P1-5 Health endpoint | urls.py + trading_assistant/views.py | /health/ JSON probe |
