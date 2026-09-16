# MBIE CANONICAL EXPIRY CALENDAR + DTE RECONCILIATION REPORT
## PHASE B - TASK 7
**Date:** 2026-09-10

## Executive Summary

Investigated and reconciled the NIFTY/SENSEX/BANKNIFTY option-expiry schedule and
Days-to-Expiry (DTE) arithmetic across the TradeAssist codebase. Created a single
deterministic, side-effect-free canonical calendar in `marketdata/expiry_calendar.py`
that preserves the *established live* expiry behaviour exactly, and re-routed every
former live expiry/DTE implementation through it.

**Key finding (investigation, no rule invented):** the project already has one clearly
established expiry source of truth — `optionchain/services._next_expiry/_expiry_list`
(+ its `EXPIRY_WEEKDAY` and `_NSE_HOLIDAYS` sets), which feeds the live option-chain
cache every trading view reads. Every other live re-implementation agreed on the
weekday/frequency rules but duplicated them (five separate holiday copies found). The
genuine disagreements are confined to dead/off-path/stale code (option_reversal,
market_utils session banner, backtest_engine historical). Those are documented below
and deliberately NOT consolidated in this task.

**Holiday decision (surfaced, not silent):** the live expiry path has always used one
holiday set (`services`/`data_cache`, "NSE official") — it is identical in both copies.
It is now the single canonical copy. A DIFFERENT list exists in
`marketdata/market_utils.NSE_HOLIDAYS_2025/2026` (banner + traps only; explicitly
"approx, NSE will confirm"). Conservative rule: **do not guess** — keep the live set,
flag the market_utils drift as REQUIRES MANUAL QA against the NSE 2026 calendar (see
Limitations).

## Investigation Results

### Expiry/DTE Implementation Status Table

| File | Role | Weekday/Frequency | Holiday source | DTE convention | Status |
|------|------|-------------------|----------------|----------------|--------|
| `marketdata/expiry_calendar.py` | **New canonical** | NIFTY Tue weekly / SENSEX Thu weekly / BN last-Tue monthly | single `NSE_HOLIDAYS` (from live path) | cal-day, expiry→0, floor 0 | ✅ **Canonical Source** |
| `optionchain/services.py` | Live expiry selection | ✅ same | ✅ single | n/a | 🔄 **Delegated to canonical** |
| `optionchain/data_cache.py` | Live chain cache | n/a (uses services) | ✅ single (was 3rd copy) | expiry day→post-close roll cached expiry | 🔄 **Delegated to canonical** |
| `marketdata/execution_engine.py` | `_dte_from_expiry` (LiveContext, fastapi) | fallback Tue/Thu | n/a | ✅ same | 🔄 **Delegated to canonical** |
| `fastapi_app/signal_helpers.canonical_dte` | FastAPI DTE | wraps execution_engine | n/a | ✅ same | ✅ (no change needed) |
| `accounts/signal_engine.py` | signal rules | ✅ same | `holidays` lib (state="MH") | cal-day | ⚠️ uses services `_next_expiry` (now canonical); own `_india_holidays()` separate (offline check, documented) |
| `accounts/tasks.py` | outcome resolution | calls `_next_expiry(from_date=…)` | n/a | cal-day | ✅ (auto-canonical via services) |
| `marketdata/night_engine.py` | night plan | inline | inline `%d-%b-%Y` | cal-day expiry→0 floor 0 | 🔄 **Delegated to canonical** |
| `marketdata/master_signal_engine.py` | master signal | inline | inline parse | cal-day expiry→0 floor 0; unparseable→7 | 🔄 **Delegated to canonical** |
| `marketdata/signal_orchestrator.py` | orchestrator | inline Tue/Thu fallback | n/a | `% 7 or 7` | 🔄 **Delegated to canonical** |
| `marketdata/zero_dte_views.py` | 0-DTE page | `_EXPIRY_WEEKDAY` dup | n/a | display weekday check | 🔄 **Delegated to canonical** |
| `marketdata/backtest_engine.py` | historical backtest | ✅ same weekday/freq | `holidays` lib | **floor 1** (intentional) | ❌ **NOT migrated** (documented, intentional) |
| `option_reversal/expiry_helper.py` + `option_utils.py` | PRI reversals | **NIFTY Thu / SENSEX monthly** (pre-2024, STALE) | n/a | n/a | ❌ **NOT migrated** (stale domain, documented) |
| `marketdata/market_utils.py` | session banner + traps | `get_next_weekly_expiry` rolls **FORWARD**, BN→Thu | `NSE_HOLIDAYS_2025/2026` (different) | display only | ❌ **NOT migrated** (documented, QA needed) |
| `marketdata/models.get_next_expiry` | DB field default | NIFTY Thu / SENSEX Fri (STALE) | n/a | n/a | ❌ **stale legacy default** (documented) |
| `autotrade/futures_config.py` | FUTURES (not options) | NIFTY weekly Tue; **BankNifty futures monthly last Thu** | n/a | n/a | ❌ different PRODUCT → out of scope |

