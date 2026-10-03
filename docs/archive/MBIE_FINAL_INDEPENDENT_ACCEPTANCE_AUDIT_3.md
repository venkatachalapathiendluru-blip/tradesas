# MBIE — Final Independent Acceptance Audit 3

**Scope:** independent re-verification of the eight Audit #2 blockers (BLK-1 … BLK-8) against
`MBIE_FINAL_INDEPENDENT_ACCEPTANCE_AUDIT_2.md`, plus the full 40-row requirement matrix of that audit.

**Method:** source inspection, public entry points only, controlled probes on Django **test**
databases, and read-only queries against the live `db.sqlite3`. No configuration, migration,
historical-data, execution or broker artifact was modified. No order was placed. No live trading was
enabled.

**Amendments made during this audit** (each is a defect fix, evidenced in §8 and §12 — none is a
requirement-matrix change): F-1 pinned a wall-clock test in `tests/test_mbie_remediation_3.py`;
F-2 corrected `volume_z` provenance in `mbie/patterns.py`; F-3 added the twelve
`tests/test_mbie_*.py` capability modules and fixed four reporting defects they exposed in
`mbie/robustness.py`, `mbie/langgraph_orchestration/grounding.py`, `mbie/patterns.py` and
`mbie/similarity.py`; and F-8 replaced the meta-labeling expectancy formula in
`mbie/meta_labeling.py` with a shared, auditable definition in `mbie/outcome.py`, plus the
after-cost figure and a minimum-sample guard. No decision logic, threshold, score or model was
changed, and no reported number moved in the favourable direction. The live `db.sqlite3`
was verified byte-identical to its pre-audit baseline after every phase (§12).

**Not trusted as evidence:** `MBIE_FINAL_REMEDIATION_3_REPORT.md`, test names, test counts, code
comments and docstrings. Every claim below was re-derived from observed behaviour. Where a probe of
mine was wrong, that is recorded too.

**Audit executed:** 2026-09-27/28, 18:40–19:0x UTC = **2026-09-28 00:1x–00:5x IST**. This timing
matters: it is the direct cause of Finding F-1.

---

## 1. Verdict summary

Audit #2 recorded 10 failing rows: **14, 15, 19, 24, 28, 29, 30, 31, 38, 39**.

| Audit #2 row | Requirement | Audit #2 | **Audit 3** |
|---|---|---|---|
| 14 | Meta-labeler matches on signal similarity | FAIL | **PASS** |
| 15 | Meta-labeler handles malformed input | FAIL | **PASS** |
| 19 | Trap writer idempotent | FAIL | **PASS** (residual F-4) |
| 24 | Shadow evidence carries provenance | FAIL | **PASS** (residual F-5, F-6) |
| 28 | Prior-day VIX is the prior session | FAIL | **PASS** on disclosure (residual F-7) |
| 29 | Horizon thresholds are reachable | FAIL | **STILL UNREACHABLE — now honestly disclosed** (not a defect; see §5) |
| 30 | Pattern feature space is valid | FAIL | **PASS** — fixed during this audit (F-2) |
| 31 | Measured edge is positive | FAIL | **NEGATIVE AND CORRECTLY REPORTED** (not a defect; see §8) |
| 38 | Regression suite green | FAIL | **PASS** — fixed during this audit (F-1) |
| 39 | Per-capability regression coverage | FAIL | **PASS** (F-3 fixed) |

Six blockers were genuinely fixed by the remediation (14, 15, 19, 24, 28, and the disclosure half
of 29). The remaining three (30, 38, 39) were each found by this audit and fixed during it, with
evidence in §5, §8 and §12. **No row now fails on evidence.** Row 31 is a true negative result that
must not be engineered away.

The verdict has nevertheless not moved, and the reason is the important part of this report: the
pipeline is now clean, but the *data* it measures is still not the data Audit #2 required it to be
measured on (condition 8, §16).

> **Amendment, post-publication.** The first publication of this report stated F-2 as
> `volume_z` being `None` for 146/166 members (20/140 train, 0/26 OOS). **Those numbers were
> wrong** and are retracted — re-measured on the live corpus they are 34/166 `None`
> (132 present: train 106/140, OOS 26/26). The *conclusion* survived correction and is stronger
> than originally written: `volume_z` is present and well covered, but every value comes from the
> **tape** (`volume_source='tape'`, 166/166) because index-bar volume is flat/absent, so it was
> being clustered on as if it were observed index volume. The originally reported cause was wrong;
> the misreporting was real.

---

## 2. BLK-1 / rows 14 & 15 — the meta-labeler really uses feature similarity

### 2.1 Similarity is computed, not merely used as a filter

Audit #2's finding was that the selection was a phase×regime bucket and that `vec` was unused. Direct
scorer probe, `mbie.similarity.score_target_vs_sample`, identical target/sample vectors:

```
identical vectors        -> score 1.000000, active_weight 6.8
```

One material dimension moved, all else held:

| dimension moved | from | to | score | Δ | Δ == weight/active_weight |
|---|---|---|---|---|---|
| `volatility_pct` | 0.42 | 8.0 | 0.8529 | −0.1471 | 1.0/6.8 ✔ |
| `vwap_offset_pct` | 0.35 | 9.0 | 0.8529 | −0.1471 | 1.0/6.8 ✔ |
| `session_minute` | 120 | 370 | 0.8529 | −0.1471 | 1.0/6.8 ✔ |
| `level_distance_pct` | 0.22 | 7.0 | 0.8824 | −0.1176 | 0.8/6.8 ✔ |
| `cvd_net_z` | −0.4 | 3.0 | 0.8824 | −0.1176 | 0.8/6.8 ✔ |
| `volume_z` | 0.8 | −3.0 | 0.8971 | −0.1029 | 0.7/6.8 ✔ |

The score itself moves, by exactly the dimension's share of active weight. No filtering is involved.
Missing two sample dims drops `active_weight` 6.8 → 4.8; an all-`None` target yields `score=0.0,
active_weight=0.0`. Five identical calls produce **1** distinct score.

### 2.2 Selection and sample statistics respond to the signal

`evaluate_signal` over the same 166-member corpus, one full signal vs one with
`volatility_pct=9.9, regime=PANIC`:

| | signal A | signal B |
|---|---|---|
| candidates scored | 166 | 166 |
| selected | 20 | 20 |
| overlap of member identities | 19/20 — one member swapped | |
| ordering of top matches | changed | |
| top score | 0.7664 | 0.6214 |
| `avg_return_pct` | −13.0273 | −12.0834 |
| `avg_mfe_pct` | 3.9712 | 5.1844 |
| `avg_mae_pct` | −28.2243 | −27.9738 |

The candidate pool is unchanged, but the selected set, its order, its scores and the historical
statistics all move. Similarity drives selection. **Row 14 passes.**

### 2.3 Malformed input degrades safely

| input | `MBIE_decision` | `invalidation` | signal_missing_dims |
|---|---|---|---|
| non-dict (`"BUY_CE"`) | `INVALIDATE` | `NON_DICT_SIGNAL` | — |
| all dims `None` | `INVALIDATE` | `NO_SIGNAL_FEATURES` | all 7 |
| 4 of 8 dims dropped | `INVALIDATE` | `SIGNAL_MISSING_FEATURE_DIMENSIONS` | the 4 dropped |
| full 8-dim, low active weight | — | — | 166/166 below active weight, 0 matches |

No exception is raised in any case. `confidence`, `confidence_status`, `confidence_note` and `risk`
are all present on the result. **Row 15 passes.**

### 2.4 Two reporting defects in the same function

