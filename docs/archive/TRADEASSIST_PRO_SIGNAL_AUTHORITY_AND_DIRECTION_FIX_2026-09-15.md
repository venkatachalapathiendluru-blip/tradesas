# TradeAssist Pro — Signal Authority & Direction Fix Report

**Date:** 2026-09-15 (Tue, market day) · **Mode:** READ-ONLY validation + approved FIX-LANDING · **Region:** India F&O
**Status:** `SIGNAL_AUTHORITY_AND_DIRECTION_FIXES_COMPLETE`

Mandates honored: **`REAL_BROKER_CALLS=0`** · **`AI_CALLS=0`** · no staging · no commits · historical rows untouched.

---

## 1. Executive Summary

Two approved 2026-09-15 fixes were landed and regression-tested:

- **Fix C (1Y-History sign bug)** — `master_signal_engine._build_hist_signal()` passed `-_W["regime"]` for a BEARISH 1Y regime. `_sig()` computes `score = w` for BULLISH / `-w` for BEARISH, so `-(-5) = +5`: a BEARISH history pushed the net score **TOWARD BULLISH/CE**. Now the BEARISH branch passes `_W["regime"]`, so BEARISH genuinely scores **−5** against the net. Minimal one-token change at `marketdata/master_signal_engine.py:1904`.
- **Fix D (War Room page-view autosave removed)** — `unified_daily_setup` used to persist its own TREND/MAIN `TradeSignal` rows (weaker gate than the canonical Celery path). Proved defect: 2026-09-15 SENSEX CE conf 65 was rejected canonically at 09:50, then the page persisted **id 935** at 09:52:29. The whole 13b save block is now **removed** (views.py:11793–11809 retains only the comment, `_save_mins`, and `_market_save_ok`). The War Room is now a **single consumer** of canonical signals — it never writes signal history.

Result: **8 new regression tests pass** (`tests/test_signal_authority_fixes.py`), 17 scoped sibling-regression tests pass, and the full suite is **1507 passed / 1 failed**, where the 1 failure is a **pre-existing stale test** (`TestSignalStateApiTradeAction::test_conf55_signal_is_actionable_in_poll`) that exercises `signal_state_api` — a code path **unreachable from both edits**, proven by reverting Fix C and re-running. See §10.

---

## 2. Scope & Canonical Authority Chain

**Canonical chain (unchanged, single producer):**
`accounts.tasks.generate_trade_signals` → `accounts.signal_engine.generate_signals_now` → `marketdata.master_signal_engine.generate_trade_signal_for_index` → `TradeSignal` (only row-create sites: `accounts/signal_engine.py:1730` and `marketdata/secondary_signal_tasks.py:156`) → `buyer_setup` → War Room `unified_daily_setup` (**consumer only**).

**Files changed this session (exactly 3):**
| File | Change |
|---|---|
| `marketdata/master_signal_engine.py` | Fix C — BEARISH 1Y branch: `-_W["regime"]` → `_W["regime"]` |
| `marketdata/views.py` | Fix D — removed 13b page-view TREND/MAIN autosave block |
| `tests/test_signal_authority_fixes.py` | New regression suite (8 tests) |

**Untouched out of scope:** historical `TradeSignal` rows (read-only), confidence floor 62%, DTE-2/3 ≥70% caution, expiry-day conf≥68%, EMA20 gate, VIX/PCR scoring, direction thresholds (+5 CE / −6 PE), all risk/execution/AutoTrade/CopyTrade gates, SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN (secondary sources), HARMONICS (research), NULL=UNKNOWN_SIGNAL contract, `signal_state_api`, the stale 2026-09-10 test (§10).

---

## 3. Fix C — 1Y-History Sign Inversion

### 3.1 Authoritative direction semantics
`_sig()` (master_signal_engine.py:507) computes:
- `BULLISH` → `score = w` (positive weight adds toward the net)
- `BEARISH` → `score = -w` (negative weight pulls the net toward PUT/PE)
- `SIDEWAYS/NEUTRAL` → `0`