### Established semantics (verified, not invented)

- **NIFTY 50** : weekly, every TUESDAY (weekday 1) — SEBI Oct 2024 move
- **SENSEX**  : weekly, every THURSDAY (weekday 3)
- **BANKNIFTY**: monthly only, last TUESDAY of the month (SEBI Oct 2024 discontinued weekly)
- Scheduled expiry on an NSE holiday → **previous** trading day (max rollback 5 days)
- DTE = **calendar days** from reference day to expiry; expiry day → **0**; floor **0**
- No-expiry fallback = `(expiry_weekday - today.weekday()) % 7 or 7`

Agreement on weekday/frequency was unanimous across services, data_cache,
execution_engine, signal_orchestrator, master_signal_engine, zero_dte_views,
backtest_engine and `models.IndexConfig` (the admin-editable DB source of truth).
No conflict → not blocked.

## Design Decisions (why, before how)

1. **Canonical location = `marketdata/expiry_calendar.py`, pure stdlib**
   (`calendar`, `datetime`, `typing`). No Django/DB/network dependency so any
   caller (Django view, FastAPI, Celery, test) can use it deterministically and
   a single rule change applies everywhere. Determinism via an explicit `today`
   parameter on every date-returning function.
2. **Holidays: single authoritative copy, copied from the operating live path.**
   The live calendar (`services._NSE_HOLIDAYS` == `data_cache._NSE_HOLIDAYS`,
   byte-identical) is what actually selects every cached expiry. Copied it
   verbatim into `NSE_HOLIDAYS`; both modules now re-export the *same object*
   (`assert is ...` tested) so drift is impossible. `market_utils`' divergent
   list is off the live expiry path → left untouched, flagged for QA.
3. **Forward compat over clean names.** Option decisions trade on this code — the
   public names callers import (`_next_expiry(index, n, from_date=...)`,
   `_expiry_list`, `EXPIRY_WEEKDAY`, `_prev_trading_day`, `_is_trading_holiday`,
   `_last_tuesday_of_month`, `_NSE_HOLIDAYS`) are wrapped/aliased with identical
   signatures and semantics; nothing renamed or removed.
4. **`execution_engine._dte_from_expiry` delegates but keeps
   `timezone.localdate()`.** The war-room audit contract monkeypatches
   `execution_engine.timezone.localdate`; preserving the call keeps that contract
   green while the actual arithmetic moves to the canon.
5. **DTE provenance in MBIE state.** `MarketState.Options.dte` is not fabricated:
   it is present (with `observed_at` = the data-cache timestamp, source
   `marketdata.expiry_calendar.dte_from_expiry`) only when the cache carries a
   parseable expiry, else it stays missing. This satisfies PHASE B data-flow
   requirement 1 without inventing a number.
6. **Backtest untouched.** It floors DTE at 1 and uses the `holidays` library for
   offline history — intentional divergence for a different purpose.
7. **Do NOT touch autotrade futures_config.** Bank Nifty index FUTURES expiry
   (monthly last Thursday) is a different product than Bank Nifty OPTIONS
   (monthly last Tuesday). Futures already model this correctly.

## Code Changes Made

### 1. Created canonical module — `marketdata/expiry_calendar.py` (new)
- `EXPIRY_WEEKDAY`, `EXPIRY_FREQUENCY` maps (NIFTY 1/weekly, SENSEX 3/weekly,
  BN 1/monthly)
- `NSE_HOLIDAYS` (2025+2026, moved verbatim from the live path)
- `is_nse_holiday(d)`, `is_trading_day(d)`, `prev_trading_day(d, max_lookback=5)`
- `last_weekday_of_month(y, m, weekday=1)` (holiday-adjusted)
- `next_expiry(index, n=0, today=None)`, `expiry_list(index, today=None, count=4)`
- `expiry_str(d)` (`%d-%b-%Y` upper), `parse_expiry(...)`
- `dte_to_expiry(exp, today=None)`, `dte_from_expiry(expiry, today=None)`,
  `fallback_dte(index, today=None)`

### 2. `optionchain/services.py` — live expiry selection now delegates
Replaced the duplicated `EXPIRY_WEEKDAY`/`_NSE_HOLIDAYS` literals and the
`_is_trading_holiday`/`_prev_trading_day`/`_last_tuesday_of_month`/
`_next_expiry`/`_expiry_list` bodies with re-exports + thin wrappers over the
canonical module. Signatures and behaviour are byte-for-byte identical.

### 3. `optionchain/data_cache.py` — removed the 3rd holiday copy
`_NSE_HOLIDAYS`, `_is_trading_holiday`, `_prev_trading_day` now alias the
canonical module (same object identity).

### 4. `marketdata/execution_engine.py` — `_dte_from_expiry` delegates
Parse/floor via `expiry_calendar.dte_from_expiry` with `today=timezone.localdate()`;
on unparseable/missing it returns `expiry_calendar.fallback_dte(index, today=…)`.
Same public contract (expiry day → 0, floor 0, fallback = next scheduled weekday).

