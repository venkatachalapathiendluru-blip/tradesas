# MBIE — Final Independent Acceptance Audit

**Date:** 2026-09-27
**Repository:** `/home/venkat/trade` (Django project `trading_assistant`, Python 3.10)
**Audit type:** Independent, read-only acceptance verification
**Method:** Source inspection + live runtime execution against the real database + safe test suite

---

## 1. Final Classification

# ❌ NOT READY

**MBIE is not ready for shadow deployment, and it is not ready for research use as a
decision-support system.**

The classification is driven by two independent, decisive findings:

1. **Three of the capability areas are non-functional at runtime.** `mbie/meta_labeling.py`
   and three of four `mbie/robustness.py` experiment functions raise exceptions on their
   own documented call signatures. These are not edge cases — they are the primary
   entry points, and they have **zero test coverage**.
2. **The entire research stack is unwired.** All nine research engines have **zero
   production importers**. No URL, view, Celery task, or beat entry invokes them. The
   LangGraph orchestration layer is likewise not reachable from any view or task. MBIE
   is currently a library exercised only by tests.

Neither finding is a "needs polish" item. The first means the meta-labeling and
robustness capabilities do not work at all; the second means nothing that *does* work
can reach a user.

A secondary but important finding: the previously reported remediation work **did not
regress anything** (the failing-test set is byte-identical to the pre-change baseline),
so the failures below are newly *discovered*, not newly *introduced*.

---

## 2. Verification Method and Evidence Standard

Every capability below was checked against **actual source and actual runtime
execution**, not against report prose. Specifically:

- Commands were run through `venv/bin/python manage.py shell` against the live SQLite
  database (no broker calls, no orders placed, no network).
- Claimed-working functions were **invoked**. Three of them raised exceptions.
- Corpus figures (member counts, pattern counts, dimension availability) were read back
  from real returns, not from the reports.
- Static checks were used only for reachability and side-effect surfaces
  (`grep` for importers, DB writes, broker imports).

**Reports were treated as claims to be tested, not evidence.** This mattered:
`MBIE_COMPLETE_VERIFICATION_REPORT.md` asserts 94% completion on the basis of
compilation and import checks. Every one of the nine modules it lists as "complete"
does import cleanly — and three of them still crash when called.

---

## 3. Capability Matrix (30 items)

Status key: **PASS** = verified working · **PARTIAL** = works but materially incomplete
· **FAIL** = does not work · **N/A** = not applicable.