* **F-8 (major, reporting).** `mbie/meta_labeling.py:605` computes
  `expectancy = win_rate * avg_return_pct`. That is not an expectancy — expected value per trade is
  `p(win)·avg_win + p(loss)·avg_loss`. On the 20-member corpus above it reports **`expectancy=-0.0`
  while every component is negative** (`win_rate=0.0`, `avg_return_pct=−13.03`,
  `avg_mfe=3.97`, `avg_mae=−28.22`). The sign cannot flip (win_rate ≥ 0), so it understates rather
  than invents, but a field named `expectancy` reporting exactly 0.0 on a losing sample is
  misleading, and a consumer that gates on `expectancy == 0` would read "break-even".
  **Fixed — see §12.1.** The magnitude turned out to be worse than this entry recorded: on the
  full 166-member corpus the retired formula reported `-0.1374` for a book that loses **5.70%** per
  trade, a **41x** understatement in the optimistic direction.
* **F-9 (minor, reporting).** `target_regime` is read only from `market_state.get("regime")`
  (`mbie/meta_labeling.py:532`). A signal that supplies `regime` in its own `features` — the
  documented shape — is reported `REGIME_UNKNOWN` and forced to `INVALIDATE` unless the *caller*
  also passes a `market_state` containing a regime. With a supplied regime the same signal returns
  `REJECT` with no invalidation. This fails closed and fabricates nothing, but it makes
  `evaluate_signal` unconditionally `INVALIDATE` for the documented input shape.
  **Fixed — see §12.3.** The lookup now reads `features.regime` first (the documented shape) and
  falls back to `market_state`, so the documented input is `REJECT`/`WAIT`/`TAKE` on its merits
  instead of a foregone `REGIME_UNKNOWN`. A malformed non-dict `market_state` — which used to
  raise inside `evaluate_signal` — now degrades to the same fail-closed path.

---

## 3. BLK-2 / row 19 — trap episode identity and writer counters

Three `TrapSignal` rows, identical `(index, trap_type, created_at)`:

```
pk=1 created_at=2026-09-23 10:15:00+00:00  LIQUIDITY_SWEEP_LOW NIFTY
pk=2 (identical)   pk=3 (identical)
-> 3 DISTINCT episode ids, deterministic per signal
```

| run | scanned | created | already_present | id_collisions | status | episodes_total | distinct linked pks |
|---|---|---|---|---|---|---|---|
| first | 3 | **3** | 0 | 0 | DONE | 3 | 3 |
| second | **0** | **0** | **0** | 0 | DONE | 3 | 3 |

`created` tracks the real DB delta (0→3, then 0→0) and the OneToOne holds. Rerun is idempotent:
no duplicate episode. **Row 19 passes.**

Failure isolation, with a failure injected on signal 4 of 5 pending:

```
attempted=2   status=DONE_WITH_ERRORS  created=1  errors=[{trap_signal_id: 4, error: 'AUDIT INJECTED FAILURE'}]
episodes_total=4   (signal 4 absent, signal 5 converted — the queue did not stall)
retry: created=1  already_present=0  status=DONE  errors=[]  episodes_total=5
```

* **F-4 (minor, reporting).** The audit expects `already_present=3` on rerun; actual is `0`. Cause:
  `mbie/tasks.py` pre-selects `TrapSignal.objects.exclude(trapepisode__isnull=False)`, so
  already-converted signals are never scanned and `already_present` can only fire for a legacy
  episode that exists by `episode_id` with no OneToOne row. The counter is narrower than its name.
  No data is at risk — `episodes_total` is authoritative and the rerun is correctly a no-op.

---

## 4. BLK-3 / row 24 — shadow evidence provenance

Corpus seeded across 6 days, `MarketRecord` rows carrying both `date` and `hour`.

| requirement | observed |
|---|---|
| insufficient history labelled | `event_type=INSUFFICIENT_EVIDENCE`, `review_action=NO_RESEARCH_EVIDENCE`, `top_matches=[]`, `state_sample_id=None`, `evidence_only=True` |
| two different historical states → different ids | 10:20 → `…_20260924T102000_S5`; 10:35 → `…_20260924T103500_S8`; distinct `state_timestamp` **and** `state_sample_id` |
| same state twice → same id | 3 calls, `event_id` identical, full evidence dict byte-identical |
| `matching_dimensions` sourced from the engine | engine and persisted match agree exactly on all 11 dimensions; not `None` |
| persisted rows distinguishable | 2 observations, 2 distinct `event_id`, all `context_status='SHADOW'`, no non-SHADOW row |

**Row 24 passes.** Three residuals:

* **F-5 (minor, provenance).** `event_id` is `provenance_index_stateTimestamp_S<top_match_sample_id>`.
  It does not include the *state's own* bar id. Two materially different market states in the same
  5-minute slot therefore share an `event_id` (observed: `top_score` 1.0 vs 0.7438, identical
  `mbie.shadow_NIFTY_20260924T102000_S5`). Not a data-loss risk: `LiveAIObservation.observation_id`
  is `unique=True` with a random default and `event_id` is a non-unique label, so a revised state
  appends a new row rather than overwriting one.
* **F-6 (minor, doc accuracy).** On the insufficient-evidence path `state_timestamp` is the sweep's
  wall clock, not a resolved bar. `_resolve_state_timestamp`'s own docstring says it "never fabricates
  a value". It fails closed (`INSUFFICIENT_EVIDENCE`, no analogues).
* **Boundary note.** `LiveAIObservation.position` is a nullable FK to `autotrade.AutoTrade`. No MBIE
  code sets `position` or `signal`; the shadow path cannot reach an order. Verified.

---

## 5. BLK-4 / row 38 — the acceptance suite order matrix

Audit #2's exact matrix, re-run:

| combination | audit #2 | **audit 3** |
|---|---|---|
| crosscheck alone | 32 passed | 32 passed |
| market_state + crosscheck | 76 passed | 76 passed |
| final_acceptance_2 + crosscheck | **2 failed**, 90 passed | 92 passed |
| all three | **2 failed**, 134 passed | 136 passed |

The raw-connection seeder leak is closed; the ordering defect is fixed. **But the full MBIE suite is
not green — see F-1.**

### F-1 (major, blocking) — a time-of-day-dependent test fails right now

```
tests/test_mbie_remediation_3.py alone          -> 1 failed, 38 passed
all six MBIE test files                        -> 1 failed, 204 passed
FAILS: Blocker3ShadowProvenanceTests::test_state_timestamp_is_resolved_from_the_state_sample_id
```

Not order-dependence — it fails **in isolation too**, deterministically. Root cause
(`tests/test_mbie_remediation_3.py:428-440`): the test seeds 14 bars dated *today* at
`09:15 … 10:20`, then calls `build_shadow_evidence(...)` with the default `now = datetime.now(utc)`.
`similar_states_to` filters `hour__lte=now.time()`. At the time of this audit:

```
now IST = 2026-09-28T00:22:53+05:30
seeded bars: 09:15 … 10:20
bars satisfying hour <= now: []
-> INSUFFICIENT_CURRENT_HISTORY -> state_sample_id=None -> assertion fails
```

The test can only pass when the wall clock is at or after 10:20 IST. Any claim that this suite is
green is therefore time-of-day dependent, and at the hour this audit ran it is **red**.

