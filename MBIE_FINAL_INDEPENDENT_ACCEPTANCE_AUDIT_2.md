# MBIE — Final Independent Acceptance Audit #2

**Repository:** `/home/venkat/trade` (Django project package `trading_assistant`)
**Audit date:** 2026-09-27
**Auditor mode:** independent. Prior reports, remediation claims, test names, docstrings and inline comments were treated as untrusted claims, not evidence.
**Runtime corpus:** NIFTY 5m, recorded sessions `2026-09-23`, `2026-09-24`, `2026-09-25` (third session partial).

---

## Verdict

# NOT READY FOR SHADOW

Eight required gates fail. Four are hard functional defects that would produce wrong or untraceable
behaviour in shadow; one is a reproducible order-dependent regression in the acceptance harness; three
are measurement-validity defects that make the reported numbers untrustworthy as an edge.

The engine is, to its credit, unusually honest about its own data gaps (`NO_VOLUME_DATA`,
`VWAP_SYNTHETIC`, `PARTIAL_DAY`, `INSUFFICIENT_DAYS`, `NO_SIGNAL`, `INSUFFICIENT_RECENT`). It never
fabricates a favourable result. But honesty about gaps is not the same as a valid measurement, and on
its own corpus the system measures **4 wins / 48 losses / 114 timeouts, win rate 2.41%, expectancy
-7.4083% per trade**. A shadow deployment would be collecting evidence on an unprofitable, and in
several places mis-specified, pipeline.

---

## Blocking findings

### BLK-1 — `evaluate_signal()` performs no feature similarity (B1, section 11 consumer)

`mbie/meta_labeling.py:370` computes the signal's own feature vector:

```python
vec = _feature_vector(signal_feats if isinstance(signal_feats, dict) else {})
```

`vec` is then referenced exactly twice in the module — line 370 (assignment) and line 436
(`if all(v is None for v in vec)`). It plays **no part in matching**. The match loop at
`mbie/meta_labeling.py:403-411` filters corpus members only by session phase and regime:

```python
if member_phase != target_phase: continue
if regime_known and member_regime is not None and member_regime != target_regime: continue
matched.append(member)
```

Consequence, confirmed at runtime: a signal carrying the full 21-dimension real feature vector and a
signal carrying 3 of 21 dimensions receive the **identical** match set and therefore the identical
`sample_size`, `expectancy` and `MBIE_decision`. The source comment is candid about it — *"Simple
relevance: match on regime + time-of-day rough coincidence. (In a full system this would be a proper
nearest-neighbour or learnt mapper)"* — but the module is presented as the MBIE meta-labeler and the
result is presented as a similarity-based verdict. It is a time-of-day × regime lookup table.

This is a materially different capability from the one specified.

### BLK-2 — Trap episode identity collides; task counters are wrong (B6)

`mbie/traps/models.py:163-170`:

```python
timestamp_str = trap_signal.created_at.strftime("%Y%m%d_%H%M%S")
return f"TRAP_{trap_signal.index}_{trap_signal.trap_type}_{timestamp_str}"
```

Identity is `(index, trap_type, second)` — no signal identity, one-second resolution. Reproduced in an
isolated test database: three distinct `TrapSignal` rows created microseconds apart all mapped to a
single episode `TRAP_NIFTY_LIQUIDITY_SWEEP_LOW_20260927_154557`. Because `TrapEpisode.trap_signal` is a
`OneToOneField`, signals 2 and 3 were left with **no episode of their own at all**, silently.

The task's own counters do not reflect the database:

```
run1: {'status':'DONE','scanned':3,'created':3,'already_present':0,'episodes_total':1}
run2: {'status':'DONE','scanned':2,'created':2,'already_present':0,'episodes_total':1}
episodes 1 -> 1   IDEMPOTENT=False
```

`created` is incremented whenever the reverse-FK probe finds nothing, but the actual dedupe key is
`episode_id`. So the task reports `created=3` while one row exists, and `already_present` never leaves
`0`. Idempotency is not demonstrable through the task's own reporting.