| # | Capability | Status | Evidence |
|---|---|---|---|
| 1 | Historical data usable | **PASS** | 46,427 `MarketRecord`; 3,690 dates 2011-09-12→2026-09-25; 207,628 `OrderFlowBar`; 5,813 `HistoricalMarketState`; indices NIFTY/SENSEX/BANKNIFTY |
| 2 | Day reconstruction works | **PASS** | `reconstruct_day("NIFTY","2026-09-25")` → 31 bars, 21 events, 11 phases, full `summary` |
| 3 | Events are timestamped | **PASS** | 21/21 events carry `timestamp`; strictly monotonic; e.g. `2026-09-25T09:15:00+05:30` |
| 4 | Data gaps reported honestly | **PASS** | Emits `PARTIAL_DAY`, `VWAP_SYNTHETIC`, `NO_VOLUME_PROFILE` with explanations rather than fabricating |
| 5 | P4 event + market-path reconstruction | **PASS** | `reconstruct_day_p4` → 23 events (adds `DOWN_MOVE`, `MOMENTUM_FAILURE`), 2 paths with `sequence`/`label`/`started_at`/`ended_at` |
| 6 | Similarity returns scored matches | **PASS** | 3,761 samples scored; top match `2026-08-10 11:40` score **0.9018** |
| 7 | Similarity is evidence-only, not a directive | **PASS** | `evidence_only: True`; note: *"Similarity is evidence only; this result is never a BUY/SELL directive"* |
| 8 | Outcomes are measurable | **PARTIAL** | Correct leak-free prior-close VIX (12.29), full anchor lineage (strike/sigma/T). **But all 130 decisions (26 × 5 horizons) resolve `TIMEOUT`** — ±35%/−25% thresholds are unreachable in a 0.38% range day. Labels are computed correctly but carry **zero discriminative signal** |
| 9 | Patterns discovered | **PASS** | 304 corpus → 208 train-clustered / 96 OOS-scored; 6 patterns, all `SOLID` tier, 8/8 dimensions contributing, 0 dropped |
| 10 | Regime compatibility | **PASS** | `REGIME_SCORE` maps all 8 canonical labels + 4 legacy; pattern shows `{"NEUTRAL":0.597,"RANGE_BOUND":0.388,"BULLISH":0.015}` |
| 11 | Train-only fitting / chronological OOS | **PASS** | Train `09-21..09-23`, OOS `09-24..09-25`; `impute_values_train_only`; OOS block states *"never influenced pattern shape"* |
| 12 | Co-assignment stability reported | **PASS** | `stability: 0.3332` (deterministic, below the 0.7 usability bar — honestly reported) |
| 13 | Time-of-day distribution | **PASS** | `{"AFTERNOON":0.537,"CLOSE":0.463}` |
| 14 | Pattern decay tracked | **PASS** | `decay_status: STABLE`, recent vs whole win rate + divergence |
| 15 | **Meta-labeling works without replacing signals** | **FAIL** | `evaluate_signal()` raises `NameError: outcome_table_for_day is not defined` (`meta_labeling.py:270`; never imported — line 72 imports only `HORIZONS, outcome_summary`). A **second** blocker at `:288-293` shadows `d` in a comprehension → `AttributeError: 'str' object has no attribute 'get'`. Both hit the main path. **No test calls this function** |
| 16 | Walk-forward / purge / embargo validation | **PASS** | Chronological split verified disjoint; `purge_overlapping` now correctly sums `Counter` across splits (verified it actually removes a shared day); embargo default now 1 day, legacy `embargo_minutes` documented as day-semantics |
| 17 | **Robustness testing** | **FAIL** | All four corpus-driven experiments crash: `transaction_cost_sensitivity` → `ValueError: could not convert string to float: '5m'`; `slippage_sensitivity` → same; `regime_variation` → same; `time_period_variation` → `TypeError`. Root cause: `robustness.py:126,174,211` call `outcome_table_for_day(index, days[0], option_type, horizons, interval)` — positional args shifted, so `bars` receives the string `"CE"`. **Zero tests cover these** |
| 18 | Monitoring (expectancy, drift, decay, chain) | **PARTIAL** | Drift/decay/freshness/exec-diff/error-recorder all work. **But** `compute_expectancy_from_outcomes` mispairs labels to returns: `classes` appends per outcome while `returns` appends only when `return_pct` is present (`monitoring.py:270-272`). One missing `return_pct` shifts every subsequent pairing — verified: a 4-outcome set returns `2.0`, a value corresponding to no correct pairing. Also `check_pattern_decay` returns `detail: ""` |
| 19 | Shadow mode | **FAIL** | No shadow task, no beat entry, no shadow consumer path. The only occurrences of "shadow" in `mbie/` are prose in docstrings/comments plus the `check_execution_difference` helper, which nothing calls. **There is no shadow mode to accept** |
| 20 | Final test set untouched | **FAIL** | 9 tracked test files modified (**+1,478 / −57** lines), `tests/__init__.py` **deleted**, and 23 new untracked test files added. The suite is heavily rewritten, not untouched |
| 21 | No lookahead leakage | **PASS** | VIX defaults to prior close; `VIX_MODE_SAME_DAY_CLOSE` is opt-in and self-documented as future information; features at T, outcomes strictly after T; train-only imputation and chronological OOS verified at runtime |
| 22 | **Costs / slippage** | **FAIL** | Both functions are acknowledged stubs. The source states verbatim: *"In a full implementation, we would recompute pattern discovery with txn costs embedded in outcome logic. Here we record the perturbation and note the sensitivity qualitatively."* Each result hardcodes `"pattern_count": K_DEFAULT` — a **constant, not a measurement** — and emits a static qualitative `interpretation` string. No cost is ever applied to any outcome |
| 23 | LLM cannot invent numerical truth | **PARTIAL** | Architecture is sound: the `reason` node forbids order/risk actions in the prompt, and **no research engine imports any broker/order module**. But `response_validation` (`graph.py:862-940`) only type-checks and enum-checks the response (`confidence`, `setup_status`). It performs **no grounding check** — an LLM could emit "win rate 87%" inside a `historical_context` string and pass validation. Prohibition is prompt-text, not code-enforced |
| 24 | Read-only / no execution authority | **PASS** | No DB writes in any research engine (`.save()` hits are the separate `trade_memory` persistence layer plus one `validation.py:48` docstring example). No broker/order imports anywhere in `mbie/` |
| 25 | Performance acceptable | **PARTIAL** | `reconstruct_day` 1.2 s and P8 discovery 9.5 s are fine. **`similar_states_to` takes 77 s** for 3,761 samples — too slow for any interactive or scheduled use, and it has no cache warm-up on a cold corpus |
| 26 | **Traps / failure events measurable** | **FAIL** | Model and service layer exist, but **no production writer**. `get_or_create_trap_episode` / `build_trap_episode_from_signal` are called *only* from tests. Concretely: DB holds **6 `TrapSignal` rows and 0 `TrapEpisode` rows** — the pipeline has never run. The only production reference is the *reader* at `graph.py:342`. `BEHAVIORAL_EVENT_TYPES` / `P4_FAILURE_EVENT_TYPES` are frozensets with no producers |
| 27 | Liquidity / VWAP / profile / volume | **PARTIAL** | VWAP ✓ (synthetic-flagged, honest). Volume ✓ but **only as option-chain tape volume**, never index volume — `MarketRecord` 5 m volume is **0 on all 11,409 rows**; source documents this explicitly. Liquidity is only a binary `liquidity_sweep_seen` flag (weight 0.5) — no depth or spread. **Volume profile is impossible**: `NO_VOLUME_PROFILE` gap is emitted and `volume_z` is a missing dimension |
| 28 | Deterministic reproducibility | **PASS** | Two identical `discover_patterns` runs produced **byte-identical** JSON (9,044 chars); identical pattern IDs; no RNG (farthest-point seeding) |
| 29 | Trading-safety boundary intact | **PARTIAL** | MBIE itself cannot reach execution (pass). But the audit re-confirms the unremediated live-trading gaps from the independent crosscheck: `api_fund_execute` lacks idempotency/margin/risk gating and can bypass `live_readiness`; `average_position` has no quote/risk gate; `position_reconciler` omits zero-row positions, producing phantom opens. These are outside MBIE but sit in the same process |
| 30 | Verifiable live-broker behaviour | **FAIL (not verifiable)** | `tests/test_upstox_ws_v3_tick_path.py` cannot be collected — `upstox_client` is not installed. Safety claims rest on static reading and mocks only; no live order path was or could be exercised |

