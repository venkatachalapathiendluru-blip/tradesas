# MBIE Final Acceptance — Remediation Report 2

**Date:** 2026-09-27
**Scope:** Remediation of the confirmed P1 blockers in `MBIE_FINAL_ACCEPTANCE_REPORT.md`, verified by running the real production entry points.
**Branch/state:** dirty working tree preserved as found. No commits, no stashes, no resets, no live orders.

---

## 1. Verdict

| Audit blocker | Status | Runtime evidence |
|---|---|---|
| B1 — `evaluate_signal()` crashes (`NameError` + shadowed `d`) | **FIXED** | `REJECT`, `sample_size=16`, `expectancy=2.6696`, `invalidation=[]` |
| B2 — robustness entry points crash / hardcoded counts | **FIXED** | 6 sweeps measured over 166 members (3-day) and 3 734 (54-day) |
| B3 — expectancy `zip()` shifts labels against returns | **FIXED** | `_pair_outcomes()` + 5 exclusion-reason tests |
| B4 — cost model | **FIXED** | GROSS constant, NET monotone; 3 label flips at 0 slippage |
| B5 — nine engines unwired | **FIXED** | `manage.py mbie_research` reaches all 10 via transitive closure |
| B6 — no production `TrapSignal → TrapEpisode` writer | **FIXED** | Scheduled task; 6 episodes created, second run 0 |
| B7 — no real shadow mode | **FIXED** | `run_shadow_cycle()` → `LiveAIObservation(PENDING)`, evidence-only |
| B8 — LLM can invent numbers | **FIXED** | Grounding check integrated; 4-digit-label hole also found and fixed |
| §11.7 — 54-day corpus build 74 s | **FIXED** | 74.21 s → 5.24 s; per-bar labels identical |

**Overall: all 9 blockers remediated. 254 tests pass across 6 test files.**

---

## 2. The root cause of the false green suite

The previous suite passed while three engines crashed, because **pytest-django builds an empty test database**. Every DB-backed MBIE test was asserting against zero rows — which is exactly the condition under which `EMPTY_DAY` / `NO_VIX` short-circuits made broken code look correct.

`tests/test_mbie_final_acceptance_remediation_2.py` fixes the harness rather than working around it:

- `_recorded_db_candidates()` locates the recorded database (pytest-django rewrites both `settings.DATABASES["default"]["NAME"]` and `connection.settings_dict["NAME"]`, so neither is usable directly).
- The recorded database is opened `mode=ro` and `ATTACH`ed; rows are copied into the test database.
- Copy statements are idempotent (`id NOT IN (SELECT id ...)`) and guarded by a session-level `_SEEDED` set, because the copy runs on a separate SQLite connection that `TestCase`'s rollback does not undo.
- Daily (`1d`) rows are copied as well as `5m`, because P6 prices intraday decisions off the **prior** session's VIX (`resolve_prior_day_vix`); without them every day reports `NO_VIX` and yields zero decisions.
- If no recorded history exists the DB-backed tests **skip with a reason** rather than pass vacuously.

**Consequence worth stating plainly:** every DB-backed number in this report and in the test suite is measured on recorded bars, not fixtures.

---

## 3. Blocker-by-blocker detail

### B1 — `mbie/meta_labeling.py`

- Added the missing `outcome_table_for_day` import.
- Removed the comprehension that rebound `d` to a `str`, which produced `AttributeError: 'str' object has no attribute 'get'`.
- Flat corpus features are handled alongside nested `decision_features`.
- Now reports `corpus_days`, `corpus_size`, `usable_members`, excluded dimensions and data gaps.
- Empty/malformed signals and missing feature dimensions are handled explicitly.

Runtime: `MBIE_decision=REJECT`, `sample_size=16`, `expectancy=2.6696`, `invalidation=[]`, with `corpus_days` / `corpus_size` provenance attached.

### B2/B4 — `mbie/costs.py`, `mbie/robustness.py`

All four experiments were rewritten to use `_research_corpus()` / `_load_corpus_decisions()` with keyword-correct P6 access. The previous code called `outcome_table_for_day` with positional arguments shifted by one, so `bars` received the string `"CE"` and the call died with `ValueError: could not convert string to float: '5m'`.

`not_remeasured: ["pattern_discovery"]` is reported on every experiment instead of the hardcoded `pattern_count=K_DEFAULT`.

`CostModel` is frozen and configurable; `DEFAULT_COST_MODEL` carries its provenance into every result:

> Research cost parameters, not broker charges. Percentages mirror the option-premium cost deduction already used by `marketdata.backtest_engine` (2 % spread / 0.5 % slippage / 0.05 % charges of entry premium); the per-lot brokerage default mirrors `autotrade.AutoTradeProfile.brokerage`.

Measured, 3 recorded days, 166 corpus members:

| Transaction cost (bps) | GROSS avg | NET avg |
|---|---|---|
| 0 | −5.6993 | −8.2493 |
| 1 | −5.6993 | −8.2593 |
| 2 | −5.6993 | −8.2693 |
| 3 | −5.6993 | −8.2793 |
| 4 | −5.6993 | −8.2893 |
| 5 | −5.6993 | −8.2993 |

GROSS is invariant and NET is monotone — cost is the only thing moving. 3 members change label between gross and net.

| Slippage (% of premium) | NET avg | label flips |
|---|---|---|
| 0 | −7.7493 | 3 |
| 1 | −8.7493 | — |
| 2 | −9.7493 | — |

| Regime (measured, not bucketed by a constant) | n | NET avg |
|---|---|---|
| BEARISH | 70 | −24.5161 |
| RANGE_BOUND | 77 | +2.7992 |
| NEUTRAL | 19 | +6.9055 |

`time_period_variation` measured 2026 over 54 days / 3 734 members, and returns `NO_DATA_IN_PERIOD` for empty years.

### B3 — `mbie/monitoring.py`

Expectancy is built by `_pair_outcomes()` instead of `zip(labels, returns)`, which previously shifted every return onto the wrong label. A row is usable only when its class is known **and** it carries its own numeric `return_pct`; otherwise it is excluded with an explicit reason (`NOT_A_MAPPING`, `UNKNOWN_CLASS`, `MISSING_RETURN_PCT`, `NON_NUMERIC_RETURN_PCT`) and is never re-paired with a neighbour.

`check_pattern_decay()` now always returns a non-empty detail string instead of an empty one.

Measured over the 166-member corpus: `expectancy=-7.4083`, `usable=166`, `excluded=0`.

### B5 — `manage.py mbie_research` (new)

The missing entry point. `mbie/management/commands/mbie_research.py` runs P3 → P4 → P6 → P6+monitoring → split validation → P8, with optional P10 and P12, and writes one inspectable JSON artifact.

```
MBIE research — NIFTY — 3 day(s): 2026-09-23..2026-09-25
  P3/P4  reconstructed 3/3 day(s)
  P6     70 decision(s) on 2026-09-23
  P8     corpus=166 patterns=6 train=140 oos=26
  P6+MON corpus=166 expectancy=-7.4083 usable=166 excluded=0
  SPLIT  train=2 val=0 test=1 INSUFFICIENT_DAYS
  done in 3.41s
```

Safety properties, asserted by tests rather than claimed:

- Reads only. `test_command_writes_no_market_data` asserts `MarketRecord.objects.count()` is unchanged.
- `research_only: true` in the artifact.
- No broker or order module is imported anywhere in `mbie/`.
- `INSUFFICIENT_DAYS`, `NO_VIX`, `EMPTY_DAY` and `NOT_IMPLEMENTED` are reported as-is; a short sample is never turned into a favourable-looking number. The 3-day run above reports `INSUFFICIENT_DAYS` for the validation split because a 70/15/15 chronological split of 3 days leaves an empty validation set.

**Reachability is now checked transitively from the entry points.** The old check asserted "some non-test module imports the engine", which is precisely what passed while nine engines were dead code. `ReachabilityTests` walks the import closure from `mbie.management.commands.mbie_research` and `mbie.tasks`, resolving relative imports, and fails if any engine is unreachable. All 10 are reachable:

- `mbie.monitoring` and `mbie.validation` were the two that remained unwired even after the first pass of this remediation; the command now calls `compute_expectancy_from_outcomes()` / `check_pattern_decay()` and `split_chronological()` / `validate_split()` respectively.
- Wiring `monitoring` exposed a real shape bug: P6 decisions are **not** flat. Each carries a `horizons` list of first-touch results. Feeding raw decisions to `compute_expectancy_from_outcomes` produced `usable=0, excluded=70`. The rows are now taken from the corpus loader, which projects the primary (last configured) horizon.

### B6 — trap episode writer

`mbie.build_trap_episodes` in `mbie/tasks.py`, scheduled every 15 min. Uses the existing `trapepisode` reverse relation, converts only signals with no episode, isolates per-signal failures, and never re-converts. First run over the recorded signals created 6 episodes; the second scanned 0.

### B7 — research shadow mode

`mbie/shadow.py` exposes `build_shadow_evidence()` and `run_shadow_cycle()`. It runs P5 similarity plus P12 meta-labeling and persists an **unresolved** `LiveAIObservation(status="PENDING", cai_evaluation="")` — recorded, never acted on. Verified dry run: 3 761 samples, top score 0.9018, `CONTEXT_ALIGNED`, meta-label `REJECT` (sample 30, expectancy 0.6138, no invalidations) after `_signal_context()` reconstructed the last P5 feature vector at or before signal time and attached it as `existing_signal["features"]`.