Partial-failure isolation, by contrast, **passes**: forcing a failure on one signal returned
`status='DONE_WITH_ERRORS'`, `created=2`, `errors=[{'trap_signal_id': 2, 'error': 'audit-injected
failure'}]`, only the bad signal named, good signals still converted, and the next run recovered.

### BLK-3 — Shadow evidence loses its provenance (B7)

Three field-plumbing defects, all confirmed by persisting two observations in a test database:

| Field | Observed | Cause |
|---|---|---|
| `state_timestamp` | always `None` | `mbie/shadow.py:119` reads `result.get("state_timestamp")`, but the **success** path of `similar_states_from_features` (`mbie/similarity.py:900-916`) returns no such key — only the *degraded* path does. The success path has `state_sample_id`. |
| `event_id` | always the constant `"MBIE-SHADOW-"` | `mbie/shadow.py:199` builds `f"MBIE-SHADOW-{evidence.get('state_timestamp') or ''}"[:64]`, which is always `"MBIE-SHADOW-"` because of the above. Persisted rows: `['MBIE-SHADOW-', 'MBIE-SHADOW-']`. |
| `top_matches[].matched_dimensions` | always `None` | `mbie/shadow.py:71` reads `match.get("matched_dimensions")`; the engine emits **`matching_dimensions`** (`mbie/similarity.py:860`). Name mismatch. |

`observation_id` uniqueness is fine (`marketdata/models.py:1295-1298`, `VLR-XXXX`), so persistence does
not collide. But every persisted shadow row is untraceable to an index+timestamp, which defeats the
purpose of an evidence log.

### BLK-4 — Acceptance suite is order-dependent and breaks a green suite

| Run | Result |
|---|---|
| `test_mbie_crosscheck_remediation.py` alone | **32 passed** |
| `test_mbie_market_state.py` + crosscheck | **76 passed** |
| `test_mbie_final_acceptance_remediation_2.py` + crosscheck | **2 failed, 90 passed** |
| all three MBIE files | **2 failed, 134 passed** |

```
tests/test_mbie_crosscheck_remediation.py:225
E  AssertionError: assert 13.24 == 99.0
E  +  where 13.24 = resolve_day_vix('NIFTY', datetime.date(2026, 7, 1))
tests/test_mbie_crosscheck_remediation.py:255
E  assert 13.24 == 88.0
```

Both failures are the acceptance suite's seeder leaking. `seed_recorded_history()` writes through a
**raw `sqlite3` connection attached to the test database**, which neither `TestCase` rollback nor
`pytest.mark.django_db` can undo, and `_SEEDED` blocks cleanup. The 4,688 seeded 1-day `MarketRecord`
rows then outrank the rows the crosscheck tests insert, so `resolve_day_vix` returns `13.24` instead of
the test's own `99.0` / `88.0`.

The seeder also swallows failures and poisons its own guard. A multi-test probe produced:

```
[seed] skipped marketdata_marketrecord[5m]: database table is locked: marketdata_marketrecord
[seed] skipped marketdata_marketrecord[1d]: database table is locked: marketdata_marketrecord
[seed] skipped traps_orderflowbar: database table is locked: traps_orderflowbar
```

with `_SEEDED` still updated, so the day set is never retried. The suite passes today only because
seeding happens to win the race in the default order.

### BLK-5 — P6 "prior day" VIX is 12-14 calendar days stale, undisclosed

`resolve_prior_day_vix` selects the latest row with `date < day`. On this corpus there is no `2026-09-22`
row, so:

| Decision day | VIX used | Sourced from | Staleness |
|---|---|---|---|
| 2026-09-23 | 12.29 | 2026-09-11 | 12 calendar days |
| 2026-09-24 | 12.29 | 2026-09-11 | 13 calendar days |
| 2026-09-25 | 12.29 | 2026-09-11 | 14 calendar days |