**Tally: 14 PASS · 8 PARTIAL · 8 FAIL**

---

## 4. The Three Runtime Defects (highest-priority)

These are the findings that most directly contradict the prior reports, and all three
share one root cause: **the test suite imports these modules but never calls these
functions.**

### 4.1 `mbie/meta_labeling.py` — completely non-functional

```
NameError: name 'outcome_table_for_day' is not defined
```

`meta_labeling.py:72` imports only `HORIZONS, outcome_summary` from `.outcome`.
`outcome_table_for_day` is called at `:270` but never imported.

Independently, `:288-293` shadows the comprehension variable:

```python
valid_members = [
    d for d in decisions
    if all(_feature_vector(d.get("decision_features") or {}).get(d) is not None
           for d in ["session_minute", "regime_score", ...])
]
```

The inner `for d in [...]` rebinds `d` to a **string** inside the generator scope, so
`d.get("decision_features")` is called on a `str`. Confirmed:
`AttributeError: 'str' object has no attribute 'get'`.

The only test touching this module asserts the constants `DECISION_CHOICES` /
`DECISION_VALUES` — it never invokes `evaluate_signal()`.

### 4.2 `mbie/robustness.py` — positional-argument corruption

`robustness.py:126, 174, 211` all call:

```python
corpus = outcome_table_for_day(index, days[0], option_type, horizons, interval)
```

The real signature is `outcome_table_for_day(index, day, bars, option_type, vix, dte,
horizons, ...)`. So `bars` receives `"CE"`, `option_type` receives the horizons tuple,
and `horizons` receives `"5m"`. Every one of these experiments raises.