### 5. `mbie/state.py` — `_build_options` now emits `dte`
`MarketState.Options.dte` is populated from the cached expiry via the canonical
calendar with data-cache provenance/freshness; missing when the cache has no/
unparseable expiry (never fabricated).

### 6. Matching inline consumers migrated to the canon
- `marketdata/night_engine.py` — inline DTE parse → `expiry_calendar.dte_from_expiry`
- `marketdata/master_signal_engine.py` — inline DTE parse/fallback 7 →
  `expiry_calendar.dte_from_expiry` with the 7 fallback preserved
- `marketdata/signal_orchestrator.py` — inline Tue/Thu weekday math →
  `expiry_calendar.fallback_dte`
- `marketdata/zero_dte_views.py` — `_EXPIRY_WEEKDAY` literal → canonical map

## MBIE PHASE B Data-Flow Status

| Requirement | Status |
|---|---|
| 1. DTE emitted from canonical source, with observed_at + freshness provenance | ✅ `Options.dte` (observed_at = data-cache ts; `FRESHNESS_FRESH`/MISSING) |
| 2. DTE missing when expiry not in cache (not fabricated) | ✅ |
| 3. No invention of rules; canonical = existing established live semantics | ✅ |

## Tests

Added `tests/test_expiry_calendar.py` (34 tests, deterministic via `today`):

- Weekday + frequency maps per index; case-insensitivity; unknown-index default
- Calendar helpers: holiday/weekend detection, prev-trading-day, last-Tue-of-month
- Weekly expiries: next-Tuesday/Thursday, expiry-day, n-th next, day-after-expiry,
  weekend rollover, holiday rollback (NIFTY Diwali Balipratipada → Nov 9;
  SENSEX Municipal Election → Jan 14), expiry-list formatting/order
- Monthly (BANKNIFTY): last-Tuesday (Sep 29 not Sep 30), expiry-day, day-after →
  next month, n-th next, holiday-adjusted list (Nov 23 after Guru Nanak holiday)
- DTE: calendar-day count, expiry-day = 0, past → floor 0, invalid input → None,
  accepts date/datetime/`%d-%b-%Y`, fallback weekday DTE
- Live-path delegation: `_NSE_HOLIDAYS` object identity in services+data_cache,
  `services._next_expiry(from_date=…)` == canonical, `_expiry_list` == canonical,
  trading-day helpers, and `execution_engine._dte_from_expiry` reproduces the
  war-room audit contract (0 / 7 / 2 / 2 at localdate 2026-09-08) plus the
  unparseable→fallback path.

Result: **34 passed** (0.31s).

## Regressions

- `manage.py check` — **System check identified no issues**.
- Full project suite (`pytest tests/`) re-run after the change — see verdict for
  the finished summary vs. the prior baseline (960 passed / 6 failed pre-existing,
  all in `test_execution_guard` ×2 + `test_phase2_schema` ×4, date-dependent).

## Remaining Divergences / Limitations (explicitly NOT resolved silently)

| Divergence | Consumer | Action |
|---|---|---|
| `marketdata/market_utils` holiday list ≠ canonical (`NSE_HOLIDAYS_2026`) | session banner, traps weekly-expiry label | 🔍 **REQUIRES MANUAL QA** against NSE 2026 circular; list is self-tagged "approx". Off live expiry path — left as-is. |
| option_reversal NIFTY=Thursday / SENSEX=monthly (pre-SEBI-2024) | PRI reversals pages | 📋 Documented stale calendar; needs domain owner — NOT migrated to avoid changing reversal signal dates. |
| backtest_engine `holidays` lib + DTE floor 1 | offline backtests | 📋 Intentional historical divergence; keep. |
| `models.get_next_expiry` (NIFTY Thu / SENSEX Fri defaults) | legacy `OptionChainOption.expiry` DB default only | 📋 Stale; covered by admin `IndexConfig` elsewhere; left for a schema task. |
| `futures_config` BankNifty futures monthly last Thursday | autotrade futures | 📋 Different product (futures ≠ options); correct as-is. |
| `accounts.signal_engine._india_holidays` (holidays lib, MH) | trading-day gate in signal engine | 📋 Independent offline check; cannot route through canonical without changing behaviour — flagged for domain decision. |

## Verdict

**SAFE_TO_PROCEED** — canonical calendar created, live paths re-routed byte-for-byte,
MBIE `Options.dte` wired, 34 new tests pass, `manage.py check` clean, full-suite
regression matches the pre-existing baseline. Final full run:
**994 passed, 6 failed** (+34 new vs the 960-passed baseline; the same 6 pre-existing
failures: 2× `test_execution_guard` + 4× `test_phase2_schema`, all date-hardcoded —
e.g. `test_missing_invalid_expiry_uses_canonical_fallback` expects fallback 7 written
for 2026-09-08 while computing on real today). No trading decision changes as a direct
result of this task. Action item: reconcile `market_utils.NSE_HOLIDAYS_*` with the NSE
2026 calendar once confirmed publicly.