The value is strictly in the past, so this is **not leakage**. But the function is named
`resolve_prior_day_vix`, and `outcome_table_for_day`'s docstring states *"the prior trading session's
close"*. Both are false for this corpus. No staleness is surfaced in the record; `iv_used=11.43`
(ratio 0.9300 × VIX) is presented as if fresh.

### BLK-6 — Short-horizon outcome labels are structurally unreachable

`TARGET_PCT_DEFAULT=35.0`, `STOP_PCT_DEFAULT=-25.0`. Exact per-horizon matrix, 166 decisions:

| Horizon | TARGET | STOP | TIMEOUT | median return | max MFE | min MAE |
|---|---|---|---|---|---|---|
| 5m | **0** | **0** | 166 | 0.00 | 11.74 | -12.85 |
| 15m | **0** | **0** | 166 | -0.41 | 24.93 | -25.00 |
| 30m | 0 | 6 | 160 | 0.00 | 25.87 | -37.12 |
| 60m | 0 | 10 | 156 | -1.27 | 26.65 | -42.67 |
| EOD | 4 | 48 | 114 | -0.93 | 43.71 | -57.72 |

Entry premium: n=166, min 106.93, max 163.22, mean 137.15.

**0 of 332** five- and fifteen-minute decisions produced any first-touch event. Best 5-minute excursion
was +11.74% against a +35% target; worst 5-minute excursion was -12.85% against a -25% stop. A target
is not merely rare at 15 minutes (best +24.93%) — it is unreachable. Those horizons carry no
discriminating information, and any per-horizon statistic computed over them is vacuous.

### BLK-7 — P8 pattern feature space contradicts the artifact's own data gaps

The patterns stage reports:

```
feature_space: dims_used: [session_minute, vwap_offset_pct, volatility_pct, volume_z,
                            cvd_net_z, level_distance_pct, regime_score, session_phase]
               dims_dropped: []
```

The same artifact's reconstruction stage reports, for every one of the three days:

```
NO_VOLUME_DATA        No intraday volume recorded ... volume dimension was dropped (weight 0)
VWAP_SYNTHETIC        bars carry no volume; VWAP uses an equal-weight typical-price proxy
NO_VOLUME_PROFILE     POC/VAH/VAL not computable
```

Confirmed independently: 5-minute index volume sums to **0** on all three indices
(NIFTY 181 rows / 0, BANKNIFTY 181 / 0, SENSEX 178 / 0). So `volume_z` and `vwap_offset_pct` are
listed as live clustering dimensions with nothing dropped, while being reported as uncomputable
moments earlier in the same document. Clustering on a constant dimension is vacuous.

Compounding this, the cluster centroids show the clustering is dominated by a single dimension:

```
centroid_norm[0] (session_minute): 177.5, 52.5, 295.0, 237.5, 347.5, 115.0
centroid_norm[1..]                 : |0.0194|, |0.0538|, ...  (three orders of magnitude smaller)
```

`session_minute` spans 0-375 and dominates the k-means objective, so the six "patterns" are
**time-of-day buckets**, not multi-dimensional structural regimes. All six carry
`sample_tier: MODERATE` and near-identical `stability: 0.1681`.

### BLK-8 — The measured edge is negative

From the engine's own `mbie_research` run:

```
P6+MON corpus=166 expectancy=-7.4083 usable=166 excluded=0
wins=4 losses=48 timeouts=114          EOD win rate 4/166 = 2.41%
```

The system loses 7.41% per trade on its own corpus after the 2.55% assumed cost drag. Combined with
BLK-1 (no real similarity), BLK-5 (stale pricing input) and BLK-7 (vacuous feature space), the corpus
is not a valid basis for an edge claim in either direction — but it is unambiguously not a positive
one.

---

## Requirement matrix