`grep` confirms **no test anywhere** references `transaction_cost_sensitivity`,
`slippage_sensitivity`, `regime_variation`, or `time_period_variation`.

### 4.3 `mbie/monitoring.py` — silent expectancy mispairing

`monitoring.py:270-272` builds `classes` and `returns` in separate loops with different
inclusion conditions, then `zip`s them. Any outcome lacking `return_pct` shifts every
later label→return pairing. The function returns a confident, plausible-looking float
with no indication that the input was malformed. Demonstrated: 4 outcomes where the
second has no `return_pct` → returns `2.0`, matching no correct pairing.

---

## 5. Reachability: The Stack Is Not Wired

```
mbie/reconstruction.py  -> 0 production importers
mbie/p4_event_path.py   -> 0 production importers
mbie/similarity.py      -> 0 production importers
mbie/patterns.py        -> 0 production importers
mbie/outcome.py         -> 0 production importers
mbie/meta_labeling.py   -> 0 production importers
mbie/monitoring.py      -> 0 production importers
mbie/robustness.py      -> 0 production importers
mbie/validation.py      -> 0 production importers
```

The only `mbie` symbols imported by production code are `trade_memory.*`, `schemas`,
`pcr`, `models`, `ai`, `services`, and `realtime_ai.storage` — none of which are the
research engines. Additionally, `run_langgraph_orchestration` /
`create_langgraph_orchestration_graph` appear **only** inside `mbie/` and `tests/`:
the LangGraph layer is not mounted on any URL or task either.

Consequence: capabilities 2–18 can be true simultaneously with the product shipping
zero of them to a user. Capability 19 (shadow mode) fails as a direct consequence.

---

## 6. Test Suite Results

Command (safe; excludes the one uncollectable file):

```
venv/bin/python -m pytest tests/ -q --no-header -p no:cacheprovider \
  --ignore=tests/test_upstox_ws_v3_tick_path.py
```

| Metric | Result |
|---|---|
| Passed | **2085** |
| Failed | **30** |
| Warnings | 207 |
| Duration | 398 s |
| Collected | 2115 |

**Regression status: clean.** The 30 failures are **exactly** the pre-existing baseline
set (`/tmp/baseline_failures.txt`) — verified by set comparison, both directions empty.
No new failures. No previously-failing test was fixed. The MBIE work introduced **zero
regressions**, and the +59 passing tests versus baseline come from the new remediation
suites.

Failures by file:

| Count | File |
|---|---|
| 18 | `tests/test_p0_phase2_safety.py` |
| 4 | `tests/test_security_phase0.py` |
| 3 | `tests/test_ws_trigger_execute_fix.py` |
| 2 | `tests/test_optionchain_producer_watchdog.py` |
| 1 | `tests/test_live_ai_shadow.py` |
| 1 | `tests/test_signal_context.py` |
| 1 | `tests/test_storm_night_auth_final.py` |

MBIE-focused subset (`test_mbie_crosscheck_remediation`, `test_similarity`,
`test_outcome`, `test_day_reconstruction`, `test_event_path`,
`test_session_classification`, `test_traps_contract_identity`, plus `mbie/`): **152
passed, 0 failed**.

`autotrade/tests.py` is not collected by the default suite. Run explicitly it reports
7 pre-existing `LiveOrderLifecycleIdempotencyTests` failures caused by the pre-existing
dirty worktree, not by this audit.

---

## 7. What Is Genuinely Solid

To be fair to the prior work, the following are real, verified strengths:

- **Reconstruction integrity.** Events are correctly timestamped and monotonic; phases
  are properly typed; synthetic data is explicitly flagged rather than passed off as
  real; the zero-volume limitation is documented at the point of use instead of hidden.
- **Leak control is real.** Prior-close VIX by default, opt-in same-day mode clearly
  labelled as future information, train-only imputation, strictly chronological OOS
  separation, and outcomes computed strictly after each decision timestamp.
- **Honest reporting.** When a dimension is unavailable the system drops it, weights it
  0, and emits a `data_gaps` entry — rather than defaulting to zero and inflating
  confidence. `stability: 0.3332` and a 7.46% win rate are reported as-is.
- **Determinism.** Byte-identical repeat output with no RNG.
- **Read-only boundary.** No research engine writes to the database or can reach broker
  or order code.
