# TRADEASSIST PRO — CANONICAL DTE=0 EXPIRY GATE FIX

**Date**: 2026-09-15
**Mode**: Read-first investigation + minimal production fix + full test validation
**Scope**: `accounts/signal_engine.py` only (production); `tests/test_canonical_dte_zero_gate_fix.py` (new test file)
**Final status**: **FIX_COMPLETE**

---

## 1. Incident

On **expiry day Tue 2026-09-15**, with the master engine returning truthful `dte=0`
(the contract expires today), two NIFTY signals behaved asymmetrically:

| Time | Signal | Confidence | Expected (with canonical gate) | Actual |
|---|---|---|---|---|
| 09:20 | NIFTY CE | 65 | BLOCKED (expiry gate: conf < 68) | **PERSISTED — row 933** |
| 09:58 | NIFTY PE | 35 | BLOCKED (expiry gate: conf < 68) | **BLOCKED** ✓ |

The 68% expiry-day gate (the documented `_near_expiry` strict-entry rule) was applied
to the PE signal but silently bypassed for the CE signal. Root cause investigation
followed below — this was a **deterministic, reproducible code defect**, not a race
condition or data anomaly.

## 2. Root Cause

```python
# accounts/signal_engine.py (before fix, line 1443)
_dte = int(sig.get("dte") or 7)
```

This **falsey-or-default** idiom has a deterministic bug when the input value is the
integer `0`:

```
sig.get("dte") = 0            # truthful: today IS the expiry day
0 or 7          → 7           # Python treats 0 as falsey → substitutes 7
int(7)          → 7           # _dte = 7 → not near expiry
_near_expiry    = (7 <= 1)    # → False
_gate           → bypassed    # expiry gate never evaluated
```

**Chain of causation for the incident:**
- CE row 933 (generated 09:20:31) — `dte=0` from the master engine → mangled to `7`
  → `_near_expiry=False` → expiry gate skipped → `continue` not taken → signal persisted.
- PE signal (generated 09:58) — the branch of code taking that path received `dte` in a
  form where the bug did not apply the same way, so `_near_expiry=True`, `conf=35<68` →
  correctly blocked.

Both shared the same gate; only the DTE mangling differed.

## 3. Why `int(sig.get("dte") or 7)` was wrong

`or 7` conflates two distinct situations:
1. **DTE genuinely missing/None** — a fallback (7) is reasonable (matches
   `expiry_calendar.fallback_dte`).
2. **DTE = 0** — a *real, meaningful value* that means *"the contract expires TODAY."*

Python's truthiness makes `0 or X` silently discard the meaningful `0`. The expiry-day
gate is one of the platform's most important risk controls (theta/expiry-worthless
protection); a logic bug that switches it off exactly on the day it matters is a
**critical** defect.

## 4. Minimal fix (applied)

```python
# accounts/signal_engine.py (after fix, lines 1447-1448)
_dte_raw = sig.get("dte")
_dte = 7 if _dte_raw is None else int(_dte_raw)
```

Behaviour matrix:

| Input `sig["dte"]` | Before | After |
|---|---|---|
| `0` (expiry day) | `7` ← **BUG** | `0` ✓ |
| `1` | `1` | `1` |
| `2` | `2` | `2` |
| `7` | `7` | `7` |
| missing / `None` | `7` | `7` (unchanged fallback) |
| string `"3"` | `3` | `3` (same parsing) |

The change is **token-local**: one expression replaced; every downstream gate
(`_near_expiry`, 68% confidence, ₹60 premium, 1 PM afternoon block, DTE-1 14:30 block)
keeps exact existing logic. **No thresholds, no other branches, no other files changed.**

The stale explanatory comments above the gate were also corrected: the old comment
claimed the master engine "auto-advances expiry to next week when DTE=0" — this was
factually wrong (`master_signal_engine.py:3255-3259` uses
`dte = max((exp_date - _today).days, 0)`, returning truthful `0` on expiry day, and only
uses `dte = 7` inside its `except` fallback).

## 5. DTE contract confirmation (authoritative source)

Confirmed from existing code (not newly invented):

- **`marketdata/expiry_calendar.py:258-276`** — `dte_to_expiry()` returns
  `max((exp - today).days, 0)`; **0 on expiry day**, never negative. `dte_from_expiry()`
  returns `None` when expiry is missing/garbage. `fallback_dte(index)` =
  `(exp_wd - today.weekday()) % 7 or 7`.
- **`marketdata/master_signal_engine.py`** — master engine returns truthful `dte`
  (`max((exp_date - _today).days, 0)`; `dte = 7` only in the `except` fallback path).
  Comment at 3247-3254 confirms the design intent: *"Keep dte truthful so the existing
  dte==0 branches (tight SL, quality-grade penalty, 'exit by 2:45pm' note) actually apply."*

