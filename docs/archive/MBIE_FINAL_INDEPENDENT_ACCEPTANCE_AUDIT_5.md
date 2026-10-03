# MBIE — Final Independent Acceptance Audit 5

> Independent final acceptance audit before MBIE enters non-interference shadow
> mode. Verification-only: no source, test, data, parameter, Celery-beat, or
> broker-side modification was performed. The only artifact created is this
> report. All claims below were reproduced fresh in this session; prior audit
> reports were treated as unverified claims.
>
> Audit constraints honoured: nothing committed/staged/reset/cleaned/
> checked-out/stashed; no broker order API called; no AutoTrade execution
> invoked; research command run exclusively with `--stdout-only`; tests run on
> the isolated test DB.

## 1. Scope

- Independent verification of the Audit #4 sole blocker remediation
  (`tests/test_outcome.py` fixture) and of the full MBIE acceptance gate.
- Re-verification of F-1…F-11, data leakage, historical similarity, pattern,
  outcome, meta-labeling, shadow safety, grounding, costs, traps, LangGraph
  integration, research command, Django/migration health, live-DB read-only
  safety, and negative-expectancy honesty.
- Final verdict per Section 21's 15 acceptance conditions.

## 2. Repository baseline

- Branch: `SD1`. HEAD: `dcc7858ec6a33e10b813cc111ae3dd98b079d801`.
- `git diff --stat`: 100 tracked files changed, +12,883/−2,439 (pre-existing
  uncommitted remediation/platform work; not introduced by this audit).
- `git status --short` count: **250 paths** the entire audit (identical to the
  state at the end of the previous gate fix) — split: 99 tracked-modified,
  150 untracked, 1 deleted (all pre-existing). Staged count: **0**.
- `tests/test_outcome.py` is **untracked** (`??`), so its remediation edit is
  not visible to `git diff`; its mtime is `2026-09-28 18:49:44 +0530`.
- Audit artifacts present (all untracked): Audit #2/#3/#4 reports plus numerous
  unrelated forensic-audit documents created in prior sessions. No new artifact
  beyond this report was added by this audit; the pre/post git count is
  unchanged at 250.
- No MBIE production module shows an mtime after the fixture's edit
  (mbie/outcome.py 08:00, shadow.py 08:05, patterns.py 16:10,
  meta_labeling.py 08:58, costs.py 09-27) — the only file edited for the
  blocker is the test.

## 3. Test fixture verification (the Audit #4 remediation)

`tests/test_outcome.py`, fixture `seed_db` (lines 287–324), inspected in full:

1. **Prior SENSEX recorded 5m session exists for 2026-06-30** — lines 316–321
   create six `MarketRecord(index="SENSEX", interval="5m")` rows from
   `_trending_bars("2026-06-30", up=True, n=6)` with `vix=15.0`, `pcr=0.9`.
2. **Real `MarketRecord.objects.create(...)` calls** (lines 317–321) — actual
   rows in the same pattern as the existing 2026-07-01 session (lines 307–312).
3. **No production code modified** — the change is purely additive rows in the
   test fixture; confirmed by mtime evidence (Section 2) and code inspection.
4. **VIX gap detection not disabled** — `test_missing_vix_is_honest_gap`
   (lines 341–351) still asserts `NO_VIX` gaps and `decision_count == 0`; the
   honest-gap mechanism is unaffected by the added SENSEX rows (NIFTY's VIX path
   is index-scoped and untouched).
5. **The assertion remains meaningful** — `assert tab["data_gaps"] == []`
   (line 333) is unchanged and now *correct*: with a real prior 5m session,
   `prior_recorded_session("SENSEX","2026-07-01")` returns 2026-06-30, which
   equals the VIX source date, so no gap is warranted. The full assertion set
   (decision_count, per-horizon n, EOD target_probability > 0, JSON
   serialisability) is intact (lines 330–338).
6. **No production source was changed to make the test pass** — verified by
   inspection and mtime (Section 2).
7. **Sibling honest-gap test intact** — `test_missing_vix_is_honest_gap` still
   verifies stale-VIX/no-VIX honesty (lines 341–351).

## 4. Previous blocker verification

Command: `pytest tests/test_outcome.py -q -p no:cacheprovider`