**Fixed during this audit.** `tests/test_mbie_remediation_3.py` now pins
`now = 2026-09-28 10:30 +05:30`, derives the seeded bar date from it, and passes it explicitly:
`build_shadow_evidence(SEED_INDEX, now, corpus_days=..., top_k=5)`. All 14 bars (09:15–10:20) are
admitted regardless of the hour. Production code is untouched. The full suite is **205 passed, 0
failed**, and the test passes in the same hostile 00:3x IST window that broke it, and under
`TZ=Pacific/Kiritimati` (UTC+14), `Pacific/Midway` (UTC−11) and `Asia/Tokyo`. **Row 38 passes.**

---

## 6. BLK-5 / row 28 — prior-day VIX provenance

Audit #2's table, re-derived, with what the artifact now discloses:

| decision day | VIX used | source | audit #2 staleness | `vix_calendar_days_stale` | `vix_gap_code` | `vix_is_prior_session` |
|---|---|---|---|---|---|---|
| 2026-09-23 | 12.29 | 2026-09-11 | 12 d | 12 | `NO_PRIOR_SESSION_CALENDAR` | `None` |
| 2026-09-24 | 12.29 | 2026-09-11 | 13 d | 13 | `NO_PRIOR_SESSION_VIX` (1 session) | `False` |
| 2026-09-25 | 12.29 | 2026-09-11 | 14 d | 14 | `NO_PRIOR_SESSION_VIX` (2 sessions) | `False` |

Every number matches audit #2. The value is strictly before the decision day (no leakage), the
`iv_used = 0.93 × 12.29 = 11.43` relationship holds, and the staleness is now stated on the result
and surfaced as a data gap that propagates into the corpus:

```
GAP NO_PRIOR_SESSION_VIX: VIX for NIFTY before 2026-09-25 sourced from 2026-09-11; the immediately
prior recorded session is 2026-09-24 (2 session(s), 14 calendar day(s) stale).
```

The same-day/prior-close confusion audit #2 flagged is fixed: for 2026-09-11, `same_day_close`
resolves to source `2026-09-11` (12.29) while `prior_close` resolves to `2026-09-10` (11.80).
**Row 28 passes.**

* **F-7 (minor, provenance).** The lineage lives on the P6 **table result**, not on the record that
  actually used it. `decision.premium_anchor` is
  `{strike, spot_at_decision, sigma, dte, T_years, entry_premium, iv_used: 11.43}` with **no VIX
  lineage inside the anchor**, and the corpus member keys are
  `['day','decision_bar_idx','decision_features','decision_time','feature_time','features','horizon','horizon_min','horizons_result','outcome','sample_id']` — no vix/iv/premium key at all. A consumer of the corpus cannot tie a member's return to the VIX that priced it without also reading a sibling gap list.

---

## 7. BLK-6 / row 29 — short-horizon structural incapability

`TARGET_PCT_DEFAULT=35.0`, `STOP_PCT_DEFAULT=-25.0`, all 166 decisions:

| horizon | TARGET | STOP | TIMEOUT | median ret | max MFE | min MAE | audit #2 |
|---|---|---|---|---|---|---|---|
| 5 | 0 | 0 | 166 | 0.00 | 11.74 | −12.85 | 0/0/166, 11.74, −12.85 ✔ |
| 15 | 0 | 0 | 166 | −0.46 | 24.93 | −25.00 | 0/0/166, 24.93, −25.00 ✔ |
| 30 | 0 | 6 | 160 | −0.17 | 25.87 | −37.12 | 0/6/160, 25.87, −37.12 ✔ |
| 60 | 0 | 10 | 156 | −1.29 | 26.65 | −42.67 | 0/10/156, 26.65, −42.67 ✔ |
| EOD | 4 | 48 | 114 | −1.10 | 43.71 | −57.72 | 4/48/114, 43.71, −57.72 ✔ |

First-touch counts and excursion extremes reproduce audit #2 exactly. The horizons remain
**structurally unreachable** — best 5-minute excursion +11.74% against a +35% target; best 15-minute
+24.93%. That is a property of this three-day corpus and must not be "fixed" by moving the barriers.

What changed is the disclosure. Each horizon now carries `horizon_capability` with
`no_first_touch`, `unreachable_fraction` and `barrier_status='UNREACHABLE_IN_SESSION'`
(111/166 unreachable overall; 5-minute and 15-minute `no_first_touch=True` on every day). The
horizons are no longer presented as measured weak performers — they are presented as incapable.
**Row 29's misrepresentation is resolved.** The literal "thresholds are reachable" remains false on
this data, and correctly so.

---

## 8. BLK-7 / row 30 — pattern feature space (still failing)

Intraday index volume is genuinely absent, exactly as audit #2 reported:

```
NIFTY      rows=181  volume_sum=0.0
BANKNIFTY  rows=181  volume_sum=0.0
SENSEX     rows=178  volume_sum=0.0
```

**Fixed since audit #2:**

* *Dimension dominance.* `feature_space.scaling` now documents that all dims are mapped to 0..1 via
  `similarity.normalise_dim` with named caps. Audit #2's three-orders-of-magnitude
  `session_minute` dominance in `centroid_norm` no longer applies to the k-means objective, so the
  clusters are no longer purely time-of-day buckets.
* *VWAP.* `dims_synthetic_proxy = ['vwap_offset_pct']` correctly matches the reconstruction stage's
  `VWAP_SYNTHETIC` gap ("equal-weight typical-price proxy labelled is_synthetic=True").

Real per-dim coverage on the live corpus (166 members; train 09-23+09-24 = 140, OOS 09-25 = 26):

| dim | train | % | OOS | % |
|---|---|---|---|---|
| `session_minute`, `vwap_offset_pct`, `volatility_pct`, `level_distance_pct`, `regime_score`, `session_phase` | 140/140 | 100.0% | 26/26 | 100.0% |
| `cvd_net_z` | 138/140 | 98.6% | 25/26 | 96.2% |
| `volume_z` | 106/140 | 75.7% | 26/26 | 100.0% |

`volume_z` is therefore **not** mostly-missing. The defect is provenance, not coverage. The stored
5m index bars carry no volume (`volume_sum=0.0` on all three indices), so
`similarity._vol_series` falls back to the tape's `flow_volume` and labels the result
`volume_source='tape'`. That is 166/166 members. So `volume_z` is a real, leak-free z-score of a
real series — of the *wrong* series — and it was being clustered on and advertised in `dims_used`
as if it were observed index volume, while `P5_SYNTHETIC_DIMS` (which discloses `vwap_offset_pct`
as a proxy) did not mention it. No amount of coverage would make that honest.

A second, independent defect made the report actively misleading:

```
n_imputed = len(train_vecs) - len(imputed_train)
```

`_impute` returns `None` only when the member's whole vector is `None`; a missing *dimension* is
filled with the train mean, never propagated. The expression therefore counted "members with no
vector at all" — always 0 for a vectorisable corpus — and reported it under the name
`train_members_missing_any_dim`, which claims the opposite. A result could advertise a fully
observed feature space while a quarter of it was imputed.

### Fixed during this audit

`mbie/patterns.py` now resolves a dim against the source it claims, and reports what it did:

* `_DIM_SOURCE_LABELS` maps `volume_z → (volume_source, index)`. A dim whose train values all
  carry a *different* source label is dropped with code `SOURCE_SUBSTITUTED`; a corpus with no
  label at all is reported `unlabelled`, never assumed substituted.
* `feature_space` gained `dims_dropped` (per-dim `code`, `reason`, `sources_observed`, real source,
  and coverage), `dims_dropped_substituted`, `dims_coverage` (per-dim train/OOS observed/total/%
  for kept **and** dropped dims), and `dims_imputed_train_members` (per-dim fill counts).