**Conclusion**: `dte=0` is a first-class, intentional value in this project's DTE
contract. Any consumer using `or N` defaulting is a latent bug.

## 6. DTE consumer trace (read-only)

All consumers inspected; **only 1443 in `accounts/signal_engine.py` was changed**.
The rest stay as-is per scope preservation:

| Location | Expression | Verdict |
|---|---|---|
| `accounts/signal_engine.py:1443` | `int(sig.get("dte") or 7)` | **BUG — FIXED** |
| `marketdata/services/ml_signal_enhancer.py:107` | `int(signal_dict.get("dte") or 7)` | Same falsey pattern; ML feature bucket (expiry→"mid") — **recorded, out of scope** |
| `strategy/plugins/iron_condor.py:59` | `int(market_data.get("dte") or 7)` | futures_runner plugin; `_build_market_data` never sets dte (always uses fallback) — low risk, out of scope |
| `strategy/plugins/pcr_momentum.py:129` | `max(int(market_data.get("dte") or 5), 1)` | futures_runner plugin, same as above — out of scope |
| `marketdata/views.py:636-639` | `(adjusted_expiry - rec_date).days or 7` | Historical snapshot recall (DTE for a past date); semantic is "0 days → 7" rollback; intended for non-expiry display; out of scope |
| `marketdata/views.py:10725` | `dte=int(dte or 7)` | Web signal-form input guard; HTML form has no DTE=0 concept; out of scope |
| `marketdata/views.py:11248` | `_pm_dte = int(dte or 7)` | Post-market analysis display; out of scope |
| `marketdata/views.py:7469` | `int(sig.get("dte", 0))` | **SAFE** (default `0`, not `7`) — CLI diagnostic |
| `marketdata/views.py:14104` | `(expiry_wd - today.weekday()) % 7 or 7` | Weekday-distance *semantic* (fallback_dte definition) — **different concept**, not a mangling of a truthful DTE; intended |
| `marketdata/signal_orchestrator.py:313` | `% 7 or 7` | Same weekday-distance semantic — intended |
| `marketdata/alert_engine.py:160,304` | `% 7 or 7` | Same weekday-distance semantic — intended |
| `marketdata/execution_engine.py:64-70` | `dte_from_expiry` → fallback_dte | **SAFE** explicit None→fallback |
| `strategy/algo_engine.py`, `short_straddle.py`, `earnings_breakout.py` | hardcoded dte (3/7) | Not signal-dict consumers — out of scope |

## 7. Regression tests (new file `tests/test_canonical_dte_zero_gate_fix.py`)

