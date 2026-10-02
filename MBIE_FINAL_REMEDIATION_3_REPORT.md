# MBIE Final Independent Acceptance Audit — Remediation 3 Report

**Source audit:** `MBIE_FINAL_INDEPENDENT_ACCEPTANCE_AUDIT_2.md` (33 PASS / 8 FAIL)
**Scope:** the 8 blockers the audit confirmed. Nothing else was redesigned.
**Live trading path touched:** **NO.** No broker adapter, execution engine, order
placement path, Celery Beat schedule, or broker API was modified.
**Date of verification:** 2026-09-27

---

## 1. Verdict summary

| # | Blocker | Verdict now | Runtime evidence |
|---|---|---|---|
| BLK-1 | Meta-labeling matched on a phase/regime bucket, not feature similarity; a non-dict signal raised `AttributeError` | **FIXED** | full feature vector → 20 matches, reduced vector → 0 matches; non-dict signal returns `INVALIDATE` / `NON_DICT_SIGNAL` |
| BLK-2 | `episode_id` keyed on `(index, trap_type, second)`; counters counted every call as `created` | **FIXED** | 3 signals in the same second → 3 distinct episodes, each linked to its own signal |
| BLK-3 | Shadow `state_timestamp` was `None`; `event_id` non-unique; `matching_dimensions` read under the wrong key | **FIXED** | timestamp resolved from the `MarketRecord` row; persisted matches carry `matching_dimensions` |
| BLK-4 | Regression suite failed only in isolation (raw SQLite seeding escaped the test transaction) | **FIXED** | 190 passed in 3 orders + repeat; no live DB drift |
| BLK-5 | VIX silently 12–14 calendar days stale | **FIXED** | per-decision `vix_provenance` reports source date, immediate prior session, staleness and `NO_PRIOR_SESSION_VIX` |
| BLK-6 | 5m/15m horizons produced **0** first-touch events across 332 decisions, all reported as `TIMEOUT` | **FIXED** | `barrier_status` per horizon + `horizon_capability`; 5m/15m `no_first_touch: true`, 111/166 unreachable all session |
| BLK-7 | `volume_z` fabricated as `0.0`; `session_minute` (0–375) dominated the k-means distance; proxy dimension unlabelled | **FIXED** | flat volume → `volume_z: None`; all 8 dims on 0–1; `session_minute` centroid now 0.0015–0.6181 (was 52.5–347.5) |
| BLK-8 | Measured edge is negative (win rate 2.41%, expectancy −7.4083%) | **RE-MEASURED — STILL NEGATIVE (honest)** | same corpus reproduces **−7.4083**, wins 4 / losses 48 / timeouts 114 exactly |

**Tally: 7 FIXED / 1 RE-MEASURED AND REPORTED AS NEGATIVE.**

**Not claimed: `READY FOR SHADOW`.** The measured edge is negative, 111 of 166
corpus decisions cannot reach either barrier within a trading day, and the VIX
input for the whole corpus is 12–14 days stale. This report does not assert an
edge claim in either direction.

---

## 2. What was deliberately *not* changed

Per instruction, the following were left exactly as they are. Each is a real
input, not a bug to tune away:

- **Outcome barriers** `TARGET_PCT_DEFAULT = +35%`, `STOP_PCT_DEFAULT = −25%`
  (`mbie/outcome.py`). They are a declared parameter of the design. BLK-6 is
  fixed by *reporting* that the 5m/15m horizons are degenerate, not by shrinking
  the barriers until events appear.
- **Cost model** (`mbie/costs.py`): 2.55% total drag (transaction + slippage),
  brokerage 0 by default. `NET = GROSS − COST − SLIPPAGE` unchanged.
- **VIX value**: a stale 12.29 from 2026-09-11 is still the value used. It is not
  replaced by an estimate. Only its lineage is now published.
- **`session_phase` / `regime_score`** are kept as clustering dimensions. They
  are ordinal, so they are normalised against their real range rather than
  deleted.
- **No threshold, weight, label, or seed was changed to move the edge.** BLK-8's
  number is unchanged to four decimal places, which is the proof.

---

## 3. Blockers in detail

### BLK-1 — meta-labeling selection and input validation

**Cause.** `evaluate_signal` selected historical matches by a phase/regime
bucket, so "similar" never meant similar in feature space. The same function then
called `existing_signal.get(...)` before validating the argument, and a non-dict
signal raised `AttributeError: 'str' object has no attribute 'get'` on the first
consumer (the market-state build).

**Change** (`mbie/meta_labeling.py`):