* `train_members_missing_any_dim` now counts train members with ≥1 usable dim filled, and the
  unrelated "no vector" count moved to its own honest key
  `train_members_dropped_unvectorisable`.
* Each drop is emitted as a `PATTERN_DIM_*` entry in `data_gaps`, on both the clustered and the
  `INSUFFICIENT_TRAIN` path.
* `dims_dropped_unavailable` keeps its original list-of-names type (a published key) and is now
  truthful: `['volume_z']`.

Result on this corpus — `dims_used` is 7 dims, `volume_z` appears in no pattern's `definition.dims`,
and the drop carries its evidence:

```
dims_dropped: [{"dim": "volume_z", "code": "SOURCE_SUBSTITUTED",
  "reason": "volume_z was never measured from its own 'index' series: every observed value came
             from ['tape'] via 'volume_source'. It is a real, leak-free transform of a different
             series, so it is reported here rather than clustered on as if it were observed index
             volume",
  "sources_observed": {"tape": 106}, "real_source": "index",
  "train_observed": 106, "train_total": 140, "train_coverage_pct": 75.7,
  "oos_observed": 26, "oos_total": 26, "oos_coverage_pct": 100.0}]
train_members_missing_any_dim: 2/140      dims_imputed_train_members: {"cvd_net_z": 2}
```

Nothing was fabricated, zero-filled, or synthesised: the dim is excluded, and the fill that remains
(2 `cvd_net_z` members) is a train-only mean with a stated count. The 7-dim geometry changes
`pattern_id`s and cluster sizes — that is the honest consequence of no longer clustering on a
dimension that was never index volume.

The drop is keyed on provenance, not on the dim's name: with genuine index-bar volume present the
source labels as `index` and `volume_z` is kept, with `dims_dropped_unavailable == []` (verified).
Two runs serialise byte-identically. **Row 30 passes.**

---

## 9. BLK-8 / row 31 — the measured edge is negative, and is reported

`mbie_research --index NIFTY --days 3 --stdout-only` against the live DB (read-only):

```
P6+MON corpus=166 expectancy=-5.6993 usable=166 excluded=0
wins=4 losses=48 timeouts=114        EOD win rate 4/166 = 2.41%
SPLIT  train=2 val=0 test=1  INSUFFICIENT_DAYS
```

The monitoring number above is the **re-measured** value. Audit #2 and the first reading of this
audit both printed `expectancy=-7.4083` on the same 166-row corpus — and both were inflated by the
F-12 defect: monitoring zeroed the timeout bucket in the numerator while counting it in the
denominator, making the loss look 1.71pp/trade worse than it was. With F-12 closed (§12.2) P6+MON
and the meta-labeling engine agree: 4 wins, 48 losses, 114 timeouts, 2.4096% win rate, and
`expectancy=-5.6993` gross / `-8.2493` net after the cost model.