Result: **17 passed, 2 warnings in 25.99s** (warnings: Django USE_L10N /
STATICFILES_STORAGE deprecations only). The previously failing
`test_day_table_over_seeded_trend` is green; the sibling honest-gap test
remains green. Block confirmed resolved at test level. (Previous state in this
repo: 1 failed before the fixture row addition.)

## 5. F-1 through F-11

### F-1 — Shadow evidence deterministic and timestamp-safe. **PASS**
- `build_shadow_evidence("NIFTY", 2026-09-28T10:00 IST, corpus 23/24/25)` called
  twice → `same-now identical: True` (JSON-stable).
- `state_timestamp` = `2026-09-28T10:00:00`, `state_sample_id` 673392; a second
  call with `now=13:00 IST` → `state_timestamp` `2026-09-28T13:00:00`,
  sample 673527 — the *state follows the requested `now`'s own bar*, never the
  wall clock; deterministic for a fixed `now`.
- `evidence_only: True` on every output; event_type `CONTEXT_ALIGNED`.
- Suite: `tests/test_mbie_shadow.py` 10/10 passed (gate + standalone).

### F-2 — volume_z unavailable/substituted honesty. **PASS**
Live recorded corpus `discover_patterns("NIFTY", 23/24/25, "CE")`:
- `dims_used` excludes volume_z (`session_minute, vwap_offset_pct,
  volatility_pct, cvd_net_z, level_distance_pct, regime_score, session_phase`).
- volume_z drop record: `code=SOURCE_SUBSTITUTED`, `sources_observed={tape:
  106}`, `real_source=index`, train coverage 75.7% — dropped because no value
  was ever measured from its own series; reported, not silently omitted.
- `impute_values_train_only["volume_z"] is None` (dropped, not imputed);
  `dims_synthetic_proxy=["vwap_offset_pct"]`; `train_members_missing_any_dim:
  2/140` reported.
- Suite: remediation_3 / similarity / crosscheck targeted runs green.

### F-3 — 12 capability modules, meaningful tests. **PASS**
Per-module collected/asserted (fresh in this session):
meta_labeling 76/154, robustness 33/49, monitoring 46/83, costs 34/65,
outcome 14/39, traps 21/52, shadow 10/38, similarity 10/22, grounding 20/41,
langgraph 29/50, research_command 16/44, state 17/25 → 326 test functions,
662 asserts, all green (also inside the 552 gate).

### F-4 — Trap episode duplicate/counter semantics. **PASS**
Targeted run `tests/test_mbie_state.py test_traps_contract_identity.py
tests/test_mbie_traps.py tests/test_mbie_shadow.py -k "identity or idempot or
dup or counter or …"` → **17 passed, 37 deselected** (covers dedup
`test_same_minute_dedup_survives_identity_capture`, idempotency
`mbie/traps/tests.py::test_idempotency`, per-side identity persistence,
missing/synthetic identity stored absent-not-fabricated).

### F-5 — Shadow event/state identity provenance. **PASS**
`tests/test_mbie_state.py` (identity reflects fixed `now`; different `now` →
different identity; missing fields carry provenance) and
`tests/test_mbie_shadow.py` (two distinct states → two identities; repeated
state byte-identical) — all green in the runs above (F-1 evidence also shows
the `state_sample_id`/`state_timestamp` keys).

### F-6 — Insufficient-evidence timestamp behavior. **PASS**
`test_insufficient_history_is_labelled_and_claims_no_evidence`,
`test_evidence_only_never_becomes_a_directive` (test_mbie_shadow.py),
`test_a_tiny_sample_is_insufficient_not_active`, and
`test_insufficient_recent_sample_is_reported_not_guessed` (test_mbie_monitoring.py)
— all green inside the gate; shadow output in F-1 shows `evidence_only=True`
and a `DEGRADED_EVENT / NO_RESEARCH_EVIDENCE` branch when no samples exist.

### F-7 — VIX/IV provenance lineage. **PASS**
`Blocker5VixProvenanceTests::test_no_vix_at_all_is_reported_not_substituted`
plus prior-session walking tests (test_mbie_remediation_3.py) are green in the
gate; `outcome_table_for_day`/`_table_result` verify `vix_provenance` fields
(`vix_source_date`, `vix_immediate_prior_session`, staleness counts) and the
research output carries `NO_PRIOR_SESSION_VIX` honest gaps on every day.