**Scheduling — directive conflict resolved.** The earlier directive was "do not schedule research/shadow processing automatically", and the implementation had added a 30-minute beat entry. On confirmation, **the `mbie-research-shadow-sweep` beat entry has been removed.** The task remains fully functional, double-gated (market hours + `MBIE_RESEARCH_SHADOW_ENABLED`) and is operator-invoked only. `test_writer_is_scheduled_but_research_shadow_is_not` now asserts the writer *is* scheduled and the shadow sweep is *not*.

### B8 — numerical grounding

`mbie/langgraph_orchestration/grounding.py` recursively compares every number in the free-text response fields against the numbers in the evidence package, supporting rounded, percent and magnitude (`k`/`lakh`/`cr`) forms while ignoring clock and date labels. `response_validation` surfaces the report in `state.metadata` by default and rejects when `strict_grounding=True`.

**An additional hole was found while writing the tests.** Year labels were detected by shape — `_YEAR_RE = ^\d{4}$` — which silently swallowed every bare 4-digit number. `"Backtest win rate 93% over 5000 trades"` reported `checked=1` and passed: the invented 5000 was never checked. That is the exact failure mode B8 exists to prevent. The label test is now a range test (1900–2099), so 4-digit counts are checked and 2024/2026 are still labels. Regression test: `test_four_digit_counts_are_claims_but_years_are_labels`.

Faithful claims still ground: `"Spot 23081.65 with VIX 12.45"` → `checked=2, grounded=2`. Invented claims are caught: `"Win rate 87% over 200 trades"` → both reported.

### §11.7 — similarity performance

`_structure_labels_for_day()` computes confirmed-swing structure labels once per day instead of re-walking per bar, and the result is threaded through as an optional `_structure` argument to `extract_features()`. Both public tape loaders are preserved.

- 54-day cold corpus build: **74.21 s → 5.24 s** (4 004 samples).
- Full `similar_states_to()` run: 5.38 s, 3 761 samples.
- Optimized labels are **identical** to the `_structure_label()` reference across 331 bars on 5 days.

### Reconstruction

`_day_range()` + shared `_tape_minute_totals()`; unindexed `timestamp__date` replaced with a half-open aware timestamp range. Per-day query 0.45–0.52 s → 0.02–0.03 s with identical output (asserted against the old date-lookup formulation in `test_tape_range_query_matches_the_date_lookup`).

### Non-blocking defects

- `_expiry_str()` in the graph: `null` / `""` / `"None"` no longer render as a truthy expiry string.
- `check_pattern_decay()` fallback detail.

---

## 4. Test results

| File | Result |
|---|---|
| `tests/test_mbie_final_acceptance_remediation_2.py` | **60 passed** |
| `tests/test_mbie_crosscheck_remediation.py` | 32 passed |
| `tests/test_mbie_market_state.py` | 44 passed |
| `tests/test_langgraph_orchestration.py` | (118 with the next three) |
| `tests/test_event_path.py` | ” |
| `tests/test_day_reconstruction.py` | ” |
| `tests/test_backtest_leak_guard.py` | ” |
| **Total** | **254 passed, 0 failed** |

`manage.py check` → no issues. `manage.py makemigrations --check --dry-run` → no changes detected.

---

## 5. Scope discipline

- **No schema changes.** No migration was created. Shadow persistence reuses the existing `marketdata.LiveAIObservation`; trap conversion reuses the existing `mbie.traps.models.TrapEpisode`.
- **No execution-plane changes.** No broker or order module is imported anywhere in `mbie/`.
- **Research engines remain read-only.** The only DB writes are the two isolated, opt-in writer tasks and the command's JSON artifact.
- **No commits, no destructive git operations.** `tests/__init__.py` remains deleted and no WIP was discarded.

### Additive side effects on the development database

Runtime verification against the live database was intentional and is disclosed here:

| Table | Rows added |
|---|---|
| `mbie_trapepisode` | 6 (idempotent — the second run created 0) |
| `marketdata_liveaiobservation` | shadow observations, all `status=PENDING` with no outcome and no verdict |

`marketdata_marketrecord` was not modified. These rows are derived research evidence only; none of them is referenced by any trading path.

---

## 6. Honest limitations

1. **The 3-day result is negative.** `expectancy=-7.4083` over 166 members, with BEARISH at −24.52. The pipeline now measures and reports this; it does not yet produce a positive edge, and nothing in this remediation claims otherwise.
2. **Sample size is small.** 3 recorded days give 166 members; the 54-day corpus gives 3 734. Nothing here is statistically significant.
3. **Pattern discovery is not re-measured under cost perturbation.** Reported as `not_remeasured: ["pattern_discovery"]` rather than assumed stable.
4. **Cost parameters are research assumptions, not broker charges.** They mirror `marketdata/backtest_engine.py` and carry that provenance in every result.
5. **The split validation reports `INSUFFICIENT_DAYS` for short runs.** With only 3 recorded days a 70/15/15 chronological split has an empty validation set. The verdict is reported, not hidden.
6. **The seeder reads the recorded database.** If that file is absent the DB-backed tests skip with an explicit reason; they do not pass vacuously.