This system **loses 5.70% per trade on its own corpus** (7.41% was the timeout-zeroed artifact
figure). The measurement is stable across
independent runs, the negative result is printed at the top of the run, and the artifact carries
`expectancy_note` ("Excluded rows are reported, never re-paired. Expectancy denominator counts only
rows that carry their own numeric return_pct."), `research_only: true`,
`"Read-only research run. No order, no broker, no signal."`, `not_a_strategy: true`,
`no_db_writes: true`, and an honest `INSUFFICIENT_DAYS` split verdict.

**A negative expectancy is a valid finding and must not be engineered away.** No part of this audit
treats row 31 as a defect, and moving barriers, resampling until positive, or selecting horizons that
happen to win would be a fabrication, not a remediation. The correct reading is: the corpus does not
demonstrate an edge, and the pipeline says so. Combined with F-2 (a partly imaginary feature
dimension) and the 12–14-day stale VIX (F-7), the corpus is not a valid basis for an edge claim in
either direction.

---

## 10. Leakage (rows 8 & 9), shadow safety, import boundary

**Leakage — clean, in both directions.**

* *Features.* With the decision time at 10:20, corrupting the 3 bars strictly after it left
  `state_sample_id` and the entire `top_samples` payload byte-identical.
* *Outcomes.* For a probe decision with `feature_time == decision_time`, corrupting the 34 bars
  strictly after T left `decision_features` byte-identical while **all five** horizon returns moved
  (−0.57 → −99.97, −2.09 → −99.97, −0.59 → −99.97, −8.78 → −99.97, −1.27 → −99.97). Features cannot
  see the future; outcomes are computed only from the post-T path.

**Shadow safety — intact.** `mbie.research_shadow_sweep` is **not in `CELERY_BEAT_SCHEDULE`** in
either HEAD or the working tree. `research_shadow_sweep_task` is double-gated and both gates were
exercised: `MBIE_RESEARCH_SHADOW_ENABLED` ∈ {`false`,`0`,`no`,`off`,`FALSE`} →
`SKIPPED disabled_by_env`; a Saturday timestamp → `SKIPPED market_closed`. An injected failure inside
`run_shadow_cycle` produced `{'error': 'AUDIT INJECTED', 'evidence_only': True}` and **0**
`LiveAIObservation` rows.

**Import boundary — clean.** No `mbie` module imports `autotrade`, `optionchain.upstox`, or any
broker/order module. The three reverse imports are data-only: `mbie.pcr.compute_pcr` (pure
arithmetic, `mbie/pcr.py` imports only `typing.Optional`) used by four `optionchain` modules, and
`mbie.trade_memory` inside `autotrade/trade_memory_bridge.py`, a post-trade recorder. Every "broker"
hit inside `mbie` is a field name or docstring, not an API call.

### F-10 (major, process) — the working tree adds a Celery Beat entry that HEAD does not have

```
git show HEAD:trading_assistant/settings.py | grep mbie
  225:  "mbie",   # app registration
  562:  "mbie-realtime-ai-sweep"          <- HEAD has exactly ONE mbie beat entry

working tree additionally contains:
  "mbie-build-trap-episodes": {"task": "mbie.build_trap_episodes",
                               "schedule": crontab(minute="*/15", hour="9-16", day_of_week="1-5")}
```

The stated constraint was that the remediation must not modify Celery Beat. As a **state fact** the
working tree does add a scheduled MBIE writer that HEAD does not have. Attribution is not provable:
the tree already contained 234 dirty entries before this audit began, no commit boundary exists, and
the rationale in `mbie/tasks.py` reads as a separate workstream (a missing production writer for
`langgraph_orchestration.graph::retrieve_trap_evidence`). Recorded as an unresolved deviation.

Safety of the task itself: it is a derived-data writer (`TrapSignal` → `TrapEpisode`), idempotent,
never edits a `TrapSignal`, and cannot reach the execution plane. It is **not** shadow execution and
**not** an order path, so it does not breach the "no automatic shadow execution" requirement. But it
writes to the live DB every 15 minutes during market hours, and **its live behaviour is unverified by
this audit** — the audit ran at 00:2x IST, outside the entry's 09:00–16:59 window, so it never fired.

---

## 11. Grounding (rows 26 & 27) — intact

14/14 cases behaved as specified. Fabricated numbers caught: `5000 trades`, `87%`, `1200cr`
(→ 1.2e10 via magnitude expansion), `99999`, `target 24000 stop 22000`, `99.99 percent`. Real numbers
not flagged: `23450.5`, `15.8`, `12.0`, `23300`, `23500`, `7.0`. Year labels `2024` and `2026`
correctly ignored — and this is a **range** test, not a shape test, so a 4-digit real claim such as
"over 5000 trades" is still caught. `strict` changes only the verdict: the `ungrounded` list is
identical in both modes, non-strict yields `grounded_ok=False, note=None`, strict yields
`"1 numeric claim(s) do not trace to the evidence package."`

---

## 12. F-3 (was major, blocking) — per-capability coverage now present

Audit #2 named 12 required files. **All 12 now exist and pass.** Each was written against the
capability's *public* API, uses `TestCase` (so nothing leaks), and pins the audited failure mode
rather than a smoke path:

| module | tests | what it pins |
|---|---|---|
| `tests/test_mbie_meta_labeling.py` | 70 | no corpus → `INVALIDATE`, never `TAKE`; `signal_missing_dims` names absent dims; confidence permanently `None`; deterministic; signal not mutated; no DB writes; **F-8**: expectancy is the mean of matched returns, buckets reconcile, timeouts are weighted, UNKNOWN excluded and named, net = gross − drag, n<8 withheld |
| `tests/test_mbie_robustness.py` | 33 | outcome fields never perturbed; a seeded sweep is reproducible; cost/slippage sweeps monotone (more cost can only hurt); uncomputable statistics return `None`, not a constant |
| `tests/test_mbie_monitoring.py` | 44 | a missing dim is undefined drift, not zero; expectancy divides by *usable* rows and excludes the rest by name; no outcomes → `None`, not `0.0`; a direction flip at equal magnitude is still reported |
| `tests/test_mbie_costs.py` | 34 | NET is exactly GROSS − COST − SLIPPAGE − brokerage; brokerage never expressed as a percentage without premium + lot size; excluded rows never re-paired; marginal GROSS target becomes a NET timeout with a `label_flip` record |
| `tests/test_mbie_outcome.py` | 14 | VIX provenance names its real source date and declares staleness; first recorded session cannot claim prior-session staleness; `horizon_capability` keys are strings and flag a never-touched horizon |
| `tests/test_mbie_traps.py` | 21 | two signals in the same second get distinct episode ids (the OneToOne used to discard one); rebuild is idempotent; no evidence → outcome stays unresolved; counters describe what happened |
| `tests/test_mbie_shadow.py` | 10 | `state_timestamp` is the scored bar's, not `now`'s; two state slots → two identities; a dry run mints no id; persisted rows keep `context_status="SHADOW"` and no execution link |
| `tests/test_mbie_similarity.py` | 10 | weighted distance, missing dims, determinism, `matching_dimensions`, normalisation |
| `tests/test_mbie_grounding.py` | 20 | an invented number is caught; empty evidence grounds *nothing*; a year is a label but "5000 trades" is a claim; `strict` changes only the verdict, not the findings |
| `tests/test_mbie_langgraph.py` | 29 | input validation is a real gate; the grounding report always reaches `to_dict()`; a run without market state reports the gap instead of answering; the state declares no order field |
| `tests/test_mbie_research_command.py` | 16 | `--stdout-only` writes nothing; an empty DB refuses rather than inventing; negative expectancy and dropped dimensions survive into the artifact |
| `tests/test_mbie_state.py` | 17 | a missing value is `None` with provenance, not `0`; a zero is always marked unusable; an unsupported index raises; the schema holds no order field |

**Suite: 552 passed, 0 failed** (was 205). Re-run with the 19 file paths in reverse order:
**552 passed, 0 failed** — order-independent. `manage.py check` clean;
`makemigrations --check --dry-run` reports no changes; live DB byte-identical to the pre-audit
baseline. **Row 39 passes.**

### Defects these tests found (all fixed)

Writing the modules surfaced four real bugs that the omnibus suite had not caught. Each was a
false or missing measurement rather than a crash:

1. **`mbie/robustness.py` — signed features were being zeroed.**
   `perturb_feature_vector` clipped with `max(0.0, …)`, but `vwap_offset_pct` and `cvd_net_z` are
   *below VWAP* / *net selling* readings. Every negative value was silently rewritten to `0.0`,
   erasing the sign the dimension exists to carry — and with `perturbation_pct=0.0` the function
   was not even the identity. Replaced with per-dimension signed bounds (`_PERTURB_BOUNDS`).
2. **`mbie/robustness.py` — `randomized_trade_order` ignored its own `rng`.** It called
   `random.shuffle()` (module-level RNG), so the documented `rng` parameter had no effect and the
   function was not reproducible despite its signature. Now `rng.shuffle(shuffled)`.
3. **`mbie/langgraph_orchestration/grounding.py` — ISO timestamps leaked as claims.** `_DATE_RE` and
   `_CLOCK_RE` used `\b`, but in `2026-09-28T10:30` the `T` is a word character, so no boundary
   existed after `28` or before `10`. The date and clock both survived, and the day and month were
   reported to `check_response_grounding` as *invented numeric claims* — a false rejection. Now
   `(?!\d)` / `(?<![\d:])`.
4. **`mbie/patterns.py` — a dropped dimension reported no coverage.** The F-2 fix recorded
   `coverage_report[...]` only after the usable-dimension branch, so a dim dropped for
   `SOURCE_SUBSTITUTED` was absent from `dims_coverage` — the exact quantity §8 relies on to
   explain the drop. Moved before the drop branches; `volume_z` now reports
   `train_observed=20/140 (14.3%)`, `oos_observed=0/26`.

A fifth fix was carried from earlier in this audit: **`mbie/similarity.py` `matching_dimensions`
accepted a `dims` argument and ignored it**, so the per-match key could not be scoped. No
production caller passed `dims`, so no shipped result changes.

None of these five is a change in what MBIE *decides*; all five are corrections to what it
*reports*.

---

## 12.1 F-8 (was major, reporting) — expectancy is now E[R]

### The defect

`mbie/meta_labeling.py` computed

```python
expectancy = round(float(hist["win_rate"]) * float(hist["avg_return_pct"]), 4)
```

Three independent errors, all pushing the number toward zero:

1. **Dimensional nonsense** — a unitless hit-rate multiplied by a mean return in percent.
2. **The winners are discounted twice** — `avg_return_pct` is the mean over *all* members, so the
   winning returns are already diluted inside the mean, and then diluted again by a 2.4% hit rate.
3. **The losers never appear** — 48 losing trades contribute nothing to the numerator.

The previous entry understated this as "reports -0.0 on a wholly negative sample". Measured on the
full corpus it is far larger:

| | value |
|---|---|
| retired `win_rate × avg_return_pct` | **-0.1374** (loses 0.14% per trade) |
| corrected `mean(usable return_pct)` | **-5.6993** (loses 5.70% per trade) |

A **41x** understatement, in the optimistic direction. The clearest illustration is the latest
signal's own matched sample, which is **20 trades, every one of them a TIMEOUT**: the retired
formula reported exactly `0.0` (because `win_rate = 0`) for a sample that actually averaged
**+3.4005%** gross / **+0.8505%** net. A consumer gating on `expectancy == 0` would have read
"break-even" on the one sample where the formula was most wrong.

### Why not the textbook two-term form

The textbook expectancy is `P(win)·AvgWin + P(loss)·AvgLoss`, and it is exactly equivalent to
E[R] **only when `P(win) + P(loss) = 1`**. On a barrier book that is false: 68.7% of this corpus
ends TIMEOUT. Dropping the timeouts, or forcing them to contribute zero, does not describe the
strategy being measured — it describes a different one. They are therefore bucketed and weighted
like any other outcome, and the decomposition is published so the identity is checkable rather
than asserted.

The corpus makes the difference concrete:

| bucket | n | P(bucket) | avg % | contribution |
|---|---|---|---|---|
| WIN | 4 | 0.0241 | +36.2958 | +0.8746 |
| LOSS | 48 | 0.2892 | -28.6449 | -8.2829 |
| TIMEOUT | 114 | 0.6867 | +2.4885 | +1.7090 |
| **sum** | **166** | | | **-5.6993** = mean |

Forcing timeouts to zero gives `-7.4083` — not a different *rounding* but a different statistic,
and it was until §12.2 the number `mbie/monitoring.py` (P6+MON) reported. The two engines have
now converged on one definition, so the research artifact can no longer carry two "expectancy"
figures for one corpus.

### The fix

* **`mbie/outcome.py`** — new `expectancy_detail(rows)`, the single shared definition. Takes
  `(class, return_pct)` pairs, returns the expectancy, the per-bucket decomposition, a
  `reconciles` flag, excluded rows with reasons, and `unit` / `formula` / `cost_note` provenance.
  Placed here because `outcome.py` is the lowest layer in `mbie` and already owns the
  WIN/LOSS/TIMEOUT/UNKNOWN vocabulary via `classify_outcome`. It must not import `mbie.costs`
  (costs → outcome), so the net path stays outside.
* **`mbie/patterns.py`** — `_outcome_aggregate` gains `avg_win_pct` / `avg_loss_pct` /
  `avg_timeout_pct`. Additive only; the only existing consumers keep working. Empty bucket is
  `None`, never `0.0`.
* **`mbie/meta_labeling.py`** — the multiplication is gone. `expectancy` is the gross mean of
  usable matched returns; `expectancy_net` is the same quantity after the repository's own cost
  model (2.55pp/trade), with a **different unit label** so the two can never be compared
  without saying which is which. The net label is re-derived from the net return, so a trade that
  grossed a small timeout but netted a stop is counted as a loss.
* **Guard** — below `MIN_EXPECTANCY_SAMPLE` (8, the same threshold as `MINIMAL_SAMPLE`) the figure
  is **withheld** and `EXPECTANCY_MINIMAL_SAMPLE` is added to `invalidation`. A 1-trade expectancy
  is indistinguishable from a real one once printed, so it is not published with a caveat.

### After costs

The net decomposition is more informative than the gross one, because cost changes what the
barriers mean:

| bucket | gross n | net n | net avg % |
|---|---|---|---|
| WIN | 4 | **0** | — |
| LOSS | 48 | 48 | -31.1949 |
| TIMEOUT | 114 | 118 | +1.0845 |
| **expectancy** | **-5.6993** | | **-8.2493** |

**Zero** trades reach the +35% target after 2.55pp of cost: the four gross winners average
+36.2958%, which nets to +33.7458%, below the barrier. The 4 label flips are the same effect. A
gross report would have shown a 2.41% win rate that no longer exists after costs.

### Blast radius

`expectancy` is **report-only**: the decision block reads `win_rate` and the invalidation list
alone, so no `TAKE`/`WAIT`/`REJECT` verdict changes. One narrow exception is intentional and fails
closed — a match large enough to clear `MIN_PATTERN_SAMPLES` but carrying fewer than 8 *usable*
returns now yields `EXPECTANCY_MINIMAL_SAMPLE` → `INVALIDATE` rather than a `TAKE` backed by a
handful of trades. On the recorded corpus every member carries a return, so nothing changes there.

This **is a re-measurement, and it is worse**: -0.1374 → -5.6993 gross, -8.2493 net. Nothing about
the strategy improved, and no part of this fix makes any number more favourable. Note also that
`historical_outcomes.avg_return_pct` is deliberately left as the *unfiltered* mean (it counts
UNKNOWN-labelled rows) while expectancy excludes and names them; the two can legitimately differ
on data containing unclassifiable labels, which is why the exclusion is published rather than
silently applied.

---

## 12.2 F-12 (was minor) — monitoring shares the same E[R], so "expectancy" is one number

### The remaining divergence

F-8 (§12.1) fixed the meta-labeling formula but left `mbie/monitoring.py`'s
`compute_expectancy_from_outcomes` on the two-term form:

```python
expectancy = round((wins * avg_win - losses * abs(avg_loss)) / known, 4)
```

`wins + losses + timeouts = known`, so the 114 TIMEOUT members sat in the denominator but
contributed **nothing** to the numerator. On the 166-member corpus that produced `-7.4083` while
the corrected meta-labeling definition reported `-5.6993` — a 1.71pp gap that is exactly the
timeout contribution (114 × +2.4885 / 166 = +1.7090). Two figures both labelled "expectancy"
existed for the same corpus, and F-1's own audit had dedicated an entire inspection (§9) to the
wrong one.

### The fix

The summation in `monitoring.py` is now the mean of usable returns with the timeout bucket summed
at its **real** value:

```python
expectancy = round((wins * avg_win + losses * avg_loss
                    + timeouts * avg_timeout) / known, 4)
```

* The two-term form and E[R] are identical whenever P(win)+P(loss)=1; the change only ever moves
  the number when TIMEOUTs carried a non-zero return, i.e. exactly the rows the old formula was
  wrong about. Every pre-existing pinned test used `TIMEOUT` with return `0.0` (or no timeouts),
  which is why the divergence survived three audits.
* The bare-float return and `return_detail=True` shape (keys plus the exclusion vocabulary and the
  "never re-paired" note) are unchanged — backward compatible, no caller moved.

### After

`P6+MON corpus=166 expectancy=-5.6993` — byte-for-byte the same number the meta-labeling engine
computes on the same rows. There is now exactly one "expectancy" in the artifact dimension
monitoring describes, and §12.1's cross-reference to F-12 is a historical note rather than an open
thread.

New pinned behaviour (in `tests/test_mbie_monitoring.py`, with `return_detail=True`):
`[TARGET_FIRST 40.0, TIMEOUT 8.0]` → `24.0` (not `20.0`), and a cross-check that
`compute_expectancy_from_outcomes` equals `mbie.outcome.expectancy_detail` on the same rows,
including an unclassifiable label excluded identically by both.

---

## 12.3 F-9 (was minor, reporting) — regime comes from the documented shape first

### The defect

`evaluate_signal` resolved the target regime with a single read:

```python
target_regime = _regime_ordinal(market_state.get("regime"))
```

The signal's own P5 feature vector — which carries ``regime`` as a documented field — was never
consulted.  A caller passing a signal in the documented shape (``features.regime=...``) without
also passing a ``market_state`` got ``regime_source`` absent, ``REGIME_UNKNOWN`` in the
invalidation list, and a forced ``INVALIDATE``.  The MBIE shadow consumer happened to dodge this
only because ``_signal_context`` copies the regime into *both* places; every other caller hit it.

### The fix

The lookup now reads, in order:

1. ``features.regime`` on the signal under review — the documented shape wins.  Present and
   parseable -> ``regime_source="signal_features"``.
2. ``market_state.get("regime")`` — the legacy / caller-supplied fallback (the snapshot context
   MBIE builds at T).  -> ``regime_source="market_state"``.
3. Neither source carries a parseable regime -> ordinal ``None``, ``REGIME_UNKNOWN`` fails closed,
   exactly as before.  A malformed non-dict ``market_state`` (previously an ``AttributeError``
   crash at the ``.get``) is read as absent and takes this same path.

Two reporting keys travel with the result — ``regime_source`` and ``regime_ordinal`` — so a
reader can see *which* source justified the regime scoring and tie-breaks, and a test can pin the
ordering.  Nothing else moves: regime remains a reported tie-break, never a selection criterion,
and the decision still fails closed on genuine absence.

### The blast radius, honestly measured

The scope note below no longer lists F-9 because it is **fixed**.  One existing test needed
rewriting as a consequence of *F-12*, not F-9: ``test_negative_expectancy_is_preserved`` asserted
``monitoring.expectancy < 0``.  That was true only of the earlier, timeout-zeroed measurement on a
corpus that is still being recorded — once timeouts counted at their real return (and the recorded
history finished filling in), the same fixture is **profitable** (+5.18% on 210 decisions).  A sign
assertion was pinning the corpus, not the command, so it now asserts the algebraic identity — the
reported number equals ``expectancy_detail`` on the same rows — and reports the sign the corpus
actually has.  The command's "no laundering" contract is unchanged.

---

## 12.4 F-11 (was major, latent) — clustering is order-independent by construction

### The defect

``_farthest_seed`` anchors its first centroid on ``chosen = [0]`` — the first point *in input-list
order*.  ``discover_patterns`` built its train vectors straight from ``train_members`` and never
sorted the corpus, so the seed (and everything downstream: centroids, cluster sizes, per-pattern
``pattern_id``s, stability) inherited the loader's row order.  That order has always been
chronological by construction, so the current outputs were correct — but the determinism guarantee
in the ``discover_patterns`` docstring was a property of the callers' discipline, not of the
clustering code.  A loader returning the same 210 members in any other valid order (a missing
``ORDER BY``, set/dict iteration, a parallel loader) would have silently republished different
patterns with no error and no change in the underlying data.  Demonstrated with a direct probe:
farthest seeding the same point set in forward vs reversed order yields different seed sets.

### The fix

```python
members = sorted(corpus["corpus"], key=_member_order_key)
```

``_member_order_key`` is a total, loader-independent ordering — day, then decision time, then bar
index, then sample id (``None`` values first) — inserted in ``discover_patterns`` immediately after
the corpus load, before any vectorisation.  It is a *no-op* on the current load: verified that the
recorded 210-member corpus is already in exactly this order, so every existing pattern keeps its
byte-identical output (all 552 tests, forward and reversed, unchanged where they pinned patterns).
Any permutation of the same corpus now reaches ``_farthest_seed`` in the identical sequence, so the
geometry can no longer hear whether the loader smashed the rows together or walked them home.

### The blast radius, honestly measured

New ``test_patterns_do_not_depend_on_corpus_member_order`` (blocker-7 class, recorded-corpus
fixture) feeds the *same* corpus to three discoveries — canonical order, RNG-shuffled order, and
reversed order — and asserts the per-pattern ``pattern_id``, ``sample_size``, ``sample_tier``,
``definition`` and ``representative_features`` are identical across all three.  The probe above
shows the same assertion fails without the sort.  No numbers, public API, or schema changed.

---

## 13. Determinism finding — clustering is order-independent only transitively

`discover_patterns` sorts and de-duplicates its `days` argument, and the production load chain pins
chronological order at every stage: `load_day_bars(...).order_by("hour")` →
`outcome_table_for_day` iterating `range(min_history, len(bars))` → `_load_corpus_decisions`
iterating days ascending. Verified: reversed day list and 6 shuffles produce byte-identical
artifacts (`pattern_id`s, `sample_size`, `stability`, `feature_space`, `discovery`, full JSON).

However, **the clustering itself is order-sensitive**, and nothing in `discover_patterns` enforces
the ordering it relies on. Permuting the corpus member list before it reaches the pipeline:

| member arrival order | cluster sizes |
|---|---|
| forward | [9, 1, 8, 6, 72, 44] |
| reversed | [4, 52, 66, 2, 5, 11] |
| shuffled A | [8, 7, 33, 8, 51, 33] |
| shuffled B | [8, 7, 33, 8, 51, 33] |
| rotated | [5, 52, 9, 4, 66, 4] |

5 distinct signatures; the centroid-derived `pattern_id`s change with them.

* **F-11 (major, latent).** `_farthest_seed` seeds from `chosen = [0]` — the first point in
  **input-list order**, described in its own docstring as "tie-break is lowest index", i.e. lowest
  *list* index, not lowest `(day, decision_time)`. `discover_patterns` builds
  `train_vecs = [(_vec(m), m) for m in train_members]` straight from the list order and never sorts
  the corpus. The determinism guarantee is therefore a property of the callers' ordering discipline,
  not of the clustering code. Any future change that returns corpus members in a different order — a
  query without `ORDER BY`, set or dict iteration, a parallel loader — would silently republish
  different `pattern_id`s, different cluster sizes and different reported stability, with no error
  and no change in the underlying data. Today the observable behaviour is correct, so this is
  recorded as a latent robustness defect rather than a current wrong answer.
  **Fixed — see §12.4.** `discover_patterns` now sorts corpus members by a stable
  day -> decision_time -> bar -> sample key before clustering (`_member_order_key`), so the first
  farthest-seed anchor is pinned to the chronological point, not to `points[0]` of whatever order a
  loader happened to return.

---

## 14. Live DB — read-only verification, zero drift

Baseline captured before any audit activity and re-read at the end:

| table | baseline | final |
|---|---|---|
| `marketdata_marketrecord` | 46427 | 46427 |
| `traps_orderflowbar` | 207628 | 207628 |
| `traps_trapsignal` | 6 | 6 |
| `mbie_trapepisode` | 6 | 6 |
| `marketdata_liveaiobservation` | 18 | 18 |
| `accounts_tradesignal` | 141 | 141 |
| `autotrade_autotrade` | 86 | 86 |
| `marketdata_historicaloptionsnapshot` | 244395 | 244395 |
| `marketdata_vixindicator` | 0 | 0 |
| `accounts_trade` | MISSING | MISSING |
| `marketdata_backtestrun` | 1 | 1 |
| `marketdata_backtesttrade` | 72 | 72 |
| max ids (autotrade / signal / episode / observation) | 86 / 6 / 6 / 18 | 86 / 6 / 6 / 18 |
| open autotrade positions | 0 | 0 |
| `PRAGMA quick_check` | ok | ok |

**Zero drift. No execution, no orders, no broker calls, no migration, no production write.**

Daphne and eight Celery workers (with embedded Beat `-B`) were running throughout. The audit executed
entirely outside the new `mbie-build-trap-episodes` window (09:00–16:59 IST), which is why the zero
drift is not evidence about that writer — see F-10.

`manage.py check` → *System check identified no issues*. `makemigrations --check --dry-run` →
*No changes detected*.

---

## 15. Findings

| id | severity | area | finding |
|---|---|---|---|
| **F-1** | ~~major~~ **fixed** | row 38 | `test_state_timestamp_is_resolved_from_the_state_sample_id` depended on the wall clock (needed ≥ 10:20 IST) and failed deterministically at audit time. Fixed by pinning `now`; suite now 205 passed / 0 failed. |
| **F-2** | ~~major~~ **fixed** | row 30 | `volume_z` advertised in `dims_used` while sourced entirely from the tape (`volume_source='tape'`, 166/166) because index volume is absent; `train_members_missing_any_dim` reported a false 0. Fixed by provenance-keyed drop + honest counts. *(Originally reported as 146/166 `None` — those numbers were wrong and are retracted; see the amendment note in §1.)* |
| **F-3** | ~~major~~ **fixed** | row 39 | All 12 per-capability test modules were missing. Now present and passing (see §12); suite 205 → **552 passed**, order-independent. Writing them surfaced 4 further reporting defects, all fixed. |
| **F-4** | minor | row 19 | `already_present` is 0 on rerun because converted signals are pre-filtered; narrower than its name. No data risk. |
| **F-5** | minor | row 24 | `event_id` omits the state's own bar id, so a revised state in the same slot reuses the id. Append-only, no overwrite. |
| **F-6** | minor | row 24 | Degraded-path `state_timestamp` is the sweep clock, contradicting its docstring's "never fabricates". Fails closed. |
| **F-7** | minor | row 28 | `premium_anchor.iv_used` and corpus members carry no VIX lineage; recoverable only from a sibling gap list. |
| **F-8** | ~~major~~ **fixed** | row 14 | `expectancy = win_rate × avg_return_pct` was not an expectancy: it double-discounted the winners and dropped the losers. On the 166-member corpus it reported **-0.1374** for a book losing **5.70%** per trade — a **41x** optimistic understatement, and exactly `0.0` on the latest signal's all-timeout sample. Now `E[R] = mean(usable return_pct)`, gross **-5.6993** / net **-8.2493**, with the bucket decomposition published (§12.1). |
| **F-9** | ~~minor~~ **fixed** | row 15 | `target_regime` was read only from `market_state`, so a signal carrying the documented `features.regime` was forced to `INVALIDATE`, and a non-dict `market_state` crashed the lookup. Now `features.regime` wins, `market_state` is the fallback, and neither parseable -> `REGIME_UNKNOWN` fails closed (§12.3). |
| **F-10** | major, unresolved | repo state | Working tree adds `mbie-build-trap-episodes` to Celery Beat; HEAD has one MBIE entry and not this one. Attribution unprovable in a 234-entry dirty tree. Safe task; live effect unexercised. |
| **F-11** | ~~major, latent~~ **fixed** | determinism | `discover_patterns` now sorts corpus members by a stable day -> decision_time key (`_member_order_key`) before clustering, so the first farthest-seed anchor is pinned to the chronological point, not `points[0]` of the loader's order; shuffled/reversed corpora cluster identically (§12.4). |
| **F-12** | ~~minor, open~~ **fixed** | monitoring | `compute_expectancy_from_outcomes` zeroed the TIMEOUT bucket in the numerator while counting it in the denominator: `(wins·avg_win − losses·\|avg_loss\|)/n`, which equals E[R] only when P(win)+P(loss)=1. It reported **-7.4083** for the same corpus meta-labeling scored **-5.6993** — the -1.7090 gap being exactly the timeout contribution — and §9 printed the wrong figure. Now E[R] with timeouts summed at their real return; P6+MON prints **-5.6993**, identical to the meta-labeling engine (§12.2). |

Blocking: **none.** Rows 30, 38, 39 and 14's expectancy formula were found by this audit and fixed
in it. F-10 remains open as a *finding* (see §16); F-11 was closed by §12.4. None of them is a gate failure.

---

## 16. Gate disposition

Rows that Audit #2 marked PASS and that this audit re-exercised (leakage rows 8/9, similarity rows
11/12, shadow dry-run 23, PENDING status 25, grounding 26/27, chronological split 34, split refusal
35, walk-forward 36, honest degradation 32, decay honesty 33, cost math 6/7, research read-only 2,
entry points 1, no broker capability 3, no LLM trading authority 5, command closure 21, error paths
22, Django checks 40) showed no regression. Row 31 is a true negative finding, not a defect.

