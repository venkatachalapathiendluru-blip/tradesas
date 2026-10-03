# MBIE — Final Independent Acceptance Audit 4

> Independent acceptance audit of the MBIE engine before the shadow
> (non-interference) phase. All evidence in this report was captured freshly in
> this session; prior audit reports (including Audit 3) were treated as claims
> to be verified, never as authority.
>
> Constraints honoured: no source file was modified, no test was modified, no
> commit/stage/reset/clean/checkout/stash was performed, no live-DB row was
> written, no broker API was called, Celery beat was untouched, and the *only*
> file created is this report. The research command was run exclusively with
> `--stdout-only` so no artifact files were written.

## 1. Verdict summary

**VERDICT: NOT READY FOR SHADOW**

The gate is blocked by exactly **one regression test**:

- `tests/test_outcome.py::test_day_table_over_seeded_trend` asserts
  `tab["data_gaps"] == []`, but the engine now **truthfully** reports a
  `NO_PRIOR_SESSION_CALENDAR` stale-VIX gap on that test's own fixture. The
  fixture seeds a prior-day (2026-06-30) 1d VIX row but **no prior 5m session**,
  so `prior_recorded_session()` correctly returns `None` and the engine reports
  the gap. This is the *intended* honest-staleness behaviour (the sibling test
  `test_missing_vix_is_honest_gap` passes and pins it), so the defect is a
  **stale test expectation, not a production defect**. The fix is test-only
  (update the expectation or seed a prior 5m session); no production source
  change is required.

Every other acceptance condition was verified PASS in this session — see the
matrix in Section 11, the full-suite matrix in Section 22, and the live-DB
after-snapshot in Section 23. Once the single stale test expectation is aligned
(added as a finding in Section 24), the engine can re-run the gate; no
re-audit of production behaviour is expected to be needed.

## 2. Baseline — git state

- Branch: `SD1`; HEAD: `dcc7858`.
- Working tree: 249 changed/untracked paths at audit start **and** at the end
  of the audit (Section 23 re-checks). All of these are pre-existing
  remediation/platform changes (untracked `mbie/`, modified app files). The
  audit itself added exactly one path: this report.
- No new migrations, no schema delta detected (Section 22).

## 3. Baseline — live database (read-only)

Captured before any test execution via `manage.py shell` + raw SQL `COUNT(*)`:

| Table | Rows |
|---|---|
| marketdata_marketrecord | 46,962 |
| traps_trapsignal | 6 |
| marketdata_liveaiobservation | 22 |
| accounts_tradesignal | 114 |
| autotrade_autotrade | 103 |
| marketdata_historicaloptionsnapshot | 247,186 |
| marketdata_vixindicator | 0 |
| marketdata_backtestrun | 1 |
| marketdata_backtesttrade | 72 |
| marketdata_orderflowbar | TABLE ABSENT |
| traps_trapepisode | TABLE ABSENT |
| autotrade_autotrade OPEN/PENDING | 0 |

db.sqlite3 is 449 MB, mtime Sep 28 17:48. It is a *live* platform DB (the
market app writes it), so the after-snapshot comparison in Section 23 is the
meaningful check; this baseline is identical there.

## 4. Test-harness isolation and reproducibility protocol

- `pytest.ini`: `DJANGO_SETTINGS_MODULE=trading_assistant.settings`,
  `testpaths=tests`. Django default DB is `db.sqlite3`; pytest-django runs
  against the isolated `test_db.sqlite3`, so regressions never touch live data.
- Recorded-history seeding for MBIE tests is `read-only` from the live DB into
  the test DB.
- All suite runs used the identical pytest invocation contract
  (`-q --no-header -p no:cacheprovider --tb=<…>`), documented per run below.
- No pytest-randomize plugin is installed; "randomized order" was approximated
  with a fixed-seed shuffled *file* order (Section 22), and within-file order
  was exercised implicitly by the normal vs reverse schedules.

## 5. F-1 — shadow evidence purity (verification)