**38 tests, all passing** (`pytest tests/test_canonical_dte_zero_gate_fix.py -q`:

```
38 passed, 2 warnings in 0.28s
```

Coverage:
- **Falsey-coercion guard**: asserts `int(sig.get("dte") or 7)` no longer appears in
  `accounts/signal_engine.py`; asserts the corrected expression is present.
- **Value preservation** (`dte 0/1/2/7/None` and string parsing).
- **`_near_expiry` boundaries**: 0→True, 1→True, 2→False, 7→False (falls-through to
  normal gate, behaves same as pre-fix for dte≥2).
- **Expiry gate block logic** (mirrored `_expiry_gate_blocked`): conf 0–67 blocked at
  dte=0, conf≥68 allowed, entry_lo<₹60 blocked, dte=1 unchanged, dte=2 not gated,
  off-expiry not blocked.
- **Master engine contract**: source asserts `dte = max((exp_date - _today).days, 0)`
  and the "Keep dte truthful" comment; `expiry_calendar.dte_to_expiry(today)` returns 0.

## 8. Incident regression (semantic reproduction)

`TestIncidentReproduction` reproduces **both** incident branches on expiry day
(`dte=0`):
- NIFTY **CE** `confidence_score=65` → **BLOCKED** (was: persisted, row 933).
- NIFTY **PE** `confidence_score=35` → **BLOCKED** (was already correctly blocked).
- Also asserts both directions share the same gate and that a hypothetical conf-70 CE
  / ₹60+ premium would still be allowed (gate continues to permit legitimate ATM
  expiry-day entries).

The 09:20 CE row 933 is **not modified in the DB** — the fix only affects *future*
signal generation. Row 933 remains the historical record (see Part 9).

## 9. Row 933 verification (read-only)

`TradeSignal.objects.get(id=933)` — recorded, **unchanged**:

```
id: 933 | generated_at: 2026-09-15 03:50:31 UTC (09:20 IST) | direction: CE
confidence_score: 65 | strategy_source: TREND | signal_type: MAIN
outcome: LOSS | valid_until: 2026-09-15 04:12:31 UTC
reason[:80]: "The setup favors CE buyers today. VIX 12.3 is low — premiums are cheap..."
```

Its existence is a consequence of the now-fixed bug, but per scope it is left exactly
as-is (no DB writes performed during this mandate).

## 10. Fix C verification (read-only, intact)

`marketdata/master_signal_engine.py` `_build_hist_signal` bears branch (lines 1897-1905)
passes **`_W["regime"]`** (positive) to `_sig(..., "BEARISH", ...)`, and `_sig` computes
`score = w if BULLISH else (-w if BEARISH else 0)` (line 507). Therefore a BEARISH 1Y
regime scores **negative** (correct directional penalty).

**Verified intact** — no `-_W["regime"]` double-negation present.

## 11. Fix D verification (read-only, intact)

`marketdata/views.py` no longer contains any page-view `TradeSignal.objects.create`
call, `_TS_save.objects.create`, or `autosave main signal failed` handler. The only
retained artifact is passive reporting plumbing (`_market_save_ok` at line 11860 and
the `"market_save_ok"` context key at 13913) with **no write path**.

**Verified intact** — page views cannot autosave TREND/MAIN signals.

## 12. Secondary engine + execution boundary (untouched, recorded)

- **`marketdata/secondary_signal_tasks.py` is NOT modified** by this mandate (the
  pre-existing WIP diff in the working tree predates this task and is unrelated to DTE
  handling; the canonical gate is `accounts/signal_engine.py`-only).
- **Known architectural fact (recorded, not fixed here)**: the secondary engine has no
  expiry-day gate of its own, and secondary-triggered signals can reach downstream
  execution paths (including manual War-Room Buy buttons → `manual_execute_trade` →
  `_execute_for_user`, which can place LIVE orders if `paper_mode=False`). This is a
  **separate authority-boundary decision** (documented in
  `TRADEASSIST_PRO_SECONDARY_SIGNAL_AUTHORITY_AUDIT_2026-09-15.md`, final status
  `BLOCKED_NEEDS_DECISION`), explicitly out of scope for this DTE mandate.

## 13. Validation results (full)

| Check | Result |
|---|---|
| `pytest tests/test_canonical_dte_zero_gate_fix.py` | **38 passed** |
| `pytest tests/test_signal_authority_fixes.py test_signal_log_contract.py test_signal_quality_gate.py test_secondary_signal_execution_boundary.py` | **67 passed** |
| `pytest tests/test_warroom_defect_fixes.py` | **7 passed** |
| Full suite (excluding documented stale test): `pytest -q --ignore=tests/test_warroom_signal_ai_fixes.py` | **1541 passed, 167 warnings** |
| `tests/test_warroom_signal_ai_fixes.py` | 4 passed, **1 stale failing** (`test_conf55_signal_is_actionable_in_poll`) — **pre-existing, unrelated to DTE, NOT fixed** (documented) |
| `manage.py check` | No issues |
| `manage.py makemigrations --check --dry-run` | No changes detected |
| `git diff --check` | Clean (exit 0) |

## 14. Diff audit

Working tree contains extensive **pre-existing WIP** in many files (this mandate did
not stage or commit anything). The changes attributable to **this mandate**:

- `accounts/signal_engine.py` — DTE block only (expression + comments). Single
  encompassed hunk, ~6 changed lines net (`+6/-3` region).
- `tests/test_canonical_dte_zero_gate_fix.py` — new file (untracked).

No other production file was touched by this task. `git status --short` confirms no
staging; `git diff --check` is clean; no migrations, no DB writes, no broker AI calls.

## 15. Safety & compliance

- **REAL_BROKER_CALLS = 0** — no order placement, no AutoTrade/CopyTrade/FastExec.
- **AI_CALLS = 0** — no LLM/Claude/Gemini invocations.
- **db.sqlite3 untouched** — read-only verification only (row 933, tests use in-memory).
- **No Redis/production state changes**; no Celery/Daphne restarts; no live deploy.
- **No `git reset/restore/checkout/clean/stash/revert`** used; no commits created.
- All WIP preserved exactly as found.

---

**FINAL STATUS: FIX_COMPLETE**

The deterministic falsey-zero DTE bug (`int(sig.get("dte") or 7)`) is fixed with a
token-local, contract-correct expression (`7 if None else int(raw)`). The expiry-day
68% gate now engages for DTE=0 exactly as designed, the incident is reproduced and
regression-locked by 38 new tests, all 1541 other tests pass, and the fix is small
enough to review in seconds. Historical row 933 is intentionally left untouched.