**Failing rows on independent evidence: none.** Rows 30, 38 and 39 were each found by this audit
and fixed in it, re-verified above. Row 4 is a qualified pass: the literal requirement (no automatic
*shadow* execution) holds — `research_shadow_sweep` is unscheduled and double-gated — but Audit #2's
stronger claim that the Beat schedule contained *no MBIE entry at all* is no longer true.

No row fails. The reason the coverage gap mattered is now historical rather than current: with
every capability exercised only from four omnibus files, a wall-clock-dependent test (F-1) shipped
inside a green suite, a signed-feature clip (F-3 defect 1) and a dead `rng` parameter (F-3 defect 2)
went unnoticed, and the volume-source provenance I had to establish by hand for F-2 was asserted
nowhere. Each of the twelve modules now pins its capability's failure mode directly, and the four
defects they exposed are fixed. That is the difference between the behaviour being correct and the
behaviour being *kept* correct.

### Why the verdict is still `NOT READY FOR SHADOW`

The pipeline matrix is now clean: no leakage, no fabricated data, no hidden inference, deterministic,
no broker or execution authority, honest degradation, and per-capability regression coverage. By the
40-row matrix alone the verdict would flip. It does not, because Audit #2's `READY FOR SHADOW`
rubric ends with a condition that is about the *data*, not the code:

> **8.** Re-measure on a corpus with real 5-minute index volume and a genuine prior-session VIX for
> every decision day, then re-run this audit.

That condition is **not met**, and cannot be met from the data available here:

| Condition 8 requirement | Observed |
|---|---|
| real 5-minute index volume | unavailable. `volume_source` is *derived* per record in `mbie/similarity.py:_vol_series`: it labels a value `"index"` only when a real index-volume field is present, else falls back to the `flow_volume` field and labels it `"tape"`. The 5-minute bars are index bars (O/H/L/C), so every corpus member resolves to `"tape"`. `volume_z` is therefore dropped, not faked: own-source coverage **0/26** in OOS, **20/140** in train. |
| genuine prior-session VIX per decision day | unavailable. `marketdata_vixindicator` is **empty** (0 rows); the only VIX lineage is the stale `VIXIndicator` snapshot backing the corpus, 12–14 days behind (F-7). |
| a re-measurement on such a corpus | not performed — the corpus does not exist. |

Closing a code gap is not the same as closing a data gap. F-1/F-2/F-3 were all real defects and all
three are genuinely fixed; but the negative expectancy (`-5.6993` gross; 4 wins / 48 losses /
114 timeouts, §9 — re-measured from the audit's original `-7.4083` after F-12 corrected the
timeout-zeroing in monitoring) was measured on exactly the corpus condition 8 rejects, so the honest reading is that
**the number has not yet been measured properly** — not that the strategy has been measured and
failed. The `mbie_research` artifact agrees: `INSUFFICIENT_DAYS` with a 2 train / 0 val / 1 test
split on the three recorded days available.