Claim: `build_shadow_evidence` is a purely deterministic function of
`(index, now, corpus)`; state timestamp equals the feature bar's own timestamp;
production default `now` is a genuine wall-clock value, not a test appeasement.

Code review (evidence):
- `mbie/shadow.py` — `build_shadow_evidence(index, now, corpus)` has no date
  sneering; the returned `state_timestamp` is the bar's own `timestamp`;
  `_shadow_event_id` is derived from state; default `now` =
  `datetime.now(timezone.utc)` / `timezone.now()`.

Executable evidence (fresh):
- `pytest tests/test_mbie_shadow.py` → **10 passed** (run twice; 28.15 s and
  25.16 s).
- Direct `build_shadow_evidence("NIFTY", now, corpus)` twice with the same
  `now` → identical (`same now twice identical: True`).
- A later `now` (13:00 IST vs 12:00 IST) selects a *later* bar's state
  (`state_timestamp` advances), still fully deterministic — the purity contract
  holds and is meaningful.

Result: **PASS** (no `now` probing, no wall-clock leak, deterministic,
reproducible).

## 6. F-2 — cluster feature space / Blocker 7 (verification)

Claim: volume_z is only ever clustered/imputed when measured from its own
`index` series; every substituted value (tape `flow_volume`) is dropped and
explicitly reported; `_feature_vector` keeps `None` for genuinely missing dims
(no `None → 0` fill anywhere); imputation is train-only and reported; VWAP
proxy is labelled synthetic.

Executable evidence on the **live recorded corpus**
(`discover_patterns("NIFTY", ["2026-09-23","2026-09-24","2026-09-25"], "CE")`):
- `dims_used = [session_minute, vwap_offset_pct, volatility_pct, cvd_net_z,
  level_distance_pct, regime_score, session_phase]` — **volume_z is absent**.
- `dims_dropped_unavailable = ["volume_z"]` and
  `dims_dropped_substituted = ["volume_z"]`.
- volume_z drop record: `code = SOURCE_SUBSTITUTED`,
  `sources_observed = {"tape": 106}`, `real_source = "index"`, train coverage
  75.7% — yet still dropped because no value was ever measured from its own
  series (the report explains this explicitly).
- `impute_values_train_only`: `volume_z → None` (dropped, not imputed);
  `vwap_offset_pct → 0.921129` (train-only mean, reported).
- `train_members_missing_any_dim: 2 / 140` — the train-mean impute footprint is
  reported, not hidden; OOS scored without refitting.
- `dims_synthetic_proxy = ["vwap_offset_pct"]` — VWAP proxy explicitly flagged
  synthetic.
- Corpus: 210 members, 140 train, 70 OOS scored, 6 patterns.

Test evidence:
- `pytest tests/test_mbie_remediation_3.py -k "volume or synthetic_proxy or
  source or imput or normalisation ..."` → **10 passed**.
- `pytest tests/test_mbie_similarity.py tests/test_similarity.py
  tests/test_mbie_crosscheck_remediation.py -k "volume or imput or normalise
  or leakage or order ..."` → **13 passed**.

Result: **PASS** (Blocker 7 clean; source labels, coverage, drop reasons, and
imputation footprint all reported on real data).

## 7. F-3 — 12 regression modules (verification)

Per-module fresh runs, one invocation each, all green:

| Module | Test functions | Passed | Assertions |
|---|---|---|---|
| test_mbie_meta_labeling.py | 76 | 76 | 154 |
| test_mbie_robustness.py | 33 | 33 | 49 |
| test_mbie_monitoring.py | 46 | 46 | 83 |
| test_mbie_costs.py | 34 | 34 | 65 |
| test_mbie_outcome.py | 14 | 14 | 39 |
| test_mbie_traps.py | 21 | 21 | 52 |
| test_mbie_shadow.py | 10 | 10 | 38 |
| test_mbie_similarity.py | 10 | 10 | 22 |
| test_mbie_grounding.py | 20 | 20 | 41 |
| test_mbie_langgraph.py | 29 | 29 | 50 |
| test_mbie_research_command.py | 16 | 16 | 44 |
| test_mbie_state.py | 17 | 17 | 25 |

