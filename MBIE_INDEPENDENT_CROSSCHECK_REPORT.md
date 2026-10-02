# MBIE INDEPENDENT CROSS-CHECK REPORT

**Auditor role:** Independent senior quant researcher / software architect / code auditor
**Audit date:** 2026-09-27
**Repository audited:** `/home/venkat/trade` (Django project `trading_assistant`, MBIE app `mbie/`)
**Claim under test:** *"MBIE is complete."*

**Standing constraints honoured during this audit:** no source file was modified, no fix was applied, no commit was made, no broker order of any kind was placed. All database access was read-only (`filter`/`values`/`count` only). No LLM provider was called.

---

## 0. VERDICT

> **MBIE is NOT complete, and it is NOT research-valid.**

Three independent, structural blockers each prevent **100%** of decision instances from
entering pattern discovery. Measured on real production data:

```
TOTAL DECISIONS (30 days, NIFTY, VIX-present days) : 796
PASS full 9-dim P8 gate                           :   0
MIN_PATTERN_SAMPLES required                      :   8
```

`mbie/patterns.py:discover_patterns` has **never executed successfully once** — it raises
`TypeError` on its first statement. The full P3→P13 research stack (reconstruction, event
path, similarity, outcomes, patterns, validation, robustness, meta-labeling, monitoring) is
**36% of the MBIE codebase by line count and is unreachable from any production entry point.**

What *is* live and correct is the **real-time AI narrative plane** (Phase 1/2/6/7) and the
**trade-memory plane** (Phase 8). Those are genuine, wired, and — importantly — they do not
depend on the broken research stack. The LLM boundary holds.

The critical distinction: **MBIE's *live* surface is real but thin; MBIE's *research* surface
is claimed but non-functional.** Every phase report from P3 through P13 that asserts computed
results (patterns, decay, calibration, expectancy, meta-labeling decisions) describes code
that cannot run.

---

## 1. HOW THIS WAS VERIFIED

Nothing in this report is taken from documentation, prior reports, or TODO files. All prior
MBIE `*.md` reports were treated as **untrusted claims**.

Method:
1. **AST import-closure** from production roots (`settings.py` INSTALLED_APPS, Celery beat
   names, URL confs, FastAPI router registration, external importers) to separate LIVE from
   DEAD code.
2. **Call-site grep** for every public function to find real callers.
3. **Runtime execution** of MBIE functions against real production data (read-only) to
   observe actual outputs and exceptions, not documented intent.
4. **Direct DB introspection** to measure real row counts and real column values.
5. **Targeted leakage review** of every data access that touches a timestamped or
   label-bearing structure.

Interpreter: `venv/bin/python` (note: the repo has `venv/`, not `.venv/` as some docs claim).

---

## 2. THE 39-CAPABILITY MATRIX

`EXISTS` = code present. `WIRED` = reachable from a production entry point (view / Celery beat
/ FastAPI route used by the app). `REAL` = produces meaningful non-empty output on real
production data.