- Selection now calls the existing `similarity.score_target_vs_sample` over the
  corpus and ranks by descending score, exactly as
  `similarity.similar_states_from_features` does. No new scorer was written.
- Comparability is gated on **active dimension weight**, not an absolute score
  threshold. `META_MIN_ACTIVE_WEIGHT` is *derived* at import time from the
  engine's own `SIM_DIMENSION_WEIGHTS` (`_required_active_weight()`), so it
  follows the engine if the weights ever change instead of going stale. It
  evaluates to **4.8**.
- `META_MIN_SIMILARITY = 0.0`. The best score observed anywhere in a 142-sample
  corpus is 0.7587, so any fixed absolute bar would silently return zero matches
  for ordinary input. Rank-based selection with a comparability gate expresses
  "most similar among comparable" without inventing a number. A caller can
  raise it.
- Phase and regime are **tie-break and reporting context only**
  (`phase_aligned_matches`, `regime_aligned_matches`); they no longer select.
- A type guard runs as the first statement. Every later read goes through the
  validated `signal`. Malformed input returns
  `MBIE_decision: "INVALIDATE"` with `NON_DICT_SIGNAL`, and the feature path
  reports `NO_SIGNAL_FEATURES` or `SIGNAL_MISSING_FEATURE_DIMENSIONS` plus
  `signal_missing_dims` instead of raising or matching on nothing.
- `confidence` is `None` with `confidence_status: "NOT_COMPUTED"` and a note.
  No calibrated confidence model exists in this codebase; deriving one from an
  uncalibrated similarity score would fabricate precision.
- New result keys: `match_method`, `similarity_version`,
  `similarity_engine_version`, `similarity_min_score`, `similarity_top_k`,
  `similarity_scores`, `similarity_min_matched`, `similarity_max_matched`,
  `matched_dimensions`, `candidates_scored`, `candidates_above_threshold`,
  `candidates_below_active_weight`, `min_active_weight_required`,
  `signal_missing_dims`.

**Why rank-based, not an absolute floor.** An absolute floor would have to be
chosen to sit below the worst realistic score to return anything at all, at which
point it is not doing any work. The comparability gate is the part that carries
meaning: a 3-dimension signal cannot activate 4.8 of weight, so it resolves to a
different — and smaller — candidate set than a full signal instead of silently
matching on whatever it happens to carry.

**Runtime evidence.** Full feature vector → 20 matches. Reduced vector →
0 matches (`candidates_below_active_weight` accounts for the difference).

### BLK-2 — trap episode identity and task counters

**Cause.** `generate_episode_id` keyed on `(index, trap_type, second)`. A single
second can legitimately hold several distinct signals of the same type, so later
signals were returned as the first signal's episode and never received their own
row. Separately, `build_trap_episodes_task` counted *every* service call as
`created`, including the ones that found an existing episode.

**Change:**

- `mbie/traps/models.py`: the ID is now suffixed with the signal's own primary
  key (`..._S{pk}`), so it stays deterministic for a given signal (idempotency
  preserved) and distinct for every signal. Unsaved signals fall back to a stable
  digest of the distinguishing payload. `TrapEpisode.trap_signal` is a
  `OneToOneField`, so a collision silently discarded the extra signals — the
  reason this mattered.
- `mbie/tasks.py`: the episode ID is pre-checked before the service call, and the
  result now reports `created`, `already_present`, `id_collisions_collapsed` and
  per-signal `errors` with `status: "DONE_WITH_ERRORS"`. One failing signal no
  longer aborts the queue.

**Runtime evidence.** Three signals forced to the same `created_at` produce three
distinct episode IDs and three rows, each linked to its own signal. Pre-existing
episodes report as `already_present`, not `created`. A signal that raises is
recorded in `errors` and the remaining signals still convert.

### BLK-3 — shadow observation provenance

**Cause.** `similar_states_from_features` identifies the target bar by
`state_sample_id` and emits no timestamp, so `state_timestamp` was `None` on the
scoring path. The event ID was then built from that `None`, giving every
observation the same identity. `_top_matches` also read `matched_dimensions`
while the scorer writes `matching_dimensions`, so every persisted match reported
`None`.

**Change** (`mbie/shadow.py`):

- `_resolve_state_timestamp` looks the sample up and returns the bar's own
  `f"{row.date}T{row.hour}"`. Substituting the sweep's wall clock would be a
  different — and false — claim about when the state was observed. On the
  insufficient-history path there is no bar, and the sweep time is used and
  labelled as such via `event_type: INSUFFICIENT_EVIDENCE`.