Totals: **326 test functions, 326 passed, 662 asserts** — none skipped, none
hesitating, none trivial placeholders (assert density per module is real).

Result: **PASS**.

## 8. F-8 — expectancy is E[R], one number (verification)

Claim: gross expectancy = mean of *usable* returns = Σ_b P(b)·avg(b) over
WIN/LOSS/TIMEOUT; empty bucket never contributes 0 as if real; TIMEOUT rows are
summed at their real return; the retired `win_rate × avg_return_pct` formula is
gone.

Direct mathematical verification (synthetic rows):
- Mixed sample `[+40, +35, −25, +8, +5]` + one unclassifiable `+99`:
  `expectancy = +12.6`, `reconciles = True`, `n_usable = 5`, `n_excluded = 1`;
  hand `mean(usable) = (40+35−25+8+5)/5 = 12.6` **and**
  `Σ P(b)·avg(b) = 0.4·37.5 + 0.2·(−25) + 0.4·6.5 = 12.6` — both equal the
  reported value.
- All-WIN → +15.0; all-LOSS → −22.5 (simple means, correct).
- No usable rows → `None` with `excluded: {UNCLASSIFIED_BUCKET: 2}`, never `0`.

Behavioural evidence in the live tool (Section 20 meta-labeling):
- Empty WIN bucket: `n=0, probability=0.0, avg_pct=null, contribution=0.0` —
  empty bucket is not zero-filled.
- TIMEOUT bucket: `n=19, probability=0.95, avg_pct=−8.44` — summed at real
  return, not zeroed.
- `monitoring.expectancy_note`: "TIMEOUT rows are summed at their real return,
  not zeroed (same definition as mbie.outcome.expectancy_detail)".

Result: **PASS** (algebra verified three independent ways; no residual
`win_rate × avg_return_pct` anywhere).

## 9. F-9 — regime precedence (verification)

Claim: resolution order is `features.regime` (→ `"signal_features"`) →
`market_state.get("regime")` (→ `"market_state"`) → missing both →
`"UNKNOWN"` + `REGIME_UNKNOWN` (fail-closed); every result carries
`regime_source` and `regime_ordinal`; malformed `market_state` degrades, never
raises.

- Targeted: `pytest tests/test_mbie_meta_labeling.py tests/test_mbie_monitoring.py
  -k "regime or source or fail_closed or precedence or fallback or
  documented_shape or malformed"` → **19 passed, 103 deselected**.
- Code inspection confirms the three-branch else chain and the two result keys.

Result: **PASS**.

## 10. F-11 — clustering order independence (verification)

Claim: `discover_patterns` sorts `members` via `_member_order_key`
(day → decision_time → bar → sample, None-safe) before vectorisation, making
cluster geometry independent of input (DB/tape) order.

- `pytest tests/test_mbie_remediation_3.py -k "order or ..."` → **10 passed**
  (includes `test_patterns_do_not_depend_on_corpus_member_order`).