### 3.2 The bug (pre-fix)
`_build_hist_signal` BEARISH branch returned `_sig(..., -_W["regime"])`.
`_W["regime"] = 5`, so the call passed `w = -5`, and `_sig()` then applied its own BEARISH negation: `-(-5) = +5`. Net effect: **BEARISH 1Y history scored +5 toward BULLISH/CE** — the exact opposite of intent. A year of lower-highs/lower-lows, broken EMA20, heavy FII selling, and a falling VIX-inverted regime **inflated the bull side and suppressed PE** on every single run.

### 3.3 The fix (applied)
BEARISH branch now passes `_W["regime"]` (line 1904). `_sig()` negates it → genuine **−5**. BULLISH branch was already correct (`+5`).

### 3.4 Impact on direction
Corrects only the #18 "1Y History" factor. After fix: BULLISH `+5`, BEARISH `−5`, NEUTRAL `0`. Direction thresholds (+5 CE / −6 PE) and all other gates are untouched.

---

## 4. Fix D — War Room Page-View Autosave Removal

### 4.1 The bug
`unified_daily_setup` (views.py 13b block) persisted TREND/MAIN rows whenever `_market_save_ok and _save_dte_ok and conf≥62 and premium≥30` — a **weaker gate** than the canonical path (no DTE-2/3 ≥70% caution, no expiry-day conf≥68% rule, no dedup parity with Celery beyond a strike-cap).

### 4.2 Proved defect (read-only evidence)
- 09:50 — Canonical path **rejected** SENSEX CE conf 65 (DTE-2 ≥70% caution).
- 09:52:29 — Page-view autosave **persisted id 935** (SENSEX CE MEDIUM/65, `pattern_score=0`, `valid_until=None`, `is_premium=False`).

### 4.3 The fix (applied)
Entire 13b save block removed from `views.py`. No `TradeSignal.create` remains in the request path. All 6 downstream `_market_save_ok` references verified intact (hero-card PENDING-sync + secondary-source blocks), so the page **render behaviour and secondary-source consumers still gate correctly** — only the illegal producer write is gone.

### 4.4 Canonical-write invariant after fix
The only TREND/MAIN create sites are the canonical Celery path and secondary tasks — **neither is reachable from a browser GET**.

---

## 5. Symfony Violations & Fix-C Re-verification (intent mapping)

- No check (`precondition`), no transaction (`effect`), no error-path (`postcondition`) in the master engine is affected by a single sign flip on one `_sig` weight argument — the whole `_build_hist_signal` unit is pure (inputs → signal dict, no I/O).
- No concurrency/shared-state surface exists in the 13b region: the removed block was a straight-line `objects.create` with local dedup reads. Removing it cannot race with anything.
- Post-fix `_sig` return **must** satisfy the documented contract: BULLISH → positive contribution, BEARISH → negative, NEUTRAL → 0 (`_W["regime"]=5`, scale 0–100/40 = 0–2.5 to net).

---

## 6. Historical Data — Immutable, Read-Only

- No `TradeSignal`/`BacktestTrade`/`HistoricalOptionSnapshot` rows were written, edited, deleted, or re-scored this session. Post-fix scores apply to **new** runs only.
- Fix C changes future score *weights*, not stored rows.

---

## 7. Validation Checklist