- `_shadow_event_id` now includes index, state timestamp and the top sample ID,
  so the identity is distinct per observation and deterministic per state.
- `_top_matches` reads `matching_dimensions`.
- The evidence is scoped to the real top matches, not the whole candidate set.

**Runtime evidence.** With current-day bars seeded so the scorer actually runs,
`state_timestamp` equals the resolved `MarketRecord` row. With no current bars,
the timestamp is present and `event_type` is `INSUFFICIENT_EVIDENCE`. Every
persisted match carries a non-null `matching_dimensions`.

### BLK-4 — order-independent, transaction-safe regression suite

**Cause.** The seeder wrote directly to SQLite while the test transaction was
open, so the writes escaped `TestCase` rollback. Depending on which file ran
first, the same suite passed or failed.

**Change** (`tests/test_mbie_final_acceptance_remediation_2.py`): the source
database is opened **read-only** (`file:...?mode=ro`) and every insert goes
through the ORM (`bulk_create`) inside the test database, in `setUpTestData`.
The session-level seed cache that made seeding idempotent across the raw
connection was removed; per-class seeding is now self-contained.

**Runtime evidence.**

| Run | Result |
|---|---|
| acceptance → crosscheck | 92 passed (pre-B5–B7 checkpoint) |
| crosscheck → acceptance | 92 passed (pre-B5–B7 checkpoint) |
| `test_mbie_remediation_3.py` twice in one session | 72 passed |
| all MBIE files, forward | **190 passed** (twice, identical) |
| all MBIE files, reverse | **190 passed** |
| each file isolated | 32 / 60 / 44 / 39 passed |

`grep` confirms the only `sqlite3` use left in the test files is
`file:...?mode=ro` reads.

### BLK-5 — VIX lineage and staleness

**Cause.** `resolve_prior_day_vix` returns the most recent 1d row with a
non-null VIX, which on this dataset is **2026-09-11** while recorded sessions run
to 2026-09-25. Every decision on the 23rd–25th was priced off a value 12–14
calendar days old, with nothing on the result saying so. A prior-close lookup
that also matched `date=day` additionally mislabelled the same-day row as the
source of a prior-close value.

**Change** (`mbie/outcome.py`): `recorded_session_dates`, `prior_recorded_session`
and `vix_provenance`; `_table_result` publishes the provenance and the gap into
both the table and `data_gaps`. The source row is located with the *same*
predicate that produced the value, so the lineage is correct. A stale value is
not fabricated away — inventing a VIX for the missing session is not permitted —
but it can no longer be silent.

**Runtime evidence** (measured on the recorded data):

| Day | VIX used | Source | Immediate prior session | Sessions stale | Calendar days stale | Gap |
|---|---|---|---|---|---|---|
| 2026-09-23 | 12.29 | 2026-09-11 (1d) | none found | — | 12 | `NO_PRIOR_SESSION_CALENDAR` |
| 2026-09-24 | 12.29 | 2026-09-11 (1d) | 2026-09-23 | 1 | 13 | `NO_PRIOR_SESSION_VIX` |
| 2026-09-25 | 12.29 | 2026-09-11 (1d) | 2026-09-24 | 2 | 14 | `NO_PRIOR_SESSION_VIX` |

`NO_PRIOR_SESSION_CALENDAR` on the 23rd is honest: the immediately prior session's
5m bars are not in the recorded window, so the prior-session question cannot even
be asked. The session calendar comes from recorded bars, not a weekday guess.

### BLK-6 — degenerate horizons stated instead of hidden

**Cause.** At 5m and 15m the fixed +35%/−25% barriers produced **0 first-touch
events across 332 decisions**. Every row was a `TIMEOUT` — a label that reads
like "ran out of time" and is really "this configuration cannot ever fire here".
Option premium does not move 35% in five minutes.

**Change** (`mbie/outcome.py`): `_barrier_capability` adds, per horizon record:

`barrier_status`, `barrier_target_pct`, `barrier_stop_pct`, `session_mfe_pct`,
`session_mae_pct`, `barriers_reachable_in_session`

with four distinct statuses, because a timeout has three genuinely different
causes:

| Status | Meaning |
|---|---|
| `UNREACHABLE_IN_SESSION` | neither barrier is reachable even with the whole rest of the day ahead — a structural gap |
| `OUTSIDE_HORIZON_WINDOW` | the barrier *is* reachable today, just not inside this window — an honest short-horizon timeout |
| `FIRST_TOUCH` | the barrier was hit inside the window |
| `NO_PREMIUM_PATH` | no premium path at all, so reachability is unknowable |

