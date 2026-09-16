# MBIE Data-Quality & Provenance Audit — Final Report

**Date:** 2026-09-10
**Phase:** MBIE Task 8 — Audit & harden the `MarketState` data-quality/provenance layer
**Verdict:** ✅ **SAFE_TO_PROCEED**
**Baseline (unchanged):** `994 passed, 6 failed` → **`996 passed, 6 failed`** (the 6 failures are the identical pre-existing, date-pinned ones; 2 new regression tests added)

---

## 1. Scope & guardrails

This task audited whether every `FieldMeta` in a `MarketState` snapshot accurately describes its
**value, source, observation time, freshness (fresh/stale/historical/unavailable), synthetic
status, and trustworthiness**. **No** new indicators, rules, scores, thresholds, ML/AI/similarity
logic, or new freshness thresholds were introduced. The audit is read-only with one smallest-safe
fix (documented below). It **preserves** Task 6 (canonical PCR) and Task 7 (canonical
expiry/DTE) — nothing those tasks established was undone.

---

## 2. Field / provenance inventory (per domain)

Every domain field is a `FieldMeta` envelope `{value, source, observed_at, freshness, is_synthetic, detail}`.
`DataQuality.overall_freshness` + `domains{}` summarize freshness per domain. Source strings are static
module-path labels; `observed_at` is the cache `ts` string or the snapshot instant.

| Domain | Field source(s) | Freshness semantics | Synthetic? |
|---|---|---|---|
| **identity** | `execution_engine.session_phase` | FRESH if phase present, else MISSING | no |
| **price** | `optionchain.data_cache` (ltp/chg/hi/lo), `ATRIndicator` (atr) | **`_freshness_from_age(_dc_get_age)`** (price); atr = HISTORICAL | no |
| **market_structure** | `services.market_structure_engine`, `services.swing_detector.*` | FRESH (computed) | no |
| **vwap_profile** | `traps.intraday_data`, `services.volume_profile_engine` | FRESH (computed) | no |
| **options** | `optionchain.data_cache` (pcr, max_pain, walls, OI, atm, iv, expiry, chain_source, dte via `expiry_calendar`) | **`_freshness_from_age(_dc_get_age)`** (FIXED this task); dte derives from same | surfaced via `chain_source` anchor |
| **orderflow** | `traps.cvd_engine.*`, `traps.footprint` | FRESH (computed); `has_data`-gated | no |
| **traps** | `traps.models.TrapSignal` (ACTIVE), `big_move_scanner`, `smart_money` | FRESH (DB recent) | no |
| **institutional** | `marketdata.models.FiiDiiRecord` (fii/dii), cached signal (`institutional_score`) | **HISTORICAL** (FII/DII); score FRESH | no |
| **signal_context** | cached `data_cache["signal_unified"]`/`["signal"]`, `signal_guard.check_cache_health`, `OptionBuyerSafetyScore`, `master_signal_engine.market_stability_index` | FRESH (cached output) | no |

Freshness mapping (`mbie/state.py::_freshness_from_age`): `None` → MISSING; `<90s` → FRESH; `<300s` → STALE; else MISSING.

---

## 3. Findings

Each finding is classified **ESTABLISHED** (intended/tested), **FIXED** (corrected this task),
**PRESERVED** (documented established behaviour intentionally not changed), **UNKNOWN**, or
**BLOCKED_NEEDS_DECISION**. **No BLOCKED items were found.** Task-only = 1 FIXED + 2 PRESERVED.

### 3.1 FIXED — Options-domain freshness was hardcoded `FRESH` (**Task 5 report §12, limitation #1**)

- **Before:** `_build_options` set `freshness = FRESHNESS_FRESH` unconditionally, so all option-chain
  fields (pcr, max_pain, walls, OI, ATM, IV, expiry, chain_source, dte) reported **FRESH** regardless of
  how old the `data_cache` snapshot was.
- **Conflict:** The **price domain** reads the **same cache** and correctly transitions
  FRESH→STALE→MISSING via `_freshness_from_age(_dc_get_age)`. Two domains sourced from one cache
  disagreed on freshness — an internal inconsistency with a clear, established source of truth
  (the price-domain semantics). **Not a blocking conflict** because a source of truth exists and is
  already test-pinned.
- **Fix (smallest, mirrors `_build_price`):** `_build_options` now calls `_freshness_from_age(_dc_get_age(index))`.
  `dte` inherits this via `_build_dte`'s `freshness` argument.
- **Impact:** more accurate `options` + `dte` freshness; `DataQuality` domain/overall summary now
  reflects true cache age. No new threshold, source, or rule introduced.
- **Tests added (2):** `tests/test_mbie_market_state.py`:
  - `TestSnapshotIntegration::test_options_freshness_tracks_age` — options pcr transitions FRESH/STALE/MISSING at 30s/200s/∞.
  - `TestSnapshotIntegration::test_chain_source_surfaces_synthetic` — synthetic source surfaced via `chain_source`.
- **Local run:** `tests/test_mbie_market_state.py mbie/test_pcr.py tests/test_expiry_calendar.py` → **83 passed**.

### 3.2 PRESERVED — Synthetic-chain classification is anchored in `chain_source`, not per-field `is_synthetic`

- When Upstox and Angel One are both unavailable, `optionchain/_build_synthetic_chain` produces a
  **Black-Scholes-estimated** chain and `data_cache["source"]` is set to `"synthetic"` (data_cache.py:446).