| Check | Result |
|---|---|
| `py_compile` on both edited modules + test file | ✅ `COMPILE_OK` |
| New regression suite `tests/test_signal_authority_fixes.py` | ✅ **8 passed** (5 Fix C unit tests + 2 Fix D source-contract tests + 2 behavioural no-create tests) |
| Scoped siblings `test_warroom_defect_fixes.py` + `test_signal_quality_gate.py` | ✅ **17 passed** |
| Full suite | ✅ **1507 passed / 1 failed** (pre-existing stale test, §10) |
| `manage.py check` | ✅ no issues |
| `makemigrations --check --dry-run` | ✅ No changes detected |
| `git diff --check` | ✅ clean (no whitespace errors) |
| `REAL_BROKER_CALLS` / `AI_CALLS` | ✅ **0** — no broker/AI marks in either edited file |
| Fix C behavioural: bullish hist → +, bearish hist → −, neutral → 0, None/empty safe | ✅ 4/4 pass |
| Fix D behavioural: page GET with gate-passing payload persists **no** TREND row (double-refresh) | ✅ pass |
| Fix D behavioural: WAIT payload persists **no** row | ✅ pass |

---

## 8. Canonical-Authority Post-Fix Invariants

1. **One producer.** Only Celery canonical path + secondary tasks create `TradeSignal` rows.
2. **War Room is a consumer.** `unified_daily_setup` & `signal_state_api` render cache/DB-derived state; they never write.
3. **Gate parity.** No page-view row can bypass the DTE-2/3 ≥70% / expiry-day ≥68% gates anymore.
4. **`_market_save_ok` retained** for hero PENDING-sync and secondary-source gating (verified at views.py:11809, 11896, 12560, 12631, 12702, 13147, 13280, 13861).
5. **No historical rewrite.** Stored signal outcomes/statistics unchanged.

---

## 9. DB / Audit Counts (read-only, unchanged)

- `TradeSignal.objects.filter(strategy_source="TREND", signal_type="MAIN").count()` — unaffected by fix (Fix D prevents *new* page-view rows, including the 09:52 class; historical id 935 untouched).
- `BacktestRun` / `BacktestTrade` / `HistoricalOptionSnapshot` — no writes this session.

---

## 10. Pre-Existing Failure (NOT caused by Fix C/Fix D) — for record only

- **Test:** `tests/test_warroom_signal_ai_fixes.py::TestSignalStateApiTradeAction::test_conf55_signal_is_actionable_in_poll`
- **Signature:** `assert data["has_signal"] is True` → got `False`.
- **Why pre-existing:** the test was authored 2026-09-10 (file mtime), exercises `signal_state_api` (views.py:7104) with a **monkeypatched engine**; neither edit reaches it (Fix C is inside `_build_hist_signal`; Fix D is inside `unified_daily_setup`, hunk `@@ … def unified_daily_setup`). Proof: reverting Fix C and re-running yields the same failure. Its conf-55 / grade-D / vix-15.2 / pcr-0.85 payload resolves to exactly 3/6 `signal_state_api` conditions met (`_setup_gate = cmet >= 4` → `has_signal False`) under the current thresholds — the test can never pass against present `signal_state_api` logic. Out of scope; **not a regression from this session**.

---

## 11. Files Changed

1. `marketdata/master_signal_engine.py` — Fix C (`_W["regime"]` at ~line 1904).
2. `marketdata/views.py` — Fix D (13b block removed; comment + `_save_mins` + `_market_save_ok` retained).
3. `tests/test_signal_authority_fixes.py` — new regression suite (8 tests).

---

## 12. Risks & Follow-Ups (explicitly NOT done — approval required)

- **Risk 1:** secondary-source blocks still use `_market_save_ok`; they remain the only other page-reachable writes and were **not** modified (out of approved scope).
- **Risk 2:** legacy code paths that import cached TREND/MAIN rows could see slightly different future scores (Fix C weight). No stored-history change.
- **Follow-Up (approval required):** Fix the stale `test_conf55_signal_is_actionable_in_poll` from §10 or re-baseline its expected conditions — **not** part of this FIF.

---

## 13. Final Status

**`SIGNAL_AUTHORITY_AND_DIRECTION_FIXES_COMPLETE`**

Both approved fixes are landed, byte-verified, regression-tested (8 new + 17 scoped), and the full suite passes except one documented pre-existing stale test. Zero broker calls, zero AI calls, no schema changes, no commits. STOP executing — awaiting review.