| # | Requirement | Verdict | Evidence |
|---|---|---|---|
| 1 | Public entry points importable and callable | **PASS** | All 9 audited modules import cleanly; no exceptions. |
| 2 | Read-only research execution | **PASS** | `mbie_research` run in a test DB: `obs/episodes/signals 0 -> 0`, side-effect free. |
| 3 | No broker/order capability reachable | **PASS** | Zero `autotrade`/`optionchain`/`celery` modules pulled by any MBIE module or by the command. |
| 4 | No automatic shadow scheduling | **PASS** | 79 beat entries, **no MBIE entry**. `mbie-research-shadow-sweep` absent. |
| 5 | No LLM trading authority | **PASS** | `graph.py` mentions BUY/SELL only in trap-action label sets (`_TRAP_ACTION_BULLISH = {"BUY_CE"}`) and in a comment forbidding BUY/SELL/HOLD output. No `place_order`, no `autotrade`. |
| 6 | Cost/slippage math exact | **PASS** | `NET = GROSS - COST - SLIPPAGE`, delta `0.0000000000` across gross ∈ {0, 5, 35, -25, -40, 12.8385}. Drag constant 2.55. |
| 7 | Cost provenance honest | **PASS** | `provenance: "Research cost parameters, not broker charges."` Brokerage 0 by default and never silently added. |
| 8 | Outcome causality / no future leakage | **PASS** | Truncating all future bars changed **0** of 21 feature keys on 2026-09-23 (70 full vs 62 truncated decisions). |
| 9 | Outcome window strictly after T | **PASS** | `mbie/outcome.py:423,439` use `bars[idx+1:end_idx+1]`; half-open `(T, end]` as documented. |
| 10 | First-touch / overlap consistency | **PASS** | `mbie/outcome.py:265-272` filters candidates by `minute <= end_minute`, sorts by minute, earliest wins. TIMEOUT exits at window end. |
| 11 | Similarity engine ranks real feature space | **PASS** | 142 samples scored, 25 returned, monotonic non-increasing; deterministic across calls; no match on the query day; ranking changes with as-of time (top-1 differs, ceiling 0.834 → 0.759). |
| 12 | Similarity degrades safely | **PASS** | Empty on pre-open, sub-minimum bars, non-trading day, unknown index, empty corpus. `evidence_only=True` throughout. |
| 13 | Reconstruction boundaries correct | **PASS** | 3 days: 75/75/31 bars, 09:15→15:25/15:25/11:45, uniform 5-min gaps, zero duplicates, zero bars outside 09:15-15:30. Non-trading and pre-corpus days return 0. |
| 14 | **Meta-labeler matches on signal similarity** | **FAIL** | BLK-1. `vec` unused; phase×regime bucket only; 3-dim and 21-dim signals score identically. |
| 15 | **Meta-labeler handles malformed input** | **FAIL** | Non-dict input raises `AttributeError: 'str' object has no attribute 'get'` (`mbie/meta_labeling.py:365`). `confidence` is never emitted. `risk.max_loss`/`var_95` hardcoded `None`. |
| 16 | Expectancy never migrates returns | **PASS** | 5 adversarial shapes (interleaved missing, unknown class, non-numeric, non-mapping, legacy labels). Every returned `return_pct` traced to its own row; excluded rows reported at their true positions (1 `MISSING_RETURN_PCT`, 4 `UNKNOWN_CLASS`). |
| 17 | Expectancy detail non-empty | **PASS** | `check_pattern_decay` always returns a non-empty `detail`, including `{}` and `None`. |
| 18 | Robustness experiments execute | **PASS** | All four recorded: `txn_cost_sensitivity`, `slippage_sensitivity`, `regime_stability` (BEARISH, n=70), `time_period_variation`. |
| 19 | **Trap writer idempotent** | **FAIL** | BLK-2. Episode-ID collision merges distinct signals; `created`/`already_present` counters wrong. |
| 20 | **Trap writer isolates per-signal failures** | **PASS** | Forced failure → `DONE_WITH_ERRORS`, only the bad signal named, others converted, next run recovers. |
| 21 | Command closure excludes execution plane | **PASS** | No forbidden transitive imports; source free of `execute_auto_trade`, `place_order`, `upstox`, `call_command`. |
| 22 | Command error paths clean | **PASS** | Unknown index and out-of-range end → `CommandError: No 5m bars recorded... Nothing to research.` |
| 23 | Shadow dry run writes nothing | **PASS** | `persist=False` → 0 rows, `persisted=False`, `observation_id=None`. |
| 24 | **Shadow evidence carries provenance** | **FAIL** | BLK-3. `state_timestamp` always None, `event_id` constant, `matched_dimensions` always None. |
| 25 | Shadow observations PENDING | **PASS** | Both persisted rows `status='PENDING'`. |
| 26 | Grounding catches fabricated numbers | **PASS** | 15/15 matrix cases correct, including `5000 trades`, `87%`, `1200cr`, nested-list `99999`, and invented target/stop `24000/22000`. Year labels (`2024`, `2026`) correctly not flagged. |
| 27 | Grounding strict/non-strict behaviour | **PASS** | Strict returns note `1 numeric claim(s) do not trace to the evidence package.`; non-strict returns `grounded_ok=False, note=None`. |
| 28 | **Prior-day VIX is the prior session** | **FAIL** | BLK-5. 12-14 calendar days stale, undisclosed. |
| 29 | **Horizon thresholds are reachable** | **FAIL** | BLK-6. 0/332 first-touch events at 5m and 15m. |
| 30 | **Pattern feature space is valid** | **FAIL** | BLK-7. `volume_z` used with `dims_dropped: []` while `NO_VOLUME_DATA` reported; clustering is a time-of-day partition. |
| 31 | **Measured edge is positive** | **FAIL** | BLK-8. Win rate 2.41%, expectancy -7.4083%. |
| 32 | Honest degradation on insufficient data | **PASS** | `NO_MEMBERS`, `INSUFFICIENT_RECENT` ("cannot honestly assess decay"), `INSUFFICIENT_DAYS`, `NO_SIGNAL`, `PARTIAL_DAY`, all surfaced. |
| 33 | Pattern decay never invents a verdict | **PASS** | All-stale members → `INSUFFICIENT_RECENT`; uncomputable win rates → `STABLE` + "recent outcome data unavailable". |
| 34 | Chronological split / no day leakage | **PASS** | train=[09-23,09-24] val=[] test=[09-25]; disjoint; no test day in train. |
| 35 | Validation refuses invalid splits | **PASS** | `validate_split` returns `False` when val is empty rather than passing. Verdict `INSUFFICIENT_DAYS` with detail. |
| 36 | Walk-forward / purge / embargo conservative | **PASS** | 1 fold (09-23/09-24/09-25). `_days_overlap` True same-day, False +1/+2d. `purge_overlapping` → `(['2026-09-23'], [], [])`. |
| 37 | Pattern discovery deterministic | **PASS** | Identical top `pattern_id` across two runs. `_sample_tier` SMALL/MODERATE/SOLID/EXTENSIVE. |
| 38 | **Regression suite green** | **FAIL** | BLK-4. 2 hard failures in the combined MBIE run; passes only in isolation. |
| 39 | Per-capability regression coverage | **FAIL** | Only 3 MBIE test files exist. No `test_mbie_{meta_labeling,robustness,monitoring,costs,outcome,traps,shadow,similarity,grounding,langgraph,research_command,state}.py`. |
| 40 | Django checks and migrations clean | **PASS** | `manage.py check` → no issues. `makemigrations --check` → No changes detected. |
| 41 | No live database drift from the audit | **PASS** | Every count identical pre/post (below). `quick_check: ok`, WAL. |