- Real-corpus behaviour: 210 members; forward, reverse, and randomized file
  schedules produce identical results (Section 22), and the member sort renders
  the seed-perturbation probe a no-op (order-dependence was demonstrated in
  Audit 3's Section 13; the sort removes it by construction).

Result: **PASS**.

## 11. Acceptance matrix (F-1…F-11 + leak + safety)

| Item | Requirement | Evidence | Status |
|---|---|---|---|
| F-1 | Shadow evidence pure/deterministic, now is real | Sec 5 | PASS |
| F-2 | Blocker 7 — volume_z never clustered/imputed unless from own series | Sec 6 | PASS |
| F-3 | 12 regression modules all green | Sec 7 | PASS |
| F-8 | Expectancy is E[R], one number, buckets honest | Sec 8 | PASS |
| F-9 | Regime precedence + source keys | Sec 9 | PASS |
| F-11 | Order-independent clustering | Sec 10 | PASS |
| Leakage | No future data mixes into features/outcomes | Sec 12 | PASS |
| Safety | No broker/order/network in MBIE runtime path | Sec 23 | PASS |
| Regression suite | Full gate green, both directions | Sec 22 | PASS |
| **Gate verdict** | **All named conditions + all suite runs green** | Sec 24 | **NOT READY** (one stale test) |

## 12. Command scope and no data leakage

- `mbie_research` output header states: `"research_only": true`, `"note":
  "Read-only research run. No order, no broker, no signal."` and reports
  `generated_at` + `elapsed_seconds`.
- Static import boundary: `rg` over `mbie/` for
  upstox/angel/smartapi/place_order/orders/broker/requests/httpx/urllib/websocket
  finds **docstrings only** — no import of any broker, order, or network module
  in shadow/pattern/monitoring/outcome paths. `mbie/test_pcr.py:98`
  `test_no_broker_access` enforces it and passes (module is inside the gate
  suite).
- Future-data hygiene:
  - `extract_features` docstring states `day_bars_full` is "RETAINED FOR CALL
    COMPATIBILITY ONLY and is deliberately **not read**" (it used to judge
    volume availability from the whole day — future bars vs T). Availability is
    now judged from `bars[:i+1]` only.
  - Leak tests, fresh runs:
    `tests/test_similarity.py::test_future_events_do_not_change_features`,
    `::test_future_tape_does_not_change_cvd`,
    `::test_extra_future_bars_do_not_change_features` → **3 passed**.

Result: **PASS** (no leakage into features or outcomes; no outward side
effects).

## 13. Reconstruction and corpus integrity

- `reconstruct_day("NIFTY", "2026-09-24", "5m")` returns
  `[version, meta, reference_levels, opening_range, phases, events, summary,
  data_gaps]` — deterministic, JSON-serializable, read-only.
- Reconstruction gaps are enumerated honestly, e.g. `VWAP_SYNTHETIC` (equal-
  weight typical-price proxy, labelled `is_synthetic=True`) and
  `NO_VOLUME_PROFILE` (no intraday volume on historical bars). Nothing is
  substituted silently.
- `tests/test_day_reconstruction.py`, `tests/test_event_path.py` → passed in
  the related batch (Section 22).

Result: **PASS**.

## 14. Similarity fidelity

Program of study (fresh measurement, NIFTY, days 23/24/25, at bar granularity):
- 225 featured snapshots across 3 days.
- 224 pairwise scores computed in **0.005 s**; **224/224** have `active_weight
  > 0` (the scorer genuinely uses the material dimensions — no phase/regime
  bucket degeneracy, the Audit-2 Blocker-1 failure mode).
- Top-5 nearest neighbours: 0.9897, 0.9407, 0.9161, 0.9153, 0.9151 (all
  time-adjacent bars on the same day, the expected continuity bias); **mean
  0.5547, min 0.3021** — real dispersion, not a constant.
- Contract pinned by `tests/test_mbie_similarity.py` (10 passed): identical
  features → 1.0; each single-dimension move lowers the score by exactly
  `weight / active_weight`; missing dims leave the denominator; deterministic.

Result: **PASS**.

## 15. Outcome engine and honest data-gap reporting

- `test_outcome.py` fresh run: **16 passed, 1 failed**.
- The single failure `test_day_table_over_seeded_trend` is a **stale test
  expectation**, verified by inspection:
  - Its fixture seeds a SENSEX 1d VIX row on 2026-06-30 (prior close) and 5m
    bars only on 2026-07-01 — i.e. **no prior 5m session**.
  - Engine (correctly) reports gap
    `NO_PRIOR_SESSION_CALENDAR`:
    "VIX for SENSEX before 2026-07-01 sourced from 2026-06-30; the immediately
    prior recorded session is None (… 1 calendar day(s) stale)." That is the
    truthful state of the fixture's data.
  - `vix_provenance`/`prior_recorded_session` code path (outcome.py:256-375)
    proves: had a prior 5m session existed and equalled the VIX source date, no
    gap would be emitted. The remediation is doing exactly what its docstring
    says.
  - The sibling test `test_missing_vix_is_honest_gap` passes and pins the
    honest mechanism on the same fixture shape.