- **Zero regressions.** The remediation phase genuinely did not break anything.

The engineering quality of the *analysis* is good. The failures are in wiring,
completeness, and test depth — not in the core statistics.

---

## 8. Blocking Issues (must fix before any acceptance)

1. **Add the missing import and fix the shadowed variable in `mbie/meta_labeling.py`.**
   Then write a test that actually calls `evaluate_signal()`.
2. **Fix the positional-argument calls at `mbie/robustness.py:126, 174, 211`** and add
   tests for all four experiment functions.
3. **Fix the label/return zip in `compute_expectancy_from_outcomes`** by pairing labels
   and returns in a single pass, and reject or explicitly report rows missing
   `return_pct`.
4. **Implement costs/slippage for real**, or relabel these functions as
   `NOT_IMPLEMENTED`. Hardcoding `pattern_count: K_DEFAULT` as a "result" is worse than
   an honest stub.
5. **Wire the stack to something observable**, or state plainly that MBIE is a research
   library. Add at minimum a management command or Celery task that runs P6→P8 and
   persists results read-only.
6. **Decide the trap-episode question.** Either add the production writer that converts
   `TrapSignal` → `TrapEpisode`, or remove the reader at `graph.py:342`. Currently 6
   signals sit unconverted and the feature is inert.
7. **Establish what "shadow mode" means** and implement it, or delete the claim.
8. **Add grounding validation to `response_validation`** — reject or flag numeric claims
   in LLM output that do not trace to the evidence package.

## 9. Non-Blocking Issues

- `similar_states_to` at 77 s is too slow; needs snapshot caching.
- `check_pattern_decay` returns an empty `detail` string.
- Similarity top-5 are five consecutive bars from a single day (`2026-08-10`,
  11:40–11:55) — no cross-day diversity constraint on results.
- `graph.py:297`: `str(getattr(options, "expiry", "")) or None` returns the literal
  string `"None"` when `expiry` is present-but-`None`. Cosmetic, low severity.
- Install `upstox_client` (or formally drop the test) to restore collection coverage.
- 5m index volume is zero across all 11,409 rows; if index volume is wanted, the
  collector must be fixed. Option-chain tape volume is not a substitute and is
  correctly not presented as one.
- 30 pre-existing test failures should be triaged; they concentrate in
  `test_p0_phase2_safety.py`, which is trading-safety relevant.

---

## 10. Reports Reviewed

| Report | Treatment |
|---|---|
| `AUDIT_REPORT.md` | Read; baseline context |
| `MBIE_COMPLETE_VERIFICATION_REPORT.md` | Read; **claims overstated** — its "complete" modules import cleanly yet three crash when called |
| `MBIE_INDEPENDENT_CROSSCHECK_REPORT.md` | Read; its critical findings were accurate and are confirmed here |
| `MBIE_CROSSCHECK_REMEDIATION_REPORT.md` | Read; **does not account for the three runtime defects in §4**, which its 32-test suite could not have caught |

---

## 11. Conditions for Reclassification

To move to **READY FOR SHADOW**, all of the following must hold:

1. The three runtime defects in §4 are fixed **and covered by tests that call the
   functions**.
2. Costs/slippage either operate on real outcomes or are explicitly marked unimplemented.
3. The research pipeline is reachable from a task or command, with results persisted and
   inspectable.
4. A real shadow mode exists and runs, with no path to order placement.
5. Trap episodes are produced by a production writer, or the reader is removed.
6. LLM output is grounding-checked against the evidence package.
7. `similarity` runtime is brought to an interactive budget (target < 10 s).

Note that reaching READY FOR SHADOW does **not** make MBIE production-ready, and would
not address the unremediated live-trading gaps in §3 item 29.

---

## 12. Audit Integrity Statement

- **No source file, test, or configuration was modified.** The only file written is this
  report. All scratch scripts were created under `/tmp/opencode/audit/`.
- **No broker API was called and no order was placed.** Upstox and Angel One code paths
  were read statically only.
- No commit, reset, revert, or cleanup was performed. The pre-existing dirty worktree
  (9 modified test files, 23 untracked test files, deleted `tests/__init__.py`) was
  documented as-found and left untouched.
- All runtime figures in this report are read back from real execution; no figure was
  copied from any prior report.