`horizon_capability()` then aggregates per horizon with `decisions`,
`first_touch`, `timeout`, `unreachable_in_session`, `no_first_touch` (an exact
boolean) and `unreachable_fraction` (a plain ratio). No majority threshold is
applied — deciding what counts as "too degenerate to use" belongs to the consumer,
not to a constant chosen here. The existing `label` vocabulary is unchanged, so
downstream consumers are unaffected.

**Runtime evidence** (3 recorded days, 166 decisions):

| Horizon | Decisions | First touch | Timeout | Unreachable in session | `no_first_touch` |
|---|---|---|---|---|---|
| 5m | 166 | **0** | 166 | 111 (66.87%) | true |
| 15m | 166 | **0** | 166 | 111 (66.87%) | true |
| 30m | 166 | 6 | 160 | 111 (66.87%) | true |
| 60m | 166 | 10 | 156 | 111 (66.87%) | true |
| EOD | 166 | 52 | 114 | 111 (66.87%) | false |

The 55 decisions that are *not* unreachable all resolve to
`OUTSIDE_HORIZON_WINDOW` on 5m/15m/30m/60 and to `FIRST_TOUCH` on EOD — the same
decisions, correctly reclassified once the window is long enough.

### BLK-7 — honest, comparable clustering feature space

**Cause.** Three separate defects:

1. `volume_z` was reported as `0.0` when the source volume never varied — a
   fabricated "exactly average" reading that kept the dimension in the clustering
   space with no volume at all.
2. `_kmeans` minimised a *squared* Euclidean distance over **raw** values, while
   every dimension was scored through a cap. `session_minute` spans 0–375 and the
   rest run 0–1, so the audit measured centroids of 177.5 / 52.5 / 295.0 / 237.5
   / 347.5 / 115.0 for `session_minute` against `|0.0194| … |0.0538|` for every
   other component. The six "patterns" were time-of-day buckets, not structural
   regimes, and all six carried `sample_tier: MODERATE` and
   `stability: 0.1681`.
3. `vwap_offset_pct` comes from a documented proxy, and nothing said so.

**Change** (`mbie/similarity.py`, `mbie/patterns.py`):

- Flat volume → `volume_z = None`. The dimension is dropped from the vector
  rather than imputed with a fabricated value.
- `normalise_dim()` maps each dimension onto 0–1 through the engine's **existing
  named caps** (`SIM_TIME_CAP_MINUTES`, `SIM_VOL_CAP_PCT`, `SIM_VWAP_CAP_PCT`,
  `SIM_LEVEL_CAP_PCT`, 3-sigma for z-scores). No new scale was invented, so
  clustering and per-dimension scoring now agree on what a "large" difference is.
- `P5_SYNTHETIC_DIMS = ("vwap_offset_pct",)` is declared in one place and
  published in the result as `feature_space.dims_synthetic_proxy`, alongside a
  `scaling` description and train-only imputation values. The proxy is retained
  because it is leak-safe and documented, but it is no longer silently mixed in
  with measured dimensions. **A consumer that requires measured-only dimensions
  must drop this one** — the report states the dimension name rather than leaving
  it to be discovered.
- `session_minute`'s contribution to the distance is now bounded and comparable
  to every other dimension.
- Order and endpoint correctness was verified and pinned by test, including the
  six session-phase ordinal codes 0…5 which map to 0.0, 0.2 … 1.0 against the
  real phase count (a naive 0–1 clamp would have collapsed five of six phases
  onto one value and reintroduced the original degeneracy).

**Runtime evidence.** Same 3-day corpus, same 6 patterns, all 8 dimensions now on
one 0–1 scale:

| Pattern | `session_minute` centroid (audit: raw) |
|---|---|
| 1 | 0.2346 (52.5) |
| 2 | 0.5000 (115.0) |
| 3 | 0.6181 (177.5) |
| 4 | 0.4074 (237.5) |
| 5 | 0.0015 (295.0) |
| 6 | 0.0000 (347.5) |

Every dimension now carries comparable variance, so a cluster boundary can be
moved by a structural difference rather than by the clock.

### BLK-8 — expectancy re-measured on the same corpus

**No optimisation was applied.** The audit's own command was re-run in a test
database against the same corpus (`index=NIFTY days=3 end=2026-09-25 interval=5m
CE`), and the number is unchanged.

| | Audit | Remediation 3 re-measure | Change |
|---|---|---|---|
| corpus | 166 | 166 | — |
| expectancy | −7.4083 | **−7.4083** | none |
| wins | 4 | 4 | none |
| losses | 48 | 48 | none |
| timeouts | 114 | 114 | none |
| win rate | 2.41% | **2.41%** | none |
| excluded | 0 | 0 | none |