| # | Capability | EXISTS | WIRED | REAL | Evidence / verdict |
|---|---|---|---|---|---|
| 1 | Historical data | Y | Y | **Y** | `mbie/models.py:16` `HistoricalMarketState` — **5,813 rows** persisted |
| 2 | Day reconstruction (P3) | Y | **N** | Y* | `mbie/reconstruction.py:1007`; runs (31 bars/21 events on 2026-09-25) but zero production callers |
| 3 | Feature extraction (P5) | Y | **N** | Partial | `mbie/similarity.py:272`; runs, but 3/9 dims are 100% `None` (§4) |
| 4 | Event detection (P4) | Y | **N** | Y* | `mbie/p4_event_path.py:863`; runs (23 events), zero production callers |
| 5 | Market story | Partial | **N** | N | No dedicated module. Narrative is LLM prose in `graph.py:490` `reason` node, not a computed story |
| 6 | JSON state | Y | Y | **Y** | `mbie/schemas.py:383` `MarketState` → `marketdata/views.py:14554` → `/marketdata/daily-setup/` |
| 7 | Market structure | Y | **N** | **Y** | `similarity.py:239` `_structure_label` → real labels observed (`BEARISH`, `RANGE`) |
| 8 | Liquidity | Y | **N** | Partial | `similarity.py` `liquidity_sweep_seen`; no level-book/sweep series in 5m data |
| 9 | Volume / VWAP / Profile | Y | **N** | Partial | VWAP real (`session_vwap_proxy`); **volume 0%** (§4.2); Profile not in MBIE |
| 10 | Regime | Y | **N** | **N (degenerate)** | `similarity.py:306` → `_classify_regime(0,0,chg)`; constant `call_dominated` (§4.3) |
| 11 | Time-of-day | Y | **N** | **Y** | `session_minute` + `patterns.py:160` `_session_phase`; 100% populated |
| 12 | Trap detection | Y | Y | **N (vacuous)** | `mbie/traps/services.py`; `TrapEpisode` table has **0 rows**, no writer → evidence always `[]` |
| 13 | Failed moves | Partial | **N** | N | `BEHAVIORAL_EVENT_TYPES` at `reconstruction.py:78` — **1 occurrence repo-wide, unused** |
| 14 | Behavioral proxies | Y | **N** | Partial | `_cvd_at` `similarity.py:224` correct & leak-safe; real tape exists (207,628 rows) but never reaches the required dim |
| 15 | Historical similarity (P5) | Y | **N** | Y* | `similarity.py:717` `similar_states_to`; `sample_count=3761` observed, 35.9s |
| 16 | Pattern discovery (P8) | Y | **N** | **N (crashes)** | `patterns.py:462` → `TypeError` at `patterns.py:219` |
| 17 | Multi-horizon outcomes (P6) | Y | **N** | **Y** | `outcome.py:365`; real: 5/15/30/60/EOD, returns + MFE/MAE, **26 decisions/day** |
| 18 | Path-aware labeling | Y | **N** | **Y** | `outcome.py:56-58` `TARGET_FIRST`/`STOP_FIRST`/`TIMEOUT`, first-touch via `_event_schedule` |
| 19 | Expectancy | Y | **N** | **N** | `monitoring.py:236` crashes (§5); also label-vocabulary mismatch (B18) |
| 20 | Cost / slippage | Y | **N** | Untested | `robustness.py:105,111,160`; 13 fns, **zero** production callers, zero tests |
| 21 | Sample-size confidence | Y | **N** | **N** | `patterns.py:108` `SAMPLE_TIERS` exist; realised tier is always `MINIMAL` (0 samples) |
| 22 | Pattern decay | Y | **N** | **N** | `patterns.py:426` `_decay_status`; unreachable (depends on #16). Honesty branch returns `NO_MEMBERS` |
| 23 | Regime compatibility | Y | **N** | **N** | `patterns.py:131` `REGIME_SCORE`; vocabulary mismatch → always `None` (B4) |
| 24 | Current state | Y | Y | **Y** | `mbie/state.py:586` `snapshot()` ran in 1.04s, non-empty JSON |
| 25 | Evidence score | **N (P7)** | N | N | **P7 was never built.** No module, no report. Confirmed by `MBIE_COMPLETE_VERIFICATION_REPORT.md:117` |
| 26 | Trade quality | Y | Y | Partial | `mbie/trade_memory/review.py`; runs but evidence section errors (B14) |
| 27 | Invalidation | Y | **N** | N | `meta_labeling.py:278`; unreachable — `evaluate_signal` cannot execute (B6/B7) |
| 28 | No-trade | Y | **N** | N | P12 `WAIT`/`REJECT` states exist; same unreachable path as #27 |
| 29 | Meta-labeling (P12) | Y | **N** | **N (crashes)** | `meta_labeling.py:121`; `TypeError` (B6) then `NameError` (B7). **Zero callers repo-wide** |
| 30 | LLM boundary | Y | Y | **Y — HOLDS** | Verified in §7. No LLM output reaches orders, risk, or numerical truth |
| 31 | Leakage prevention | Y | **N** | **Y where it runs** | Train-only clustering/normalisation, `CURRENT_DAY` exclusion, T-frozen features — all correct. See §6 |
| 32 | Walk-forward | Y | **N** | N | `validation.py:139`; zero callers, never executed |
| 33 | Purging | Y | **N** | **N (no-op)** | `validation.py:243` `purge_overlapping` returns inputs unchanged (B15) |
| 34 | Embargo | Y | **N** | Latent bug | `validation.py:250`; param named `embargo_minutes` but applied as calendar **days** (B16) |
| 35 | Overfitting controls | Y | **N** | N | `robustness.py:351`; dead. `probability_of_breakover:407` is a **documented stub returning `None`** |
| 36 | Robustness | Y | **N** | N | 13 functions, all dead, all untested |
| 37 | Shadow mode | Y | Y | Partial | `mbie/ai` + `marketdata/live_ai_shadow`; advisory-only, but LLM falling back (§7.3) |
| 38 | Monitoring (P13) | Y | **N** | **N (4/12 crash)** | `mbie/monitoring.py`; **imported by nothing**; 4 of 12 functions raise (§5) |
| 39 | Auditability | Y | Y | **Y** | 5,813 `HistoricalMarketState` + 82 `TradeMemory` rows; genuinely persisted and queryable |

**Tally:** EXISTS 37/39 · WIRED 11/39 · REAL 12/39.

---

## 3. DEAD-CODE MAP (the "36% never reached")

Production reachability roots, all verified:
- `trading_assistant/settings.py:225` — `INSTALLED_APPS += ["mbie"]`
- `trading_assistant/settings.py:680-683` — beat task `mbie.realtime_ai_sweep` (**the only MBIE beat entry**)
- `fastapi_app/main.py:32-33,65-66` — router registration
- 5 external importers: `cai`, `marketdata`, `optionchain`, `autotrade`, `copytrade`

### Dead in production (11 modules, ~5,674 lines)

| Module | Lines | Only referenced by |
|---|---|---|
| `mbie/reconstruction.py` | 1,022 | other dead MBIE modules + tests |
| `mbie/p4_event_path.py` | 1,001 | dead MBIE modules + tests |
| `mbie/similarity.py` | 794 | dead MBIE modules + tests |
| `mbie/outcome.py` | 447 | dead MBIE modules + tests |
| `mbie/patterns.py` | 653 | dead modules only |
| `mbie/meta_labeling.py` | 370 | dead modules only |
| `mbie/monitoring.py` | 385 | **nothing outside itself** |
| `mbie/robustness.py` | 460 | **nothing outside itself** |
| `mbie/validation.py` | 370 | **nothing outside itself** |
| `mbie/temporal/detector.py` | 165 | nothing |
| `mbie/traps/apps.py` | 7 | nothing (`mbie.traps` not in `INSTALLED_APPS`) |

**Dead public surface: 70 functions** (37 never tested + 33 test-only).

### Orphaned schema file

`mbie/traps/migrations/0001_initial.py` (57 lines) is **never loaded** — `mbie.traps` is not
an installed app. `MigrationLoader` reports only `mbie 0001–0004`. The `TrapEpisode` table is
actually created by `mbie/migrations/0002_trapepisode.py`. Two competing schema definitions
for the same table.

---

## 4. THE THREE STRUCTURAL BLOCKERS (highest-severity finding)

Measured over the 30-day window, restricted to the 12 days where daily VIX exists
(see G6), NIFTY, 5m interval. Each dimension below was evaluated with the real production
gate `mbie/patterns.py:_feature_vector` (6 numeric dims + regime score + session phase).

```
TOTAL DECISIONS                : 796
PASS full 9-dim P8 gate        :   0     (MIN_PATTERN_SAMPLES = 8)

per-dimension None rate (a None blocks the all-non-None gate):
   session_minute          0/796   (  0.0%)
   vwap_offset_pct         0/796   (  0.0%)
   volatility_pct          0/796   (  0.0%)
   level_distance_pct      0/796   (  0.0%)
   session_phase           0/796   (  0.0%)
   volume_z              796/796   (100.0%)   <-- BLOCKER 1
   cvd_net_z             796/796   (100.0%)   <-- BLOCKER 2
   regime_score          796/796   (100.0%)   <-- BLOCKER 3
```

### 4.1 Blocker 1 — `volume_z` is structurally absent from intraday data

`mbie/similarity.py:328-337` gates `volume_z` behind a per-day check:

```python
day_volumes = [x.get("volume") or 0 for x in (day_bars_full or hist)]
has_volume_data = any(v != 0 for v in day_volumes)
```

Real production data:

```
5m volume presence by index:
  NIFTY      rows= 4004  volume>0=     0  (0.0%)
  SENSEX     rows= 3701  volume>0=     0  (0.0%)
  BANKNIFTY  rows= 3704  volume>0=     0  (0.0%)
```

**All 11,409 intraday rows across all three indices have `volume = 0`.** `has_volume_data` is
therefore permanently `False` and `volume_z` is `None` forever. The gate is doing its job
honestly — the data simply does not exist at the 5m tier.

### 4.2 Blocker 2 — `cvd_net_z` is a phantom dimension

`cvd_net_z` is **required** by:
- `mbie/patterns.py:124` — `NUMERIC_DIMS` (the clustering vector)
- `mbie/monitoring.py:78` — `FEATURE_NAMES` (the drift-monitor vector)

It is **assigned nowhere in the entire repository.** The producer emits a differently-named
key: `mbie/similarity.py:339` → `feats["cvd_net"] = _cvd_at(bars, i, tape)`.

This is **not** a data-availability problem. The tape is rich and the plumbing already works:

```
OrderFlowBar rows              : 207,628
tape minutes for 2026-09-25    : 169
bar 10 -> key 2026-09-25T04:35:00+00:00  in tape? True  _cvd_at = 157,704,365.0
bar 20 -> key 2026-09-25T05:25:00+00:00  in tape? True  _cvd_at = 249,438,995.0
bar 30 -> key 2026-09-25T06:15:00+00:00  in tape? True  _cvd_at = 321,328,020.0
```

The tape loader key format and the consumer key format **match exactly**, and `_cvd_at`
correctly restricts to `k in range(i+1)` (leak-safe, §6). A correct `cvd_net_z` (z-score of
the cumulative delta over a rolling window) is one line away. The dimension is simply never
produced.

### 4.3 Blocker 3 — regime vocabulary mismatch makes the regime dim always `None`

Two vocabularies that do not meet:

| Producer `marketdata/signal_engine.py:180-198` `_classify_regime` | Consumer `mbie/patterns.py:131-138` `REGIME_SCORE` |
|---|---|
| `panic`, `high_volatility`, `elevated_volatility` | `BREAKOUT`, `BULLISH_BREAKOUT`, `BEARISH_BREAKOUT` |
| `bullish`, `bearish` | `BULLISH`, `BEARISH` |
| `put_supported`, `call_dominated` | `SIDEWAYS` |
| `range_bound`, `neutral` | `UNKNOWN` |

The consumer uppercases, so `bullish`→`BULLISH`→`1.0` and `bearish`→`BEARISH`→`0.0` *do*
resolve. Everything else becomes `None`. And the input makes the dominant label unresolvable:

```
5m NIFTY 2026-09-25 row: {'hour': 9:15, 'vix': None, 'pcr': Decimal('0.00'), ...}
```

Intraday bars carry `vix = NULL` and `pcr = 0.00`, so `similarity.py:306` calls
`_classify_regime(0.0, 0.0, change_pct)`. Every VIX threshold (lines 182-187) is dead, and
`pcr <= 0.8` (line 194) is **unconditionally true**. Observed consequence:

```
actual labels P5 can emit (vix=0, pcr=0): ['bearish', 'bullish', 'call_dominated']
_regime_score({'call_dominated'})       -> None
_regime_score({'bullish'})              ->  1.0
_regime_score({'bearish'})              ->  0.0
```

For any bar with `|change_pct| <= 0.5` — the overwhelming majority — the regime is
`call_dominated`, which uppercases to `CALL_DOMINATED`, which is absent from `REGIME_SCORE`,
which returns `None`. **The regime dimension is `None` for 796/796 decisions**, because the
only bars that would resolve are exactly the ones where regime is obvious from price change.

### 4.4 Consequence

Each of the three blockers independently forces 100% gate failure. Fixing any one or two
changes nothing. Until all three are resolved, `discover_patterns` returns
`status="INSUFFICIENT_TRAIN"`, `patterns=[]`, `clustered_train=0`, and every downstream
claim about patterns, decay, regime compatibility, meta-labeling and calibration is
**unsupported by evidence**.

---

## 5. CONFIRMED BUGS

### 5.1 In live, reachable code

**B14 — `trade_memory/review.py:443-444` references two non-existent model fields.**
```python
"trigger_reasons": signal.trigger_reasons,   # AttributeError
"missed_reasons":  signal.missed_reasons,    # AttributeError
```
Verified against the model:
```
TradeSignal has trigger_reasons? False
TradeSignal has missed_reasons?  False
reason-ish fields present: ['reason', 'failure_reason']
```
The bare `except Exception` at `review.py:449-450` swallows it and returns
`{"error": "Unable to retrieve signal evidence"}`. **The entire signal-evidence section is
lost, not just the two fields** — a two-word field-name error silently disables an evidence
block in a live, URL-routed API (`/api/v2/trade-intelligence/review`).

**B13 — `langgraph_orchestration/graph.py:279-281` reads a flat schema as if it were nested.**
```python
"ltp": getattr(market_state, 'ltp', None),
"vix": getattr(market_state, 'vix', None),
"pcr": getattr(market_state, 'pcr', None),
```
`mbie/schemas.py:MarketState` has no root-level `ltp`/`vix`/`pcr`; it nests them
(`schemas.py:248` `self.price.ltp`, `schemas.py:250` `self.options.pcr`). The `getattr`
defaults silently yield `None` for all three. Confirmed at runtime: every
`market_state_summary` in the graph output is `{ltp: null, vix: null, pcr: null}`. **The
LLM's historical-evidence context is hollow.** The in-code comment concedes the stub state:
`# We'll extract key fields - in reality we'd want to summarize`.

**B15 — `validation.py:243` `purge_overlapping` is an admitted no-op.**
```python
return list(train), list(val), list(test)
```
Its own docstring (`:224-227`) states: *"In practice, because the input lists are already
disjoint..., this function is a no-op."* Combined with B16, the P9 leakage-protection claim
is nominal only.

**B16 — `validation.py:250` `embargo_days(..., embargo_minutes=30)` applies calendar _days_.**
Docstring: *"the first and last `embargo_minutes` calendar **days** of each split."* The
parameter name says minutes; the behaviour is days. Passing `30` intending 30 minutes trims
30 days. Latent (unreachable), but a trap for the first real caller.

### 5.2 In dead code (blocks the entire research stack)

**B1 — `patterns.py:219` calls `outcome_table_for_day` with a non-existent kwarg.**
```python
table = outcome_table_for_day(index, day, option_type=option_type,
                              horizons=horizons, interval=interval)
```
Real signature (`outcome.py:365`): `(index, day, bars, option_type='CE', vix=None,
dte=None, horizons=HORIZONS, min_history=5)` — there is **no `interval` parameter**, and
required `bars` is **not supplied**. Runtime:
```
TypeError: outcome_table_for_day() got an unexpected keyword argument 'interval'
```
`discover_patterns` (`:462`), `discover_patterns_for_day` (`:631`) and hence P8, P9, P10,
P12, P13 all inherit this. **`discover_patterns` has never run successfully.**

**B2 — `cvd_net_z` phantom dimension.** See §4.2.

**B3 — `volume_z` always `None`.** See §4.1.

**B4 — `REGIME_SCORE` / `_classify_regime` vocabulary mismatch.** See §4.3.

**B5 — `net effect: 0/796 decisions pass the P8 gate`.** See §4.

**B6 — `meta_labeling.py:220` contains a literal Ellipsis in arithmetic.**
```python
sm = _session_phase((et - _dt(et.year, 1, 1, tzinfo=IST)).days * 1440 + ...)
```
Parses as valid Python (`int + Ellipsis`) but raises at runtime:
`TypeError: unsupported operand type(s) for +: 'int' and 'ellipsis'`.

**B7 — `meta_labeling.py:236` calls an unimported symbol with wrong argument order.**
```python
from .outcome import HORIZONS, outcome_summary   # line 72 — outcome_table_for_day NOT imported
...
corpus = outcome_table_for_day(index, days[0], option_type, horizons)
```
`outcome_table_for_day` is **not imported** → `NameError`. Even if imported, the call passes
`option_type` into the required `bars` positional, so `bars` would be the string `"CE"`
(`len("CE") == 2 < min_history=5`) and the corpus would be **permanently empty** — meaning
`sample_size` is always 0 and the P12 decision is always `INVALIDATE`.

**B8 — `meta_labeling.py:313` misspelled contract key.** Emits `"MBIe_scenario"` (lowercase
`i`), while `record_evaluation:351` requires `"MBIE_scenario"`. Any consumer following the
documented contract silently misses the field.

**B9 — `monitoring.py:252` sums an integer.**
```python
losses = sum(1 for o in outcomes if o.get("outcome","")=="LOSS")   # int
...
avg_loss = sum(losses) / len(losses) if losses else 0.0            # sum(int) -> TypeError
```
`sum(losses)` iterates an `int`. Raises `TypeError: 'int' object is not iterable` on **any**
outcome set containing a loss.

**B10 — `monitoring.py:264` references an unimported constant.**
`DECISION_CHOICES` is not in the import block (`:43-48` imports only the four `DECISION_*`
strings). `track_decision()` raises `NameError` on **every** call — decision-distribution
monitoring is 100% non-functional.

**B11 — `monitoring.py:278-282` calls `.timestamp()` on a float.**
```python
now = datetime.now(IST).timestamp()      # -> float
...
last_data_freshness_check = now.timestamp()   # AttributeError: 'float' object has no attribute 'timestamp'
```
`check_data_freshness()` raises on **every** call — data-freshness monitoring is 100%
non-functional.

**B12 — `monitoring.py:135` subtracts from `None`.**
```python
change_pct = abs(current_vector[i] - history_mean) / abs(history_mean) * 100.0
```
`current_vector[i]` is `None` whenever a feature is absent — which is the *normal* condition
given §4. `TypeError: unsupported operand type(s) for -: 'NoneType' and 'float'`.

**B17 — `similarity.py:606` self-exclusion parameter is decorative.**
`target_sample_id` is documented as the caller's own-sample exclusion, and is used only for
*reporting* at `:702` (`"state_sample_id"`). The exclusion loop (`:618-637`) checks `index`,
`current_day` and `bar_idx` — **never `target_sample_id`**. With
`include_current_day=True` the target would be scored against itself (similarity 1.0).
Currently masked because the default is `False` and the P5 stack is dead.

**B18 — P6/P13 outcome-label vocabulary mismatch.**
P6 emits (`outcome.py:56-58`): `TARGET_FIRST`, `STOP_FIRST`, `TIMEOUT`.
P13 counts (`monitoring.py:242-245`): `"WIN"`, `"LOSS"`, `"EXPIRED"`, `"TIMEOUT"`.
Only `TIMEOUT` overlaps. Even with B9/B10/B11 fixed, `compute_expectancy_from_outcomes`
would compute **0 wins and 0 losses from every real corpus**, making expectancy identically
zero and calibration unmeasurable.

**Runtime confirmation of B9-B12, P13 on realistic input:**
```
PASS check_feature_drift(no drift)
PASS check_feature_drift(drift)
FAIL check_feature_drift(None cur)      -> TypeError: unsupported operand type(s) for -: 'NoneType' and 'float'
PASS check_regime_drift
PASS update_pattern_frequency
PASS check_pattern_decay
FAIL compute_expectancy(win/loss)      -> TypeError: 'int' object is not iterable
FAIL track_decision                    -> NameError: name 'DECISION_CHOICES' is not defined
FAIL check_data_freshness              -> AttributeError: 'float' object has no attribute 'timestamp'
PASS check_execution_difference
PASS record_mbie_error
PASS build_traceability_chain
```
**4 of 12 P13 monitoring functions crash on ordinary input.**

---

## 6. LEAKAGE AUDIT

Searched independently for: future candles, future high/low, future volume, future VIX,
future PCR, future max pain, future option chain, future news, current-day close, future
profile, future labels, future normalisation, future clustering, post-entry data.

### 6.1 Leakage NOT found (verified clean)

| Vector | Verdict | Evidence |
|---|---|---|
| Future candles in features | **CLEAN** | `similarity.py:292` `hist = bars[:i+1]`; every feature walk bounded by `i` |
| Future high/low | **CLEAN** | `similarity.py:342-343` `day_high/day_low` computed from `hist`, not `bars` |
| Future labels | **CLEAN** | `outcome.py:338-340` outcome consumes only `bars[idx+1:]`; `decision_features` frozen at T (`outcome.py:323` `feature_time`) |
| Future normalisation | **CLEAN** | `patterns.py:531-538` min/max normalisation params derived from **train members only** |
| Future clustering | **CLEAN** | `patterns.py:527` `_kmeans(points, k)` fit on `train_vecs`; OOS assigned to nearest *train* centroid (`:540-541`), with the explicit comment *"OOS never influences geometry"* |
| Post-entry data | **CLEAN** | `outcome.py:355` `window_tail = bars[idx+1 : end_idx+1]`; horizons strictly `(T, T+h]` |
| Future max pain / option chain / news | **NOT APPLICABLE** | Not inputs to any MBIE research function; the premium path is Black-Scholes synthetic (`outcome.py:25-28`) |
| CVD (order flow) | **CLEAN** | `similarity.py:230` `for k in range(i+1)` — only minutes ≤ bar i accumulate |

### 6.2 Leakage / leakage-adjacent findings

**L1 — CONFIRMED GAP (weak, forward-looking gate).** `similarity.py:328`
`day_volumes = [... for x in (day_bars_full or hist)]` inspects **the entire day**,
including bars after `i`, to decide whether to emit `volume_z` for bar `i`. Only the
*presence* of the feature is gated — no future *value* is consumed — so the impact is
minimal, and the docstring (`:287-289`) discloses the intent. It is still a
forward-looking read. On current data the gate is always `False`, so it is inert.

**L2 — CONFIRMED GAP (substantive, outcome-side).** `outcome.py:69-83` `resolve_day_vix`
reads the **1d** `MarketRecord` row for the day, which is that day's **close** bar:
```
5m NIFTY 2026-09-25 (last bars)  close ≈ 23081.65
1d NIFTY 2026-09-25               close = 23081.65   vix = 12.45
```
`outcome.py:312/340` then prices the **entire** synthetic premium path with that single
day-close VIX. A decision at 10:00 is therefore evaluated under a volatility input that was
not knowable until 15:30. This does **not** leak into *features* (intraday `vix` is `NULL`,
so features never see it), but every reported `target_probability` / `stop_probability` /
`avg_return_pct` depends on it. Per the project's own P1 contract this is a violation of
"features and outcomes use only information available at T".

**L3 — Mislabelling, not a leak.** The trading-hour gate in
`mbie/tasks.py:market_open` correctly excludes non-session runs, and the regime at §4.3
is degenerate but not future-peeking (intraday VIX is `NULL`, not the daily close).

### 6.3 FALSE POSITIVES I raised and disproved

- **`_structure_label` "uses the whole day's high/low arrays"** — `similarity.py:244-247`
  builds `highs`/`lows`/`closes`/`opens` from the full `bars` list, which *looks* like a
  leak. But the walk is `for j in range(i + 1)` (`:252`), so only indices `0..i` are ever
  consumed. **Leak-safe.** (It is O(n²) per bar — a performance smell, not a correctness bug.)
- **`include_current_day` leaks the target into its own match** — the *default* is `False`
  and the `CURRENT_DAY` exclusion at `:622-623` is correct and active. Only the
  `target_sample_id` path is broken (B17), and only if a caller opts in.
- **P6 uses today's close** — no. `outcome.py` uses only `bars[idx+1:]`.
- **`_kmeans` fitted on the full corpus** — no. Train-only, verified.

---

## 7. LLM BOUNDARY

**Verdict: the boundary HOLDS. This is MBIE's strongest property.**

Verified in `mbie/langgraph_orchestration/graph.py`:

- `:504-505` the system prompt explicitly forbids: *"- place orders, cancel orders, modify
  orders, modify SL, modify targets, modify quantity, modify leverage"* and *"- bypass risk
  gates, override execution guards, create trading signals, change strategy thresholds"*.
- `:529` *"4. Do not make any trading recommendations or execution instructions."*
- LLM output is confined to the `reason` node's narrative (`:490-589`) and is written to
  Redis via `mbie/realtime_ai/storage.py:95` for a **read-only** GET endpoint
  (`fastapi_app/routers/insight.py`).
- **No path exists from any LLM response to order placement, risk evaluation, or signal
  generation.** Grep of the entire MBIE tree for order/execute primitives returns only
  prompt text and node-name bookkeeping.
- On failure the gateway **degrades to a deterministic structured response**
  (`graph.py:802`) — it never invents numbers and never fails open into execution.

So: **LLM = explanation / orchestration. NOT numerical truth. NOT a probability generator.
NOT execution authority.** Confirmed as required.

### 7.3 Operational note

The AI plane is running almost entirely on fallback:
```
"AI response was not successful, generating fallback structured response"   x50
AIGateway warnings                                                          x42
```
The deterministic fallback is what renders. Whatever the LLM contributes, current production
output is the rule-based structured response.

---

## 8. EXISTING TRADING SAFETY PLANE

Audited independently (outside `mbie/`), because MBIE's safety claims depend on it.

### 8.1 Live order paths

| Path | Quote gate | Idempotency | Risk re-check | Margin | Paper | Verdict |
|---|---|---|---|---|---|---|
| `autotrade/tasks.py:865` auto entry | Y `:699` | Y `:781,816` + DB | Y `:439-453` | Y `:758` | Y | Sound |
| `autotrade/api_views.py:1199` quick exec | Y `:997` | Y `:989` | partial | N | Y `:893` | Gap |
| `autotrade/views.py:1875` average position | **N** | **N** | **N** | **N** | `trade.paper_trade` | **Gap** |
| `autotrade/views.py:3347,3357` fund execute | Y `:3344` | **N** | **N** | **N** | **N (no field exists)** | **Gap** |
| `copytrade/tasks.py:114,118` | Y `:98` | Y `:104` | Y `:60-82` | N | partial | Gap |
| `order_fill_verifier.py:153` partial re-entry | **N** | **N** | **N** | **N** | n/a | **Gap** |
| `strategy/` via `FastExecEngine` | Y | Y | Y | Y | Y | Sound |
| `publicapi/` | — | — | — | — | — | Read-only (false-positive ruled out) |

### 8.2 CONFIRMED BUGS (trading safety)

**S1 — `autotrade/tasks.py:2697-2710` `eod_close_all` never places the exit order.**
It cancels the protective SL (`:2700`) then calls `_close_trade` (`:2709`), which is
**bookkeeping only** — it sets `status="CLOSED"` and books P&L without submitting any broker
order. The correct pattern is visible in the same file (`:1956, 2073, 2084, 2094`, and
`_exit_trade_for_target:2090-2099`), all of which call `_execute_live_market_exit` first.
**A live position is left open at the broker with its stop-loss cancelled while the app
reports it closed.** Highest impact on `NRML` positions force-closed on expiry day, which
brokers do not auto-square.

**S2 — P&L booked at entry price when LTP is unavailable.**
`autotrade/tasks.py:2707` — `ltp = adapter.get_ltp(...) or float(trade.entry_price)`
(same pattern at `position_reconciler.py:155`). A moved position books exactly ₹0 and is
marked closed.

**S3 — `autotrade/models.py:560` `remaining_open_qty()` floors at 1, not 0.**
`max(self.quantity - self.t1_exit_fill_qty_actual, 1)` contradicts its own docstring
(`:544-546`). `sl_protector.py:148-150` has no `qty <= 0` guard, so the floor prevents the
guard from ever tripping. The copy-trade twin (`copytrade/models.py:126`) correctly floors at
0 **and** guards. A fully-exited position would get an SL sized for 1 unit → net short.

**S4 — `sl_protector.recreate_sl_order` does not restore a cancelled SL on failure.**
Cancels at `:133-142` (errors ignored), places at `:154-157`, returns `False, err` at `:188`
with no restore, leaving `trade.sl_order_id` pointing at a dead order. Self-heals on the next
2-minute cycle, but there is a real unprotected window. The correct pattern already exists at
`views.py:1712-1760`.

### 8.3 CONFIRMED GAPS (trading safety)

- **G-S1** — `autotrade/views.py:3342,3350-3357` `api_fund_execute`: **no paper mode field
  exists** on `ManagedClient`/`FundManagerProfile`; **no idempotency** (repeat POST = duplicate
  buys across every client); **no margin check**; **no risk limits** (`lots = max(1, int(lots *
  multiplier))` is unbounded); and an **SL is placed only if a matching signal exists** — no
  signal means a live buy with no stop-loss. It also bypasses `live_readiness` by constructing
  a `_MockProfile` with all six broker tokens (`:3323-3336`), so brokers blocked everywhere
  else are reachable here.
- **G-S2** — `autotrade/views.py:1804-1876` `average_position` bypasses every execution
  control: no quote gate (`:1841-1843` falls back to `entry_price` on error), no idempotency,
  no `can_trade()`, no daily-loss or max-open re-check, no margin check. Client-controlled
  lots 1–10.
- **G-S3** — `position_reconciler.py:154` requires `broker_pos.quantity == 0`, but brokers
  **omit** zero-quantity rows and `_parse_broker_positions:80` only indexes rows that exist.
  A margin-call or manual broker square-off therefore falls through every case; the DB row
  stays `OPEN` forever — phantom position, blocks `max_open_trades`, P&L never booked.
- **G-S4** — `position_reconciler.py:86` parses the broker's `pnl` into `BrokerPosition.pnl`
  and **no code ever reads it**. `trade.pnl` is derived solely from entry/exit prices. There
  is **no broker-vs-local P&L reconciliation**.
- **G-S5** — Reconciliation and fill verification are Upstox-only
  (`reconcile_all_live_users:230-232`, `execution_tasks.py:80`, `order_reconciliation.py:23-42`).
  Dhan/Kite trades get no position reconciliation, no fill verification, no submission
  reconciliation.
- **G-S6** — `broker_adapter.py:26` declares `place_market_buy(..., product="MIS")`, but
  `FyersAdapter:400`, `AngelOneAdapter:525`, `ICICIBreezeAdapter:582` omit `product`. Any call
  site passing `product=` raises `TypeError`. All three also hardcode `exchange="NFO"`, so
  SENSEX would route to the wrong exchange.
- **G-S7** — `fast_orders.py:103-108` `get_margin` requests segment `"SEC"` and reads
  `equity.available_margin` for an **F&O** margin gate. `broker_adapter.py:234`
  (`KiteAdapter`) has the same defect.
- **G-S8** — `copytrade/tasks.py:120-122` downgrades a live failure to paper
  (`except Exception: is_paper = True`) after the broker has already accepted the order; the
  real position becomes invisible to the AutoTrade-only reconciler.
- **G-S9** — `order_fill_verifier.py:145-163` re-entry is uncapped and unkeyed: a real BUY for
  `remaining_qty` with no cap against `trade.quantity`. The reconciler only flags
  `broker qty < expected` (`position_reconciler.py:199-203`), so over-fill is invisible.
- **G-S10** — Paper mode is the effective default in practice: `AutoTrade` shows
  **86/86 trades `paper_trade=True`, all `CLOSED`. Zero live executions recorded.**

### 8.4 FALSE POSITIVES (checked and disproved)

| Claim | Verdict |
|---|---|
| `publicapi` exposes an order endpoint | **FALSE** — all 13 handlers are read-only |
| `signal_engine_v2.py` is the master engine | **FALSE** — the file does not exist; `marketdata/master_signal_engine.py` is the authority. Stale doc references only |
| `TradeSignal` dedup is broken | **FALSE** — `accounts/models.py:426-431` defaults `strategy_source="TREND"`, which the dedup filter matches |
| Reconciler auto-closes on broker API outage | **FALSE** — `position_reconciler.py:121-126` returns on exception with no correction |
| Fyers/AngelOne/ICICI live in the main path | **FALSE** — blocked at `tasks.py:709-712` and `live_readiness.py:70-74` (but reachable via G-S1) |
| Paper trades lack duplicate protection | **FALSE** — `fast_orders.py:445-453` claims before branching on paper |
| `reconcile_all_live_users` is unwired | **FALSE** — scheduled at `trading_assistant/settings.py:860` |
| Lot sizes disagree across modules | **FALSE today** — `instrument_lookup.py:13-19` and `get_index_config` defaults both give NIFTY 65 / BANKNIFTY 30 / SENSEX 20. Divergence is a *future* risk (static dict bypasses the admin-editable config) |

---

## 9. DUPLICATE IMPLEMENTATIONS

- **Premium pricing — 10+ copies.** `_bs_premium` (×2), `_bs_price` (×2), `_bs_atm` (×2),
  `_atm_premium_estimate` (×2), `_atm_premium` (×2). Two are *materially different*:
  `marketdata/signal_engine.py:291` is a real Black-Scholes with `r=0.05`, while
  `strategy/deployment_engine.py:27-35` is a crude
  `strike*vix/100*sqrt(3/365)/2.5` heuristic with a **hardcoded `dte=3`** — and that heuristic
  feeds `FastExecEngine` entry levels, i.e. it reaches orders.
- **Lot size source of truth — split.** `autotrade/services/instrument_lookup.py:13-19` uses
  a static `LOT_SIZES` dict, bypassing the admin-editable `marketdata.get_index_config()`
  used by `strategy/plugins/utils.py:188-193`. An admin change to `IndexConfig` would
  half-apply.
- **Regime classification — shared, correctly.** `_classify_regime` is imported by both
  `mbie/similarity.py:54` and `mbie/p4_event_path.py:77` from
  `marketdata/signal_engine.py`. This is *good* reuse — and it is exactly what exposes the
  vocabulary mismatch in §4.3.
- **MBIE `SAMPLE_TIERS` duplicated.** `mbie/monitoring.py:195-204` re-hardcodes the tier
  thresholds as literals even though `SAMPLE_TIERS` is imported at `:42` and never used.
  (The literals do currently agree with the tuples — duplication, not divergence.)
- **Mislabelled constant typo.** `monitoring.py:59` `PRECENT_DRIFT_THRESHOLD` should be
  `PERCENT`.

---

## 10. PERFORMANCE / SCALABILITY

Measured on real data — **no scalability risk in the research path**:

| Operation | Measured | Extrapolation |
|---|---|---|
| `outcome_table_for_day` (75 bars, 1 day) | **0.12 s** | 30 days ≈ 3.5 s; 250 days ≈ 0.5 min |
| `extract_features` | **0.0005 s/bar** | negligible |
| `similar_states_to` (3,761 samples) | **35.9 s** | acceptable, and it is a daily-scale job |
| `realtime_ai_sweep` (live path, 3 indices) | **1.04 s** | per-minute beat — fine |

Two algorithmic smells, neither currently harmful:
- `_structure_label` (`similarity.py:244-255`) is **O(n²) per bar** and is called once per
  decision → O(n³) per day. At n=75 that is trivial; it would hurt at 1-minute bars.
- `_cvd_at` (`similarity.py:224-236`) re-accumulates the cumulative delta from scratch for
  every bar → O(n²) per day, and a correct `cvd_net_z` would need a rolling window to stay
  O(n).

The performance risk is **not** compute. It is that the expensive research path is not
running at all.

---

## 11. FINDINGS BY CLASSIFICATION

### CONFIRMED BUG (5 in live code, 15 in dead code)
Live: **B13** graph reads nested schema flat · **B14** `review.py` non-existent
`trigger_reasons`/`missed_reasons` · **B15** `purge_overlapping` no-op · **B16** embargo
minutes/days unit mismatch.
Trading plane: **S1** `eod_close_all` never places exit order · **S2** P&L booked at entry
price · **S3** `remaining_open_qty` floors at 1 · **S4** cancelled SL not restored on failure.
Dead: **B1**–**B12**, **B17**, **B18** as detailed in §5.

### CONFIRMED GAP (13 MBIE, 10 trading)
**B5** 0/796 decisions pass the P8 gate · **G1** 36% of MBIE production-dead ·
**G2** P7 and P11 never built · **G3** no frontend consumer for either MBIE API ·
**G4** `TrapEpisode` 0 rows, no writer, evidence always `[]` · **G5** orphan migration
`mbie/traps/migrations/0001_initial.py` · **G6** VIX coverage 12/30 days → 18 days yield 0
decisions (`NO_VIX`) · **G7** 2026-09-25 has 31/75 bars · **G8** no calibration
implementation anywhere (no Brier/ECE/reliability curve) despite explicit claims ·
**G9** LLM running on deterministic fallback (50 fallback / 42 gateway warnings) ·
**G10** execution differences unmeasurable — 86/86 paper, 0 live · **G11** shadow outcomes:
16 `LiveAIObservation` rows, no outcome field · **G12** unregistered `mbie/traps/apps.py` ·
**L2** day-close VIX used as constant vol for the whole-day synthetic premium path.
Trading: **G-S1**…**G-S10**.

### FALSE POSITIVE (8)
`_structure_label` full-array leak · `include_current_day` default leak · P6 "uses today's
close" · kmeans fitted on full corpus · `publicapi` order endpoint ·
`signal_engine_v2` as master engine · `TradeSignal` dedup broken · lot sizes currently
disagree · reconciler auto-closes on outage · Fyers/AngelOne/ICICI in the main path.

### OPTIONAL IMPROVEMENT (4)
`reconstruction.py:78` `BEHAVIORAL_EVENT_TYPES` — single occurrence repo-wide, unused.
`ai/gateway.py:257` `reset_circuit` — no caller, but a reasonable manual-reset API.
`monitoring.py` tier thresholds duplicating `SAMPLE_TIERS`.
`PRECENT_DRIFT_THRESHOLD` typo.

### UNRELATED (1)
`autotrade` `CircuitBreaker[ws]` typing observations surfaced by name-collision grep — outside
MBIE scope. Note that `autotrade/services/execution_guard.py:202 reset_circuit_breaker` and
`mbie/ai/gateway.py:257 reset_circuit` are **different** objects; the MBIE one is genuinely
dead.

---

## 12. WHAT IS GENUINELY GOOD

An audit that only lists defects misrepresents the system. These properties were verified as
correct and should be preserved:

1. **The LLM boundary is real and correctly enforced** (§7) — prompt-level prohibition of
   execution authority, read-only output sink, deterministic fail-closed degradation.
2. **The leakage discipline in the research code is sound** (§6.1) — T-frozen features,
   strictly-after-T outcome windows, train-only clustering and normalisation, explicit
   `CURRENT_DAY` exclusion. When this code runs, it will not cheat.
3. **Honest degradation is a consistent design principle.** `NO_VIX`, `EMPTY_DAY`,
   `INSUFFICIENT_RECENT`, `INSUFFICIENT_TRAIN`, `data_gaps`, gap codes, `None` rather than
   fabricated values. The codebase repeatedly chooses "no data" over "invented data" — this is
   why the blockers are *visible* rather than silently producing plausible nonsense.
4. **The live real-time plane works**: 5,813 `HistoricalMarketState` rows, 82 `TradeMemory`
   rows, a 1.04 s sweep, a working `MarketState` contract on `/marketdata/daily-setup/`, and
   canonical PCR shared by three option-chain modules.
5. **Sample-size honesty is present**: `SAMPLE_TIERS`, `MIN_PATTERN_SAMPLES`, and the
   `MINIMAL`/"too few samples to be evidence of recurring structure" tier exist and are
   correctly worded.

---

## 13. MINIMAL SET TO MAKE MBIE RESEARCH-VALID

Not implemented — this is the audit's recommendation only. In dependency order:

1. **B1** — fix the `outcome_table_for_day` call in `patterns.py:219` (pass
   `load_day_bars(...)` for `bars`, drop `interval`). Without this nothing downstream runs.
2. **B2** — emit `cvd_net_z` (rolling z-score of `_cvd_at`). The tape is present and the key
   format already matches.
3. **B4** — reconcile `REGIME_SCORE` with `_classify_regime`. Either add
   `CALL_DOMINATED`/`PUT_SUPPORTED`/`RANGE_BOUND` mappings, or have `_regify_regime` return
   the canonical labels. Also decide what to do about `pcr = 0.00` on every intraday bar.
4. **B3/G7** — populate `volume` on the 5m tier, or source it from `OrderFlowBar`; and close
   the bar-completeness gap (31/75 bars on 2026-09-25).
5. **G6** — backfill daily VIX. At 40% coverage, two-thirds of trading days contribute
   nothing.
6. Only then re-measure. **Target: `PASS full 9-dim gate > 0` and `>= MIN_PATTERN_SAMPLES (8)`.**
7. **L2** — source the VIX used for the premium path from an as-of-T value, not the day close,
   to honour the P1 contract.
8. Then wire P13 monitoring into the beat schedule and fix **B9-B12, B18**; and re-run
   walk-forward with a **working** `purge_overlapping` (**B15**) and a correctly-united
   `embargo_days` (**B16**).

Until step 6 is met, **no claim about discovered patterns, pattern decay, calibration,
expectancy, or MBIE meta-labeling decisions is supported by evidence.**

---

## 14. UNVERIFIED / LIMITS

Stated honestly rather than guessed:

- Whether graph LLM calls ever *succeeded* (only 50 fallback warnings exist on disk; no
  success logs).
- Which process originally wrote the 5,813 `HistoricalMarketState` rows.
- `mbie/robustness.py` and `mbie/validation.py:139 walk_forward_validation` behaviour — never
  executed (zero callers); an earlier probe with wrong argument shapes was discarded.
- `mbie/temporal/detector.py:73` — never executed, zero references.
- `mbie/traps/services.py` non-graph helpers (4 of 6) — no confirmed callers.
- Current live output of `/api/v2/realtime/{index}/insight` — Redis TTL 600 s had expired and
  no Celery/FastAPI process was running during the audit.
- `mbie/state.py` on a *trading* day — tested on a Sunday (market closed), so price/option
  fields returned `null`; structure fields populated correctly.
- `mbie/monitoring.py:_get_feature_vector` is dead even inside its own module — no exported
  function calls it.

---

## 15. ATTESTATION

- No source file was created, modified, moved or deleted during this audit other than this
  report.
- No commit was made.
- No broker order of any kind was placed; no broker API was contacted.
- No LLM provider was invoked.
- All database access was read-only.
- All prior MBIE reports were treated as untrusted claims and independently re-derived from
  source. Where this report contradicts a prior report, this report reflects the source code.

**End of report.**