- No production defect found. The fix is test-only: align the expectation (or
  seed a prior 5m session row) in `tests/test_outcome.py`.

Result: **PRODUCTION PASS**; **regression-test finding** (see Section 24).
This is the sole blocker to the gate.

## 16. Trap engine

- `tests/test_mbie_traps.py` → **21 passed**; `tests/test_traps_contract_identity.py`
  → passed (related batch).
- Live DB has `traps_trapsignal` (6 rows) and **no** `trap_episode` rows/table
  yet — shadow phase operates on an essentially empty trap store, which is a
  safe non-interference posture.

Result: **PASS**.

## 17. Shadow pipeline

- `tests/test_mbie_shadow.py` → **10 passed** (twice; see Section 5).
- Celery beat holds only `mbie.realtime_ai_sweep` and `mbie.build_trap_episodes`;
  the shadow/research sweep is operator-invoked (and in the research command,
  `--stdout-only` writes nothing). No live-DB writes from shadow-mode tests or
  research runs (Section 23).

Result: **PASS**.

## 18. Grounding

- `tests/test_mbie_grounding.py` → **20 passed**.
- No LLM or network call exists in the shadow/pattern/bias path (Section 12
  import scan). Bias/grounding are deterministic, JSON-serialisable, and
  documented as "no broker execution" throughout the module set.

Result: **PASS**.

## 19. Costs and slippage model

- `tests/test_mbie_costs.py` → **34 passed**.
- Model is real, not invented: default percentages are referenced from
  `marketdata/backtest_engine.py` (spread 2%, slippage 0.5%, charges 0.05% of
  entry premium; brokerage 20 INR per lot). Provenance string travels with each
  result; docstring states no authoritative broker table exists in-repo, so the
  values are research parameters, and the cap is that exposure is explicit.

Result: **PASS**.

## 20. Research command (read-only operator tool)

Fresh run: `manage.py mbie_research --index NIFTY --days 3 --stdout-only`:
- `days: ["2026-09-24","2026-09-25","2026-09-28"]`, `elapsed ≈ 4.2 s`, and the
  artifact stages `reconstruction → outcome → patterns → monitoring →
  validation [→ meta_labeling]` — all populated.
- Honest gaps repeated for every day: `NO_PRIOR_SESSION_VIX` (VIX sourced from
  2026-09-11; 13/14/17 calendar days stale) — the mitigations' permanent
  awareness: **the live dataset's VIX series is 17× days stale and the engine
  says so on every day it is used**.
- Validation stage refuses a 3-day chronological train/val/test split honestly:
  `INSUFFICIENT_DAYS`.
- Meta-labeling on the latest signal (id 184): `MBIE_decision: REJECT`,
  sample 20, gross E[R] −9.32%/entry-premium, net −11.87%; buckets as in
  Section 8 (empty WIN → null avg; TIMEOUT at real return).
- No file written (`--stdout-only`), no DB row added (Section 23).

Result: **PASS**.

## 21. LangGraph orchestration

- `tests/test_mbie_langgraph.py` → **29 passed**. Real graph/grounding/state
  modules exist (`mbie/langgraph_orchestration/graph.py`, `grounding.py`,
  `state.py`, `consumer.py`), deterministic, read-only.

Result: **PASS**.

## 22. Full suite — forward / reverse / randomized + related

Gate order matrix (`-q --no-header -p no:cacheprovider --tb=line`):

| Schedule | Invocation (file order) | Result | Time |
|---|---|---|---|
| Forward | gate order A (19 files/552 tests) | **552 passed** | 305.8 s |
| Reverse | exact reverse of A | **552 passed** | 304.8 s |
| Randomized | fixed-seed (4242) shuffled order of the same 19 files | **552 passed** | 302.8 s |

