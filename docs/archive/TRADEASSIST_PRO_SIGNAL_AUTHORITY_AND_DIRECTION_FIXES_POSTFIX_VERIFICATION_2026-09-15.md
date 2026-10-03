# TradeAssist Pro — Signal Authority & Direction Fixes — Post-Fix Verification

**Date:** 2026-09-15 (Tue, market day) · **Mode:** READ-ONLY verification (no writes, no strategy changes) · **Region:** India F&O
**Status of inspected fixes:** Fix C `VERIFIED` · Fix D `VERIFIED`
**Mandate honored:** `REAL_BROKER_CALLS=0` · `AI_CALLS=0` · no staging · no commits

---

## 1. FIX C — VERIFIED

**File:** `marketdata/master_signal_engine.py` (`_build_hist_signal` BEARISH branch ~line 1904)

**Contract check (exact):**
- `_W["regime"] == 5` — confirmed at module load (`_W` dict, "regime": 5).
- `_sig(name,key,bias,value,reason,w)`:
  - BULLISH → `score = w`
  - BEARISH → `score = -w`
  - NEUTRAL → `score = 0`
  - (verified at `_sig` definition, master_signal_engine.py:497-509)
- BEARISH branch of `_build_hist_signal` now passes `_W["regime"]` (a positive 5) so that `_sig()` scores it **−5** -> genuinely pushes the net toward the PUT side.
- The temporary `-_W["regime"]` that scored **+5** (pushed toward CE) is gone — verified no other entity does a double-negation.
- BULLISH branch untouched (`+5`).
- NEUTRAL → 0. `None`/empty history → `None` (safe).

**Regression tests (Fix C):** 4 unit tests, ALL PASS
- `test_hist_bullish_scores_positive` → +5
- `test_hist_bearish_scores_negative` → −5  ← pins the Fix C sign
- `test_hist_neutral_scores_zero` → 0
- `test_hist_none_and_empty_safe` → safe

---

## 2. FIX D — VERIFIED

**File:** `marketdata/views.py`

**Verified removal (page-view autosave):**
- No `TradeSignal` row is created by the TREND/MAIN autosave block in `unified_daily_setup`. The 13b block that previously did `TradeSignal.objects.create(..., signal_type="MAIN", strategy_source="TREND", ...)` on page view is **fully removed**.
- Source-scan of `marketdata/views.py` confirms: **zero** `TradeSignal.objects.create(` calls remain that use `signal_type in ("TREND","MAIN")` + browser-GET reachability. The only remaining `TradeSignal.objects.create` calls in views.py are *secondary-source* producers (SCALP / VOLPROFILE / SMARTMONEY / NIGHTPLAN / HARMONICS) — all gated behind `_market_save_ok` (market hours + weekday) and the AI quality gate (option buyer: VIX/PCR/DTE/grade/FII). These are supporting-source rows, not canonical TREND/MAIN rows, and match the documented canonical-authority model (only `accounts.signal_engine` creates TREND/MAIN).

**Removed-write proof on disk (git):**
- `git diff marketdata/views.py` shows removal of the entire `# Autosave main signal` block (multi-hunk: the `# ── 13b ...` comment + the shared `_market_save_ok`/`_TS_save` gating + `objects.create(...)`).
- The tracker comment above the block explicitly documents: *"TradeSignal rows are created ONLY by ... accounts.signal_engine ... and ... (secondary_signal_tasks). The War Room view ... exclusively reads."*

**Regression tests (Fix D):** 4 tests, ALL PASS
- Source-contract (2): page `unified_daily_setup` no longer contains autosave fragments (`_TS_save`, `_autosave_signal_id`, `autosave main signal failed`); `_market_save_ok` still derived for hero-card PENDING-sync.
- Behavioral (2): GET page-view with an autosave-worthy SENSEX payload (conf 65/70, BULLISH/CE, premium 45.5, past DTE-3 or conf-55 smoke) creates **no** TradeSignal row — on first GET and on refresh.

---

## 3. COMPLETE TradeSignal WRITE-SITE INVENTORY

Browser-GET reachability of the canonical producer — verified by source scan:

| # | Site | Producer type | TREND/MAIN row? | Reachable by browser GET? | Notes |
|---|---|---|---|---|---|
| 1 | `accounts/signal_engine.py:1730` | CANONICAL | **YES** (TREND/MAIN) | **NO** (Celery `generate_trade_signals` only) | Only canonical site |
| 2 | `accounts/signal_engine.py:1678` | migrate/select_for_update | update-only | NO | OI/position reconciliation |
| 3 | `marketdata/views.py` SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS blocks | SUPPORTING source | **NO** (SCALP/…, MAIN only for NIGHTPLAN/HARMONICS with strategy_source != TREND) | **GATED** (market hours + AI quality gate) | Pre-existing secondary producers |
| 4 | `marketdata/secondary_signal_tasks.py` (`_gated_create`) | SUPPORTING source | NO (SCALP/…) | NO (Celery secondary task) | |

**Outcome:** The **only** browser-reachable TradeSignal-creating path (`unified_daily_setup` + `signal_state_api`) creates **no canonical TREND/MAIN trade** — the page is a pure consumer that renders engine output. CHECK 3 `VERIFIED`.

---

## 4. WAR ROOM CONSUMER VERIFICATION

- `signal_state_api` / `signal_state_api` (poll + hero) read from the `ds_mse` cache (live) → stale cache → DB-pending TREND/MAIN row. **Never creates.**
- `unified_daily_setup` renders the canonical signal + hero + conditions checklist from cache/DB. **Never creates TREND/MAIN.**
- Repeated page refresh cannot accumulate rows (behavioral tests confirm 0 rows after 2 GETs with autosave-worthy payloads).

---

## 5. HISTORICAL DATA IMMUTABILITY — VERIFIED (no change from this fix session)

- No `TradeSignal`, `BacktestRun`, `BacktestTrade`, `HistoricalOptionSnapshot` rows were written, edited, or deleted during the *implementation* of Fix C/Fix D or during this verification.
- Historical **TradeSignal id 935** (2026-09-15 SENSEX CE MEDIUM/65, id=935) — **outcome LOSS, resolved, ✓ intact and untouched** (verified in live DB shell; not modified by this fix set).
- Fix C changes *future* regime weight application only; no stored scores/history rewritten.
- CHECK 4 `VERIFIED`.

---

## 6. TEST COUNT — 8 (Not 9)

Previous report (§4.1) mentioned "8 tests" but the fix section said "9 tests" (5 Fix C + 2 Fix D source-contract + 2 Fix D behavioral + also listed "2 behavioural" = ambiguous). **Actual count verified collected directly via pytest `--collect-only`:**

- **8 tests total, 1 test class**
- **4 Fix C** unit tests (bullish/bearish/neutral/none-empty)
- **2 Fix D** source-contract tests (no-autosave fragment, `_market_save_ok` retained)
- **2 Fix D** behavioral tests (page GET creates no row — first request + wait-save)

All 8 PASS (11s). The report's "9" was an arithmetic miscount; **no test was added/removed to force the arithmetic** — the file itself is 8 tests. CHECK 6 resolved (tests unchanged).

---

## 7. PRE-EXISTING TEST FAILURE — PRE_EXISTING_STALE_TEST

**Test:** `tests/test_warroom_signal_ai_fixes.py::test_conf55_signal_is_actionable_in_poll`

**Investigation (minimal, offline):**
- Reproduced via `signal_state_api` with a monkeypatched engine returning `conf 55 / CE / BULLISH / grade D / premium 101.2 / vix 15.2 / pcr 0.85 / dte 3 / gift +0.2` + `_NullCache` + seeded `ds_mse` — exactly the test's path minus the pandas patches.
- Result: `has_signal=False`, `trade_action=BUY_CE`, 3/6 conditions met (`setup_gate = 3 < 4` → NOT actionable, grade D → grade-gate fail).

**Why it is stale (not a regression):**
- The test's setup-gate (4/6 conditions) is **pre-existing production semantics** (not modified by Fix C or Fix D). Fix C touches only historical regime weight; Fix D only removes an autosave block. Neither edits `_is_actionable_signal` / `_setup_gate`.
- Reverting Fix C and re-running the test **still failed** — proving the failure is independent of Fix C.
- The test's fixture (VIX 15.2 in the 15–18 no-man zone, pcr 0.85 == 0.85 boundary, grade D < C, 3/6 conditions) never satisfies the **actual** setup gate. The test is stale: it pins behavior for the confidence-to-actionable mapping **only**, not the later-added 4/6 setup gate + DB-gate enforcement (both pre-existing).

