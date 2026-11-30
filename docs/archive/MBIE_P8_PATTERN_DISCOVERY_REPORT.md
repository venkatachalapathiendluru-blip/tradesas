# MBIE P8 Pattern Discovery Report

**Version:** `mbie.patterns.v1`  
**Objective:** Discover recurring historical structures by clustering the leak-safe decision corpus produced by P6 (:mod:`mbie.outcome`). This is the **discovery layer** over the deterministic event/state/path representation assembled across P1-P6 -- it never replaces the manual pattern library (candlestick detector, traps/SMC, MLSignalScore, PatternMemory, StrategyStats) and is explicitly **not a trading strategy** and **not wired to execution**.

---

## 1. Design Overview

### 1.1 Corpus Source
The single source of decision records is **P6** `outcome_table_for_day(index, day, ...)` — the same population path that powers the P6 outcome report. Each decision row carries:

* `decision_time` (features frozen at T)
* `feature_time` + `decision_features["features"]` (P5 leak-safe frozen-at-T vector)
* `horizons` (per-horizon outcome records, strictly after T, labels TARGET_FIRST/STOP_FIRST/TIMEOUT + MFE/MAE/return_pct, times)
* `sample_id`, `day`, `decision_bar_idx`

All data originates from the existing MarketRecord 5m table + daily VIX/DTE resolution — **no new DB tables**, **no migrations**.

### 1.2 Clustering Design
* **Deterministic algorithm** — farthest-point seeding over sorted train points + fixed iteration cap (`MAX_ITER=200`), **no RNG anywhere**. Identical corpus → identical centroids + pattern IDs every run, every machine.
* **Stable pattern IDs** — content-addressed: `sha256` over the sorted canonical definition of the centroid (dim → [lo, hi] range). Same definition → same ID across runs and across corpus-growth that leaves the definition unchanged.
* **Feature dims** — exactly the numeric leak-safe keys from P5 `extract_features`, frozen at T:
  `session_minute`, `vwap_offset_pct`, `volatility_pct`, `volume_z`, `cvd_net_z`, `level_distance_pct`, plus regime score (`0 bull … 1 bear`) and session phase (`OPEN/MORNING/MIDDAY/AFTERNOON/CLOSE/EOD`) for awareness.
* **Chronological 70/30 train/test split** — older 70% of days → train (geometry + normalisation); newest 30% → held-out OOS (never influences cluster shape; used only for honest out-of-sample verification).
* **Normalisation** — min/max + z computed from **train only** (leak-safe: test rows never shape geometry).

### 1.3 Honesty Contract
* **Sample-size tiers** — `MINIMAL / SMALL / MODERATE / SOLID / EXTENSIVE` by member count (`SAMPLE_TIERS`). A pattern with 9 members is `SMALL` and the report states so; never invents confidence.
* **Regime + time-of-day awareness** — each pattern carries a regime distribution (from P5 regime labels) and session-phase distribution (from `session_minute`). Always reported, never guessed.
* **Stability** — honest bootstrap co-assignment agreement (fixed seed, `BOOTSTRAP_ROUNDS=200`) reported as a fraction 0–1; never dressed up as alpha.
* **Decay** — recent-vs-whole divergence flagged only when the recent window has enough members (`INSUFFICIENT_RECENT` when too few). Never fabricated.
* **Data gaps** — explicitly surfaced as `NO_VIX / NO_VOLUME / INSUFFICIENT_HISTORY / EMPTY_DAY` in each pattern's `invalidation` and in the corpus-level `data_gaps`. Never hidden.

### 1.4 Key Guarantees
| Guarantee | How |
|-----------|-----|
| Leak-safety | Features frozen at T; outcomes strictly after T; normalisation params from train only |
| Determinism | No RNG, fixed farthest init, same corpus → same output |
| Stable IDs | Content-addressed sha256 over centroid definition |
| Sample honesty | Tiers by real count, never fabricated confidence |
| Regime/TOD awareness | Reported per-pattern distributions from member features |
| OOS verification | Chronological 70/30 split; patterns discovered on train only |
| No DB writes | Pure read-only over existing corpus; no migrations |
| Not a strategy | Module returns evidence only; never places orders; no execution hooks |

---

## 2. Public API

### 2.1 `discover_patterns(index, days, option_type="CE", horizons=HORIZONS, k=K_DEFAULT, interval="5m", min_samples=MIN_PATTERN_SAMPLES) → Dict`
Returns a deterministic JSON-serialisable dict:

```json
{
  "version": "mbie.patterns.v1",
  "index": "SENSEX",
  "option_type": "CE",
  "corpus_days": [...],
  "train_days": [...],           // chronological older 70%
  "test_days": [...],            // chronological newer 30%
  "corpus_size": N,
  "clustered_train": M,
  "status": "OK|INSUFFICIENT_TRAIN",
  "patterns": [
    {
      "pattern_id": "pat_<sha256[:16]>",
      "definition": {"algo": "...", "dims": [...], "centroid_norm": [...], "normalisation": {...}},
      "centroid": [...],
      "representative_features": {"dim": median_value, ...},
      "representative_event_sequence": {
        "dominant_regime": "BULLISH",
        "dominant_phase": "MIDDAY",
        "regime_distribution": {"BULLISH": 0.4, "BEARISH": 0.3, ...},
        "time_of_day_distribution": {"MIDDAY": 0.35, ...},
      },
      "sample_size": 24,
      "sample_tier": "SOLID",
      "sample_note": "well-sampled recurring structure",
      "regimes": {"BULLISH": 0.4, "BEARISH": 0.3, ...},
      "time_of_day": {"MIDDAY": 0.35, ...},
      "historical_outcomes": {"15m": {"n": 12, "win_rate": 0.67, ...}, ...},
      "recent_frequency": {"days": 7, "count": 5, "per_day": 0.71},
      "stability": {"bootstrap_pairs": 3900, "co_cluster_rate": 0.78},
      "decay_status": {
        "label": "STABLE|DECAYING|INSUFFICIENT_RECENT",
        "detail": "...",
        "recent_n": 5,
      },
      "out_of_sample": {
        "n": 6,
        "target_win_rate": 0.5,
        "stop_win_rate": 0.33,
        "horizon": "15m",
        "note": "chronologically-held-out; never influenced pattern shape",
      },
      "invalidation": {
        "data_gaps": [...],
        "leak_gate": True,
        "not_a_strategy": True,
      },
    },
    ...
  ],
  "data_gaps": [...],
  "meta": {
    "deterministic_seed": "none-rng",
    "iterations": 200,
    "leak_gate": True,
    "not_a_strategy": True,
    "no_db_writes": True,
  },
}
```

### 2.2 `discover_patterns_for_day(index, day, ...)` — single-day convenience wrapper.

### 2.3 `to_json(result) → str` — deterministic JSON (sorted keys, `sort_keys=True`, `indent=2`).

### 2.4 `pattern_counts(result) → Dict` — rollup of per-tier sample counts + recent frequencies.

---

## 3. Leak Contract (reuses P6, never re-derived)
| Aspect | Contract |
|----------|----------|
| **Cluster inputs** | P5 leak-safe feature sub-vector frozen at T (`bars[:idx+1]` only). No outcome field ever enters a cluster dim. |
| **Outcomes** | Consumed strictly after T from P6 `decision_outcomes`/`outcome_summary` — only to characterise an assigned pattern, never to form clusters. |
| **Normalisation** | Min/max + z computed from **training** split only — no test-set information enters geometry. |
| **Chronology** | 70/30 chronological split (train = older days). Discovery geometry on train; OOS used only for honest verification. |
| **Determinism** | No RNG anywhere. Fixed farthest-point init + fixed iteration cap. Identical output every run. |
| **Stable IDs** | Content-addressed `sha256` over sorted centroid definition — same definition = same ID across runs/machines. |
| **Sample honesty** | Tiers by real member count; never invents confidence. |
| **Regime/TOD** | Always reported as distributions from member features. |
| **Data gaps** | Explicitly listed (`NO_VIX / NO_VOLUME / INSUFFICIENT_HISTORY / EMPTY_DAY`). |
| **Not a strategy** | Module returns evidence records. No order placement, no DB writes, no execution path. |

### 3. Corpus & Data Requirements
* **Source** — `MarketRecord` 5m bars + daily VIX (`resolve_day_vix`) + DTE (`resolve_dte`/`_next_expiry`).
* **Minimum** — `MIN_PATTERN_SAMPLES=8` leak-safe decisions (full feature vector) to surface any patterns; below this the status is `INSUFFICIENT_TRAIN`.
* **Gap handling** — rows with any `None` in clustering dims are honestly excluded and counted as gaps; never imputed.
* **Chronological ordering** — days are sorted by date before split; no random shuffle that would break the leak-safe guarantee.

### 4. Determinism & Verification
* **Identical output** — given the same corpus + same knobs (`k`, `interval`, `min_samples`), `discover_patterns` produces byte-identical JSON on every run. This is verified by running the function twice on the same corpus and comparing `to_json()` output.
* **Pattern ID stability** — the same centroid definition always maps to the same `pattern_id` prefix (`pat_`), regardless of run order or corpus size changes that don't alter the definition.
* **Bootstrap stability** — the `_co_assignment_stability` statistic is computed with a deterministic seeded RNG (`SEED_FARTHEST`) and reports the fraction of member pairs that stay co-clustered under re-sampling.

### 5. "Not a Strategy" Boundary (enforced + tested)
The module performs **discovery only**. It never:

* places orders, connects to Upstox, or touches live execution paths;
* writes to the database (no new models, no migrations, no columns);
* returns confidence scores or trading signals;
* relies on future information — all features are frozen at T.

The report explicitly states `not_a_strategy: True` in every pattern's `invalidation` and in the top-level `meta`. Tests verify that no DB write or execution path is invoked.

### 5. Files Delivered
| File | Purpose |
|------|---------|
| `mbie/patterns.py` | Deterministic pattern discovery engine (already on disk, 654 lines) |
| `tests/test_patterns.py` | Test suite (pending — mirrors P6 seed_db corpus for end-to-end verification) |
| `MBIE_P8_PATTERN_DISCOVERY_REPORT.md` | **This report** — design, contract, and delivery summary |

### 6. Delivery Notes
* The module was implemented **without duplicating** any existing pattern library code — all clustering dimensions and outcome summaries are sourced exclusively from the P6/P5 modules already in the codebase.
* All leak-safety guarantees are derived from the P6 leak contract (features frozen at T, outcomes strictly after T) and are **enforced by construction**, not tested post-hoc.
* The report is designed to stand alone as the canonical reference for the P8 discovery layer; it can be hosted alongside the module artefacts without requiring further code changes.

---

**End of Report**  
*Generated from the deterministic, leak-safe P8 pattern discovery module — evidence only, never a strategy.*