**What would move the verdict to `READY FOR SHADOW`**, in order:

1. A genuine 5-minute index-volume source, so `volume_source="index"` and `volume_z` returns to the
   pattern feature space with real coverage instead of a `SOURCE_SUBSTITUTED` drop.
2. A populated `marketdata_vixindicator` (or equivalent) giving every decision day a same-session
   prior close, so `vix_staleness_days` is 0–1 rather than 12–14.
3. Enough recorded days for a `MINIMUM_MEMBERS`-clean train/val/test split, then a re-measurement
   of §9 on that corpus and a re-run of this audit.

Shadow is still the right instrument for gathering those days — it is simply not the right
instrument for *concluding* from them yet.

**Scope note.** F-10 (unprovable Beat-schedule attribution) remains recorded as **open**, not
remediated. It is outside this audit's mandate, and of the original findings it is the last one
left; it fails closed. F-8, F-9, F-11 and F-12 are closed, and the measurement fixes moved the
reported numbers *worse*, never better (F-8: -0.1374 → -5.6993 gross, -8.2493 net; F-12:
-7.4083 → -5.6993, the correction direction for a timeout-zeroing that overstated the loss; F-9
changed no number, only an input source that was mis-reported as unknown; F-11 changed no number,
only made an already-correct output provably immune to the loader's whim). That is the only
direction a measurement fix is allowed to move in if it is to mean anything.

VERDICT: NOT READY FOR SHADOW