**Classification:** `PRE_EXISTING_STALE_TEST` — the test targets an earlier contract (conf-55 → actionable) and did not account for the (existing) setup gate at `signal_state_api`. It is the **only** full-suite failure; unrelated to Fix C/D; left as-is per scope. Resolving it is a follow-up (update fixture to conf/grade/pcr/VIX values that pass 4/6, or split the assertion) — **requires approval**, not part of this verification.

---

## 8. LIVE OBSERVATION — NO_PUT_OBSERVED

Market **open** (12:28 IST, session 2026-09-15). Read-only observation:
- `ds_mse:NIFTY` fresh cache absent at 12:28; `ds_mse_stale:NIFTY` **present** → hero served stale-cache path, gated by DB.
- Canonical TREND/MAIN rows from today (canonical Celery path — NOT page-view): id 933 (NIFTY CE HIGH/65→LOSS), id 934 (SENSEX CE HIGH/75→LOSS), id 935 (SENSEX CE MEDIUM/65→LOSS). All **resolved LOSS** before lunch. DB row 935 intact (verified unchanged).
- Secondary-source rows today: HARMONICS CE (BANKNIFTY, PENDING) + SCALP CE (SENSEX, PENDING) — these are the **supporting** producers (gated), not canonical.
- **No PUT/PE natural signal observed** at observation time → recorded `NO_PUT_OBSERVED`. Not interpreted as a defect (observation was a snapshot, and market state at 12:28 had resolved/liquidated canonical rows with no fresh actionable PUT).

---

## 9. SAFETY VERIFICATION

| Check | Result |
|---|---|
| Fix C changes only historical-account regime weight application | ✅ VERIFIED |
| No CE/PE threshold change | ✅ (`+5 CE / −6 PE` untouched) |
| No confidence floor change | ✅ 62% floor, grade ≥ C/DTE gating untouched |
| No VIX, PCR, EMA20, DTE, GEX, FII flow changes | ✅ untouched |
| Risky autosave gate removal is confined to page-view | ✅ |
| No broker/AI call from this fix | ✅ `REAL_BROKER_CALLS=0`, `AI_CALLS=0` (git diff grep clean) |
| Directional safety: 1Y BEARISH now correctly *lowers* net (−5) | ✅ (unit test + direct call) |
| Historical stats/rows immutability | ✅ (see §5) |
| Celery beat producers unchanged | ✅ generate_trade_signals / secondary remain canonical |

---

## 10. GIT STATUS — nothing staged, nothing committed

- `git status --short`: modified `marketdata/master_signal_engine.py`, `marketdata/views.py`; new **untracked** `tests/test_signal_authority_fixes.py` (plus long-running WIP tree — untouched by this audit).
- **Nothing staged, nothing committed** this session; no branch ops; no destructive op.
- Submitted report files exist (TRADEASSIST_PRO_SIGNAL_AUTHORITY_AND_DIRECTION_FIX_2026-09-15.md + previous audit file), summary this report.
- `git diff --check` clean (no whitespace errors).
- Working tree is intentionally un-committed WIP (prior sessions, including the frontend/ deletion which is out of this fix's scope) — preserved as-is.

---

## 11. REMAINING FOLLOW-UP (approval required — not in this fix)

1. Stale `test_conf55_signal_is_actionable_in_poll` — re-baseline fixture to satisfory the real 4/6 setup gate, or split the stale assertion (see §7). **Out of current scope.**
2. (Risk noted, not acted on) supporting-source page-view blocks (SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN/HARMONICS) still create gated rows — by design and documented; no canonical TREND/MAIN is browser-created.

---

## Verdict

Fix C `VERIFIED`, Fix D `VERIFIED`. No unintended production behavior change, no historical data mutation, no new canonical producer. Only known full-suite failure is an unrelated, demonstrable pre-existing stale test, left untouched. Nothing staged, nothing committed, no action taken against the live market.

**Post-fix verification complete. STOP.**