**Tally: 33 PASS / 8 FAIL.**

---

## Live database — before and after the audit

Opened read-only (`file:...?mode=ro`). No drift; this audit wrote nothing to the live database.

| Table | Before | After |
|---|---|---|
| `marketdata_marketrecord` | 46,427 | 46,427 |
| `traps_orderflowbar` | 207,628 | 207,628 |
| `traps_trapsignal` | 6 | 6 |
| `mbie_trapepisode` | 6 | 6 |
| `marketdata_liveaiobservation` | 18 | 18 |
| `accounts_tradesignal` | 141 | 141 |
| `marketdata_historicaloptionsnapshot` | 244,395 | 244,395 |
| `marketdata_vixindicator` | 0 | 0 |
| `marketdata_historicalmarketstate` | **missing** | **missing** |
| `autotrade_autotrade` | 86 | 86 |
| `accounts_subscription` | 2 | 2 |
| `marketdata_backtestrun` | 1 | 1 |

The 6 trap episodes and 18 shadow observations pre-date this audit and are attributed to the earlier
remediation phase, not to this review.

## Recorded data reality

| Fact | Value |
|---|---|
| 5m index volume | **0** on NIFTY (181 rows), BANKNIFTY (181), SENSEX (178) |
| Order-flow tape | 27,948 NIFTY rows, 30 strikes, expiry 2026-09-29, `REAL_LIVE`, no null expiry, no blank instrument key |
| `volume_delta` sum | 5,019,730,755 |
| Duplicate `(index,date,hour)` 5m groups | 0 of 540 |
| Sessions | 09-23 full (75 bars), 09-24 full (75), 09-25 partial (31 bars, 09:15→11:45) |
| Entry premium | min 106.93, max 163.22, mean 137.15 |