- The serializer surfaces exactly this via `options.chain_source.value` (`"upstox"` / `"angelone"` /
  `"synthetic"`), per the Task 5 design decision (report §8): the serializer **preserves** the system's
  synthetic anchor and does **not** generate its own synthetic data. Per-field values from a synthetic
  chain are labelled `freshness=FRESH, is_synthetic=False`, but the `chain_source` anchor makes the
  provenance unambiguous.
- **Decision:** PRESERVED. Rewriting every synthetic options field to `_synthetic(...)` would change
  established, documented semantics across many fields and is beyond the smallest-safe remit.
- **Note:** MBIE's `DataQuality` is **report-only** — it is consumed only inside `mbie` and via
  `MarketState.summary()`. It is **not** wired into any execution/trade gate (the unrelated
  `BacktestRun.data_quality` field in `accounts/tasks.py`/`marketdata/views.py`/`publicapi/views.py` is a
  separate string e.g. `"yfinance+BS"`). So this provenance nuance has **zero** order-safety consequence today.

### 3.3 PRESERVED — `_domain_freshness` is *best-case* (`any fresh field ⇒ domain FRESH`), but named "worst"

- `_assess_quality::_domain_freshness` returns FRESH if **any** field in the domain is FRESH (priority
  FRESH > STALE > SYNTHETIC > HISTORICAL > MISSING). The docstring says "worst freshness", but the
  implemented + test-pinned behaviour is *best-case* per domain.
- This is deliberate, established, and asserted (e.g. `test_snapshot_deterministic`: empty traps → MISSING;
  price → FRESH). Changing it would alter established summary semantics and break tests → **PRESERVED**.
  Flagged as a documentation-nit (misleading docstring), not a defect.

### 3.4 ESTABLISHED — Missing-data semantics are consistent (missing ≠ 0)

- `_missing(...)` yields `value=None, freshness=MISSING`; `compute_pcr` (Task 6, PRESERVED) treats
  missing OI as `0.0` **only inside the established chain contract** — the serializer reports `options.pcr`
  provenance independently and `None` stays `None`. No missing-data-semantics conflict.

### 3.5 ESTABLISHED — Canonical PCR (Task 6) and canonical expiry/DTE (Task 7) fully wired (PRESERVED)

- **PCR provenance:** `mbie/pcr.compute_pcr` is the single canonical function, called from
  `optionchain/upstox.py:472`, `optionchain/angelone.py:403`, all three `optionchain/services.py` PCR
  sites (465/585/690), and the serializers. **Confirmed upstox.py WAS migrated** (not a gap; Task 6 complete).
- **Expiry/DTE provenance:** `marketdata/expiry_calendar` is the single source;
  `optionchain/services.py`, `optionchain/data_cache.py` (holiday set is the *same object*),
  `execution_engine._dte_from_expiry`, `night_engine`, `master_signal_engine`, `signal_orchestrator`,
  `zero_dte_views`, and `mbie.state._dc_dte`/`_build_dte` all delegate to it. `mbie._build_dte` stays
  `_missing` when the cached expiry is absent/unparseable (never fabricates a DTE — consistent with Task 7).
- **No undo:** none of Task 6/7 behaviour changed; the `901` weekdays/frequencies/holidays and PCR rounding
  are untouched.

### 3.6 PRESERVED / note — Index isolation

- `_normalize_index` restricts to `NIFTY/SENSEX/BANKNIFTY`. All DB readers filter by index:
  `ATRIndicator`, `TrapSignal`, `OptionBuyerSafetyScore`, MSE, CVD, VWAP, signal. `_get_cached_signal` /
  `_get_intraday_levels` / `_get_mse` all take `index`.
- `_get_fii_flow` intentionally returns the **latest** `FiiDiiRecord` regardless of index — FII/DII net is a
  **market-wide** figure (not per-index), so this is correct/established. DOCUMENTED, not a leak.

### 3.7 UNKNOWN → resolved to PRESERVED

- `observed_at` uses the cache `ts` string (`"HH:MM:SS"`), not the actual fetched epoch; the freshness
  bucket is authoritative. This is ESTABLISHED (source of truth = config). Documented; not changed.

---

## 4. Changes made this task

| File | Change |
|---|---|
| `mbie/state.py` | `_build_options` threads `_dc_get_age` → `_freshness_from_age` (mirrors `_build_price`); removed hardcoded `FRESH`. |
| `tests/test_mbie_market_state.py` | +2 regression tests (options-freshness-tracks-age; chain_source-surfaces-synthetic). |

**No migration, no `INSTALLED_APPS` change, no new indicator/rule/threshold, no broker call, no change to
Task 6/7 output.**

---

## 5. Test results

- Focused: `tests/test_mbie_market_state.py mbie/test_pcr.py tests/test_expiry_calendar.py` → **83 passed** (was 81).
- `manage.py check` → **no issues (0 silenced)**.
- Full suite `pytest tests/` → **996 passed, 6 failed** (baseline 994/6). The 6 failures are **identical,
  pre-existing, date-pinned** (2× `test_execution_guard` + 4× `test_phase2_schema`, all hard-coded to
  `2026-09-08` while running on real today `2026-09-10`). No new or changed failures.
- Safety/WIP: no `git reset/stash/checkout`, nothing staged, no commits (Task rules fully respected).

---

## 6. Final verdict

**SAFE_TO_PROCEED.**

One smallest-safe defect was fixed (options-domain freshness), the synthetic-chain and
best-case-domain-summary behaviours are documented-preserved, PCR/expiry canonical layers (Tasks 6/7)
are verified intact, missing-data and index-isolation semantics are consistent, and no
freshness/missing/synthetic/quality-semantics conflict with no source of truth was found. All
remaining items are ESTABLISHED/PRODUCED decisions, not blockers.