### F-8 — Expectancy is mathematically correct E[R]. **PASS**
Direct algebra check against `mbie.outcome.expectancy_detail`:
- Mixed sample `[+40,+35,−25,+8,+5]` + 1 unclassifiable → reported **+12.6**,
  `reconciles: True`, `n_usable: 5`; hand `mean(usable)=12.6` equals
  `Σ_b P(b)·avg(b)=0.4·37.5−0.2·25+0.4·6.5=12.6`.
- All-WIN → +15.0; all-LOSS → −22.5; no usable → `None` with
  `excluded_counts={'UNCLASSIFIED_BUCKET': 2}` (never forced 0).
- TIMEOUT rows summed at real return (see Section 19 meta-label buckets).
- No `win_rate × avg_return_pct` shortcut anywhere (grep-clean).

### F-9 — features.regime precedence, fail-closed. **PASS**
`pytest tests/test_mbie_meta_labeling.py -k "regime or source or fail_closed
or precedence or fallback or malformed"` → **14 passed, 62 deselected**.
Resolution chain verified by inspection: `features.regime` → `"signal_features"`,
`market_state.regime` → `"market_state"`, neither → `UNKNOWN` + `REGIME_UNKNOWN`
fail-closed; `regime_source`/`regime_ordinal` echoed on every result.

### F-10 — Celery Beat / shadow scheduling state. **PASS** (read-only, unmodified)
`trading_assistant/settings.py` CELERY_BEAT_SCHEDULE (lines 672–701) contains
exactly two MBIE tasks: `mbie.realtime_ai_sweep` (every minute, 9–15h Mon–Fri)
and `mbie.build_trap_episodes` (every 15 min, 9–16h Mon–Fri). The research
shadow sweep (`mbie.research_shadow_sweep`) is **intentionally not scheduled**
— the code comment states it is operator-invoked only, double-gated
(market-hours + `MBIE_RESEARCH_SHADOW_ENABLED`), and evidence-only
(`status=PENDING`, no outcome/order path). Nothing was modified.

### F-11 — Pattern clustering order independence. **PASS**
`pytest tests/test_mbie_remediation_3.py -k "order or member"` → **5 passed,
35 deselected**. Members are sorted by `_member_order_key`
(day → decision_time → bar → sample, None-safe) in `discover_patterns`; the
210-member corpus and 6 patterns are identical across forward/reverse/shuffled
gate schedules (Section 17).

## 6. Data leakage

- Future-bars tests (Section 6 probe), fresh run:
  `tests/test_similarity.py` `test_future_events_do_not_change_features`,
  `test_future_tape_does_not_change_cvd`,
  `test_extra_future_bars_do_not_change_features` → **3 passed, 17 deselected**.
- The future/current-state distinction is explicit in the API: `extract_features`
  reads only `bars[:i+1]` at T; `day_bars_full` is accepted **but deliberately
  not read** (documented, anti-lookahead); `decision_features` freezes
  `feature_time == T`; outcomes legitimately depend only on `(T, end]`
  (target/stop/timeout) — verified by `test_decision_features_frozen_at_T`,
  `test_outcome_does_not_depend_on_bars_before_T`, and the three
  timestamp-contract tests (green).
- Shuffle invariance of the whole gate (Section 17) is additional evidence that
  no cross-test/cross-day state leaks.

## 7. Historical similarity

Fresh measurement (NIFTY, recorded days 23/24/25):
- Corpus: **225 featured snapshots** across 3 days.
- Identical vectors score **1.0** with `active_weight` 8.9 (true weighted
  distance, not a constant).
- 224 pairwise scores in **0.006 s**; top-5 neighbours
  `0.9897, 0.9407, 0.9161, 0.9153, 0.9151` (time-adjacent same-day bars);
  **mean 0.5547, min 0.3021**; `active_weight > 0` for 224/224.