The engine's own robustness line reads:

> `gross win rate 0.0241 -> net 0.0; gross avg return -5.6993% -> net -8.2493%`

i.e. after the 2.55% cost drag **no winner survives net**. Expectancy −7.4083%,
gross −5.6993%, net −8.2493%.

**This is a finding, not a defect in the remediation.** Combined with BLK-6's
measurement — 111 of 166 decisions (66.87%) cannot reach either barrier within a
trading day, and 5m/15m cannot reach one at all — the corpus is not a valid basis
for an edge claim in either direction. The report states the negative result. No
threshold, weight, barrier, cost, or seed was moved to change it, which is
precisely why the re-measurement reproduces it to four decimal places.

The research command remains side-effect free: `LiveAIObservation` /
`TrapEpisode` / `TrapSignal` counts 0 → 0 across a full run.

---

## 4. Verification

| Check | Result |
|---|---|
| `pytest tests/test_mbie*.py mbie/` forward | **190 passed** (twice, identical) |
| same, reverse order | **190 passed** |
| each file isolated | 32 / 60 / 44 / 39 passed |
| `manage.py check` | no issues (0 silenced) |
| `manage.py makemigrations --check --dry-run` | No changes detected |
| all touched files compile | yes |
| live DB row counts vs baseline | **identical** |
| `PRAGMA quick_check` | ok |

Baseline: `/tmp/opencode/r3_baseline_db.txt` · after: `/tmp/opencode/r3_after_db2.txt`
(whitespace-normalised diff is empty).

| Table | Before | After |
|---|---|---|
| `marketdata_marketrecord` | 46,427 | 46,427 |
| `traps_orderflowbar` | 207,628 | 207,628 |
| `traps_trapsignal` | 6 | 6 |
| `mbie_trapepisode` | 6 | 6 |
| `marketdata_liveaiobservation` | 18 | 18 |
| `accounts_tradesignal` | 141 | 141 |
| `autotrade_autotrade` | 86 | 86 |
| `marketdata_historicaloptionsnapshot` | 244,395 | 244,395 |
| `marketdata_vixindicator` | 0 | 0 |
| `marketdata_historicalmarketstate` | missing | missing |
| `accounts_subscription` | 2 | 2 |
| `marketdata_backtestrun` | 1 | 1 |
| `marketdata_backtesttrade` | 72 | 72 |

**Known pre-existing environment condition, unrelated to this work:**
`tests/test_upstox_ws_v3_tick_path.py` fails at collection with
`ModuleNotFoundError: No module named 'upstox_client'`. That file is committed and
unmodified; the package is simply not installed in this venv. It is outside the
MBIE scope and was left alone.

The 8,589 warnings are pre-existing Django deprecation notices
(`USE_L10N`, `STATICFILES_STORAGE`) plus `naive datetime` warnings from the
recorded `OrderFlowBar.timestamp` rows. No test failure depends on them.

---

## 5. Files changed

| File | Blocker |
|---|---|
| `mbie/meta_labeling.py` | 1 |
| `mbie/similarity.py` | 1, 7 |
| `mbie/traps/models.py` | 2 |
| `mbie/tasks.py` | 2 |
| `mbie/shadow.py` | 3 |
| `mbie/outcome.py` | 5, 6 |
| `mbie/patterns.py` | 7 |
| `tests/test_mbie_final_acceptance_remediation_2.py` | 4 |
| `tests/test_mbie_remediation_3.py` (new, 39 tests) | 1, 2, 3, 5, 6, 7 |

No model fields were added, so no migration was required. No public function or
model was renamed or removed.

---

## 6. What this report does not claim

- **Not** `READY FOR SHADOW`. The measured edge is negative.
- **Not** a positive expectancy. It is −7.4083% and was left there.
- **Not** a validated VIX series. The whole corpus is priced off a 12.29 VIX from
  2026-09-11, 12–14 days stale, now declared rather than hidden.
- **Not** a live-trading change. No order path, broker adapter, or Celery Beat
  entry was touched.
- The 5m/15m horizons remain structurally degenerate. The fix makes that
  measurable and reported; it does not make those horizons useful. Choosing
  horizons that fit option premium dynamics is a design decision outside this
  remediation.
- `vwap_offset_pct` remains in the clustering space as a declared proxy. A
  measured-only requirement is not satisfied by dropping it from the report — it
  is satisfied by a consumer excluding the named dimension.

---

REMEDIATION 3 COMPLETE