Gate list (19 paths): the 12 capability modules + `test_similarity.py`,
`test_mbie_market_state.py`, `test_mbie_crosscheck_remediation.py`,
`test_mbie_final_acceptance_remediation_2.py`,
`test_mbie_remediation_3.py`, `mbie/traps/tests.py`, `mbie/test_pcr.py`.

Related existing files, fresh batch:
`tests/test_similarity.py test_day_reconstruction.py test_event_path.py
test_outcome.py test_traps_contract_identity.py test_mbie_market_state.py
mbie/temporal/tests/test_context.py` → **138 passed, 1 failed** — the 1 failure
is the `test_outcome.py` stale expectation already documented (Section 15).

Misc: `manage.py check` → "System check identified no issues (0 silenced)."
`manage.py makemigrations --check --dry-run` → "No changes detected".
Warnings (15,987) are Django deprecations (USE_L10N, STATICFILES_STORAGE) —
non-blocking, shared across all suites.

Result: **PASS** for the gate and ordering; the single regression failure is
the Section 15 finding.

## 23. Live DB after-snapshot + broker-safety boundary

- After all test runs and research invocations, live-DB counts are **identical
  to the Section 3 baseline** (all 13 lines), open/pending autotrades still 0,
  absent tables still absent. Zero audit-induced writes.
- `git status --short` still 249 paths at end of audit; the report is the only
  new artifact.
- Broker boundary: no broker/order/network imports in any `mbie/` module
  (Section 12); assertion test present and green.

Result: **PASS**.

## 24. Negative-expectancy honesty, findings, and verdict

### Negative expectancy is reported honestly
- Trailing 3 recorded days (24/25/28): `monitoring.expectancy = −5.201` with
  wins 39 / losses 106 / timeouts 65, `excluded: []`, reported verbatim.
- Meta-labeling on signal 184: gross −9.32% / net −11.87% (of entry premium),
  decision `REJECT` — the tool rejects the latest signal because the measured
  edge is negative.
- An older 3-day segment (23/24/25) yields +5.1771 (42/52/116). The recorded
  corpus is a living target; the sign flips by segment, and **the tool reports
  whichever value its own definition produces** (E[R] = mean of usable
  returns) — it never wedges a sign. This is exactly the Audit-8/F-8/F-12
  honesty the gate demands.

### Findings
| # | Severity | Item | Disposition |
|---|---|---|---|
| 1 | **Blocking (test-only)** | `tests/test_outcome.py::test_day_table_over_seeded_trend` pins `data_gaps == []`, which the honest `NO_PRIOR_SESSION_CALENDAR` stale-VIX reporting necessarily falsifies on its own fixture | Fix the test expectation (or seed a prior 5m session). No production change. Proven by passing sibling test + code-path inspection |
| 2 | Minor (info) | Live NIFTY VIX series ends 2026-09-11; research reports 13–17 calendar days stale on every day used | Expected, surfaced, not silenced; shadow users are warned in-data |
| 3 | Minor (info) | 15,987 Django deprecation warnings (USE_L10N, STATICFILES_STORAGE) across suites | Non-functional; shared platform noise |
| 4 | Minor (info) | `trap_episode`/`orderflowbar` tables absent in live DB; trap store essentially empty | Safe for a non-interference shadow start |

### Verdict

**VERDICT: NOT READY FOR SHADOW**

Reason, stated precisely: one regression test
(`tests/test_outcome.py::test_day_table_over_seeded_trend`) is red because it
asserts a pre-honesty contract (`data_gaps == []`) that the engine's intended
honest stale-VIX gap reporting contradicts. The production engine passed every
verification in this audit — F-1, F-2, F-3, F-8, F-9, F-11 all PASS; no data
leakage; no broker/order/network side effects; live DB untouched; the full gate
suite is green in forward, reverse, and randomized file orders. Clearing the
gate requires only a test-side alignment (Finding 1); after that change a
fast re-run of `tests/test_outcome.py` plus the gate suite should clear the
blocker with no further production investigation expected.

---

*Evidence fidelity: every PASS above cites a fresh command and its result in
this session. No prior audit claim was relied upon as authority.*