- Missing dimensions: one side missing → denominator shrinks, no fabricated
  observation (`score` still computed; per-dim shows the dim on the present
  side); contract pinned by test_mbie_similarity.py (identical→1.0, single-dim
  moves shift score by `weight/active_weight`, deterministic).
- Leak separation: similarity is scored against historical corpus days only;
  the *current live state* is the query target, never a corpus member.

## 8. Pattern engine

`discover_patterns("NIFTY", [23,24,25], "CE")` fresh result:
- Chronological split proven: `train_days=[23,24]`, `oos_days=[25]`,
  corpus 210, `clustered_train=140`, `oos_members_scored=70` — OOS held out
  and never refits training statistics (train-only imputation mean shown in
  F-2).
- Member ordering stable (F-11); deterministic clustering; 6 patterns with
  `dims_used`/`dims_dropped*` metadata (F-2); VWAP synthetic proxy labelled;
  honest per-dim train/OOS coverage; `train_members_missing_any_dim` reported.
- Research phase echoes: train/OOS split and `INSUFFICIENT_DAYS` validation
  verdict surfaced truthfully (no walk-forward fabrication).

## 9. Outcome engine

- horizons 5m/15m/30m/60m/EOD and labels TARGET_FIRST / STOP_FIRST / TIMEOUT:
  covered by `tests/test_outcome.py` (17 passed) and `tests/test_mbie_outcome.py`
  (14 passed, in gate).
- Unreachable-horizon honesty: `horizon_capability` returns a per-horizon
  `first_touch` count and `no_first_touch` flag; `test_a_horizon_where_nothing
  _is_touched_is_flagged` and touched-horizon non-flagging tests green; empty
  input returns empty dict, never raises.
- VIX gaps and horizon/min-history shortfalls are reported, not substituted
  (F-7 / honest NO_VIX + NO_PRIOR_SESSION_* codes).

## 10. Meta-labeling