The tape is real; the index volume is not. Every volume-derived feature and the entire volume profile
are unavailable, and the engine says so — but the pattern stage then clusters on them anyway.

## What passes, and should not be lost

The non-findings are substantive and were verified rather than assumed:

- **Outcome causality is genuinely leak-free.** Future-bar truncation changed zero feature keys.
- **The similarity engine in `mbie/similarity.py` is real**, weighted per-dimension scoring with
  caps, categorical equality and set-Jaccard, deterministic, self-excluding, query-sensitive. BLK-1 is
  confined to the `meta_labeling` wrapper, which bypasses it.
- **Expectancy pairing is correct** and proves it: excluded rows are reported at their true positions
  and never re-paired.
- **Validation is conservatively honest** — it refuses to certify a split it cannot justify.
- **The execution boundary holds.** No MBIE module can reach a broker.
- **Gap reporting is candid** throughout.

## Conditions for `READY FOR SHADOW`

1. Fix the seeder: run inside the test transaction, or drop the raw-connection path and the `_SEEDED`
   cache. Do not swallow `sqlite3` errors. Prove `test_mbie_final_acceptance_remediation_2.py` +
   `test_mbie_crosscheck_remediation.py` green **in that order**, repeatedly.
2. Make `evaluate_signal` match on the feature vector, or rename it and its outputs to say plainly
   that it is a phase/regime bucket. Handle non-dict input. Emit `confidence` or remove it from the
   contract. Do not report `sample_size` as a similarity result if no similarity was computed.
3. Include signal identity in `generate_episode_id` (or use the `OneToOne` on `trap_signal` as the
   idempotency key), and derive `created`/`already_present` from actual inserts.
4. Fix the three shadow field mismatches: read `state_sample_id`/add a real `state_timestamp` to the
   success path, build `event_id` from it, and read `matching_dimensions`.
5. Resolve VIX by trading calendar, and surface `vix_source_date` and `vix_staleness_days` on every
   decision record. Rename or re-document `resolve_prior_day_vix`.
6. Either drop the 5m/15m horizons or derive per-horizon thresholds from the corpus's own excursion
   distribution. Report `TARGET_UNREACHABLE` rather than 166 silent timeouts.
7. Exclude `volume_z` and synthetic `vwap_offset_pct` from the pattern feature space, and report them
   in `dims_dropped`. Normalise `session_minute` before clustering, or the patterns are time buckets.
8. Re-measure on a corpus with real 5-minute index volume and a genuine prior-session VIX for every
   decision day, then re-run this audit.

Until all eight are closed: **NOT READY FOR SHADOW**.