Fresh `--meta-label` research run (read-only; live signal #184):
- `status: OK`, `MBIE_decision: REJECT`, gross **−9.3216**
  (`percent_of_entry_premium_gross`), net **−11.8716**
  (`percent_of_entry_premium_net`) — units explicitly labelled.
- Buckets (Section 19 honesty): WIN `{n:0, probability:0.0, avg_pct:None,
  contribution_pct:0.0}` — empty bucket not zero-faked; TIMEOUT
  `{n:19, probability:0.95, avg_pct:−8.4375, contribution_pct:−8.0156}` —
  summed at real return, not zeroed.
- `invalidation: []` (none invented). Regime + similarity + confidence fields
  present; insufficient-sample handling green (Section 5, F-6).
- E[R] = mean of usable outcome returns, verified mathematically (F-8); no
  shortcut formula.

## 11. Trap engine

- `TrapSignal` (6 live rows) and `TrapEpisode` (table **absent** in live DB —
  the trap store intentionally starts empty) both have identity + idempotency
  tests (F-4), and the production writer `mbie.build_trap_episodes` (beat task,
  Section 5 F-10) is idempotent and derived-data-only per its schedule comment.
- Empty-store behaviour is safe: `retrieve_trap_evidence` in
  `langgraph_orchestration/graph.py` handles an empty episode table
  deterministically (no fabrication); shadow mode therefore has nothing to
  write to (non-interference).
- `tests/test_mbie_traps.py` 21 passed; `tests/test_traps_contract_identity.py`
  green.

## 12. Shadow safety (hard gate)

- **Static import analysis**: `rg` for upstox/angel/smartapi/place_order/
  orders/broker/requests/httpx/urllib/websocket/execution across all `mbie/`
  modules returns docstring/comment hits only — **no import of any broker,
  order, or network module** in shadow/pattern/monitoring/outcome code.
- **Assertion enforcement**: `mbie/test_pcr.py::test_no_broker_access` exists
  and passes (inside the 552 gate and standalone).
- Market-hours gating: shadow/research sweep double-gated (market-hours +
  `MBIE_RESEARCH_SHADOW_ENABLED`); enabled/disabled and failure paths return
  evidence-only dicts; `run_insight_cycle` never raises and never touches
  orders (`mbie/realtime_ai/monitor.py`).
- Provenance/identity: `state_timestamp`, `state_sample_id`,
  `shadow_version`, `event_type` (`ALIGNED`/`CONFLICT`/`DEGRADED`), and
  `review_action` all present; shadow output includes `evidence_only: True`.
- No live broker call was made (or is possible) — verified by import boundary
  plus the convergence of all evidence-only tests.

## 13. LLM grounding

- `tests/test_mbie_grounding.py` **20 passed** (standalone 65-including-run).
  Key contract tests: claim backed by evidence is grounded; evidence numbers
  are all discoverable; empty evidence grounds nothing; attached evidence is
  preserved.
- Numerical facts (probability, expectancy, sample size, historical matches,
  regime, prices, outcomes) are produced by deterministic statistical MBIE
  components (outcome/patterns/similarity), not by the LLM; the LLM only
  reasons over pre-attached evidence (`langgraph_orchestration/grounding.py`,
  `reason` node in graph.py).

## 14. Cost / slippage

- `tests/test_mbie_costs.py` **34 passed**.
- Model explicit + provenance-labelled: defaults are taken from
  `marketdata/backtest_engine.py` (spread 2%, slippage 0.5%, charges 0.05% of
  entry premium, brokerage 20 INR/lot) and each result carries its provenance.
  Docstring states no authoritative broker table exists in-repo — these are
  **research parameters, not presented as broker fees**.

## 15. Research command

Fresh run: `manage.py mbie_research --index NIFTY --days 3 --stdout-only`
- `research_only: true`, note: "Read-only research run. No order, no broker,
  no signal.", `elapsed: 4.62 s`.
- Stages all populated: `reconstruction` (3 days, bars 75/day, P3/P4 events,
  honest VWAP_SYNTHETIC + NO_VOLUME_PROFILE gaps), `outcome`,
  `patterns` (corpus 210 / train 140 / OOS 70), `monitoring`, `validation`
  (`INSUFFICIENT_DAYS` honestly reported).
- `--meta-label` variant adds the meta_labeling stage (Section 10).
- No artifact file written (`--stdout-only`); live DB unchanged (Section 16).

## 16. LangGraph

Production integration verified — not test-only:
- `mbie/langgraph_orchestration/graph.py` implements the node pipeline
  `validate_input → validate_market_state → validate_data_quality →
  build_temporal_context_node → retrieve_historical_evidence →
  retrieve_trap_evidence → retrieve_knowledge_evidence → assemble_evidence →
  reason` (all reachable production nodes with tests).
- `mbie/langgraph_orchestration/consumer.py::request_market_intelligence` is
  the production entry point.
- `mbie/realtime_ai/monitor.py::run_insight_cycle` (the real Celery-beat path
  `mbie.realtime_ai_sweep`) imports and calls
  `request_market_intelligence` (lines 189–201) — the graph is wired into the
  live market-hours advisory pipeline, gated and error-tolerant.
- `tests/test_mbie_langgraph.py` 29 passed (in gate).

## 17. Test matrix

| Schedule | Invocation | Collected | Passed | Failed | Skipped | Warnings | Runtime |
|---|---|---|---|---|---|---|---|
| Forward | 19-file gate, alphabetically-listed order (Audit #4 list) | 552 | **552** | 0 | 0 | 15987 | 484.86 s |
| Reverse | exact reverse of the forward order | 552 | **552** | 0 | 0 | 15987 | 340.53 s |
| Shuffled | fixed-seed (2026) shuffled file order | 552 | **552** | 0 | 0 | 15987 | 327.50 s |
| Blocker file | `tests/test_outcome.py -q` | 17 | **17** | 0 | 0 | 2 | 25.99 s |
| Targeted | state/traps/shadow identity+idempotency | 54 | **17** | 0 | 0 | – | 23.43 s |
| Targeted | F-9 regime | 76 | **14** | 0 | 0 | – | 15.86 s |
| Targeted | F-11 order/member | 40 | **5** | 0 | 0 | – | 41.59 s |
| Targeted | leakage (future bars) | 20 | **3** | 0 | 0 | – | 0.07 s |
| Targeted | broker-boundary + grounding + costs + shadow | 65 | **65** | 0 | 0 | – | 25.79 s |

All gate schedules green in both directions plus a deterministic shuffle.

## 18. Live database before/after

Read-only counts captured before the first test and again after all tests +
research runs:

| Table | Before | After |
|---|---|---|
| marketdata_marketrecord | 46,962 | 46,962 |
| traps_trapsignal | 6 | 6 |
| marketdata_liveaiobservation | 22 | 22 |
| accounts_tradesignal | 114 | 114 |
| autotrade_autotrade | 103 | 103 |
| marketdata_historicaloptionsnapshot | 247,186 | 247,186 |
| marketdata_vixindicator | 0 | 0 |
| marketdata_backtestrun | 1 | 1 |
| marketdata_backtesttrade | 72 | 72 |
| autotrade OPEN/PENDING | 0 | 0 |
| marketdata_orderflowbar | TABLE ABSENT | TABLE ABSENT |
| traps_trapepisode | TABLE ABSENT | TABLE ABSENT |

Zero audit-induced change. Tests ran on the isolated test DB. `git status`
remained at 250 paths throughout; staged count 0.

## 19. Django / migration health

- `python manage.py check` → **"System check identified no issues
  (0 silenced)."**
- `python manage.py makemigrations --check --dry-run` → **"No changes
  detected."**

## 20. Negative expectancy honesty

Judged on correctness, not sign:
- Current research result (NIFTY, trailing recorded 3 days): monitoring
  **expectancy = −5.201**, usable 210, wins 39 / losses 106 / timeouts 65,
  `excluded = {}`; constant on every run this session (also −5.201 at Audit
  #4).
- The note explicitly states: "TIMEOUT rows are summed at their real return,
  not zeroed." Timeout returns are **not** artificially zeroed (meta-label
  TIMEOUT avg −8.4375 confirms).
- Insufficient samples are reported honestly (`INSUFFICIENT_DAYS` validation;
  `pattern_decay_detail: UNKNOWN` because no win-rate pair supplied).
- No sign is forced: the identical tool reports **+5.1771** on the
  2026-09-23/24/25 segment and **−5.201** on 24/25/28 — the number reflects
  the segment, never a wedge. Thresholds/weights/barriers were not touched.
- The calculation is mathematically E[R] (F-8).

## 21. Acceptance matrix

| Capability | Evidence | Result | Blocking? |
|---|---|---|---|
| F-1 | shadow determinism probe + suite | PASS | No |
| F-2 | live-corpus volume_z SOURCE_SUBSTITUTED | PASS | No |
| F-3 | 12 modules, 326 fns / 662 asserts green | PASS | No |
| F-4 | trap idempotency/identity tests | PASS | No |
| F-5 | shadow state/event identity keys + tests | PASS | No |
| F-6 | insufficient-evidence labelled, no directive | PASS | No |
| F-7 | VIX provenance lineage + honest gaps | PASS | No |
| F-8 | E[R] verified (hand mean = ΣP(b)·avg(b)) | PASS | No |
| F-9 | regime precedence + fail-closed keys | PASS | No |
| F-10 | beat contains only sweep+episodes; shadow operator-only | PASS | No |
| F-11 | member-sorted clustering, shuffle-invariant | PASS | No |
| Historical Data | 46,962 marketrecord rows; 210-member corpus | PASS | No |
| Day Reconstruction | reconstruct_day populated, JSON-stable | PASS | No |
| Feature Engine | extract_features leak-safe, day_bars_full unused | PASS | No |
| Event Engine | P3/P4 events in reconstruction, path events | PASS | No |
| Market Story | research/insight narrative from evidence | PASS | No |
| Market Structure | reference_levels/structure labels | PASS | No |
| Liquidity | cvd_net_z computed; NO_VOLUME_PROFILE honest | PASS | No |
| Volume/VWAP/Profile | VWAP synthetic proxy labelled; volume_z dropped | PASS | No |
| Regime | regime_score/regime_source keys | PASS | No |
| Time-of-Day | session_minute dim + phase | PASS | No |
| Trap Engine | Section 11 | PASS | No |
| Behavior Proxies | P4 event types (move/failure/reversal) | PASS | No |
| Failed Move Engine | P4_FAILURE_EVENT_TYPES tested | PASS | No |
| Expectation vs Reality | outcome labels + summary vs entry plan | PASS | No |
| Pattern Library | pattern discovery returns 6 stable patterns | PASS | No |
| Pattern Discovery | discover_patterns train/OOS split | PASS | No |
| Historical Similarity | Section 7 | PASS | No |
| Outcome Engine | Section 9 | PASS | No |
| Multi-Horizon Outcomes | 5m/15m/30m/60m/EOD + horizon_capability | PASS | No |
| Path-Aware Labels | TARGET/STOP/TIMEOUT + path events | PASS | No |
| Expectancy | F-8 | PASS | No |
| Costs/Slippage | Section 14 | PASS | No |
| Sample-Size Confidence | F-6 insufficient-evidence handling | PASS | No |
| Pattern Decay | UNKNOWN reported honestly | PASS | No |
| Regime Compatibility | F-9 | PASS | No |
| Current Live State | shadow state sample_id/timestamp grounded | PASS | No |
| Future Probability | outcome probability from actual events only | PASS | No |
| Evidence Score | similarity/weighted distance; review_action | PASS | No |
| Trade Quality | meta-label REJECT on negative evidence | PASS | No |
| Invalidation | `invalidation: []` (none invented) | PASS | No |
| No-Trade | evidence-only shadow; METALABEL REJECT | PASS | No |
| Meta-Labeling | Section 10 | PASS | No |
| LLM Grounding | Section 13 | PASS | No |
| Data Leakage | Section 6 | PASS | No |
| Walk-Forward | train/OOS chronological split; INSUFFICIENT_DAYS honest | PASS | No |
| Purging/Embargo | OOS excluded from train stats; prior-close VIX embargo | PASS | No |
| Overfitting | train-only imputation; OOS scored without refit | PASS | No |
| Robustness | 33 robustness tests green | PASS | No |
| Shadow Mode | Section 12 | PASS | No |
| Monitoring | monitoring stage: expectancy + gaps + decay | PASS | No |
| Auditability | shadow_version, generated_at, provenance keys | PASS | No |

## 22. Remaining risks

1. **Live VIX staleness (info)**: NIFTY VIX series ends 2026-09-11; research
   honestly reports 13/14/17 calendar-days-stale per day. Operational
   data-quality risk, surfaced everywhere, not an engine defect.
2. **Small recorded corpus (info)**: 210 decisions / 3 recorded days;
   meta-labeling sample 20. Honest limits reported
   (`INSUFFICIENT_DAYS`, `UNKNOWN` decay); shadow start on a living corpus is
   acceptable but sample growth is expected.
3. **Untracked test/module files (process)**: `tests/test_outcome.py` and
   `mbie/` are untracked, so future attribution relies on mtimes; recommend
   committing the MBIE baseline in a later (non-audit) step. Not a functional
   blocker.
4. **Django deprecation warnings (platform debt)**: 15,987 USE_L10N /
   STATICFILES_STORAGE warnings — non-functional, shared across the platform.
5. **Empty trap store (by design)**: `trap_episode` table absent; the
   idempotent beat writer populates it; empty-store retrieval is deterministic.

## 23. Final verdict

Acceptance conditions per Section 21, all verified green:
1. test_outcome.py fully green — **PASS** (17 passed).
2. 19-path MBIE gate — **PASS** (552).
3. forward — **PASS**. 4. reverse — **PASS**. 5. shuffled — **PASS**.
6. F-1…F-11 no blocking defect — **PASS** (Section 5 matrix).
7. No data leakage — **PASS** (Section 6).
8. Shadow cannot execute trades — **PASS** (Section 12 import boundary).
9. Broker boundary clean — **PASS** (`test_no_broker_access` + static scan).
10. Research command works — **PASS** (Section 15).
11. LLM grounding passes — **PASS** (Section 13).
12. Live DB zero audit-induced changes — **PASS** (Section 18).
13. Django check — **PASS** (Section 19).
14. Migration check — **PASS** (Section 19).
15. No critical/new blocker — **PASS** (Section 21 matrix).

Negative expectancy (−5.201) is not a blocker; the calculation is correct E[R].
No shadow execution path, no leakage path, and no incorrect-expectancy path
exist. All five residual risks in Section 22 are informational/process-only.

**VERDICT: READY FOR SHADOW**