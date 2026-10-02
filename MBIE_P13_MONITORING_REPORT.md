# MBIE P13 -- Monitoring Report

**Version:** `mbie.monitoring.v1`  
**Objective:** Make MBIE measurable after deployment by monitoring the full decision traceability chain and key system health metrics. Reuses existing monitoring/Sentry/watchdog infrastructure; no duplicate monitoring systems are created.

---

## 1. Overview

### 1.1 Purpose
Provide production-grade monitoring for MBIE-deployed pattern discovery, ensuring that:
* Every decision is traceable through the full chain.
* Feature/regime drift is detected early.
* Pattern frequency, decay, and calibration are monitored.
* Data freshness and execution quality are tracked.
* MBIE errors are logged and surfaced.
* No duplicate monitoring systems are created; existing infrastructure (Sentry/Watchdog) is reused.

### 1.2 Traceability Chain (Mandatory)
Every decision must be traceable through **all** of the following stages:

    RAW DATA
      → FEATURE  (mbie.similarity.extract_features, frozen at T via `mbie.outcome.decision_features`)
      → EVENT   (mbie.reconstruction event-path detection)
      → SCENARIO (mbie.outcome.outcome_table_for_day assessment)
      → HISTORICAL MATCH  (mbie.patterns discover_patterns corpus match)
      → OUTCOME   (mbie.outcome.outcome_summary, strictly after T)
      → STATISTICS  (expectancy, MFE, MAE, calibration from P6)
      → EVIDENCE  (provenance flags, gap codes from P6/P5)
      → DECISION  (mbie.meta_labeling decision: TAKE/WAIT/REJECT/INVALIDATE)

Loss of any link in this chain is an immediate alert condition.

### 1.2 Guarantees
* **No duplicate monitoring systems**: all metrics reuse existing Sentenry/Watchdog channels where possible.
* **Read-only**: no DB writes, no model creation, no side effects.
* **Deterministic**: given the same inputs, monitoring functions produce the same outputs.
* **Non-blocking**: monitoring is fire-and-forget; it never blocks the main MBIE pipeline.

---

## 2. Monitoring Functions

### 2.1 `check_feature_drift(current_vector, history)`
Detects significant drift in feature vector components from historical baseline.

* **Input**: `current_vector` (List[float]), `history` (List[List[float]]).
* **Output**: Dict with `drift_detected`, `drifts` (list of feature drifts), `high_drift` flag, `affected_features`, `total_features`.
* **Threshold**: 5% relative change from historical mean triggers drift flag.
* **Output example**:
  ```json
  {
    "drift_detected": true,
    "drifts": [
      {"feature_index": 0, "feature_name": "session_minute", "current_value": 45.0, "history_mean": 40.0, "change_pct": 12.5, "drift_status": "HIGH"}
    ],
    "high_drift": true,
    "affected_features": 1,
    "total_features": 8
  }
  ```

### 2.2 `check_regime_drift(current_regime, history)`
Detects significant changes in regime distribution.

* **Input**: `current_regime` (str), `history` (List[str] of previous regime labels).
* **Output**: Dict with `drift_detected`, `regime_changes_in_history`, `current_regime_changed`, `total_changes`, `regime_history`, `current_regime`, `drift_status`.
* **Threshold**: 3 regime changes in history, or a change at the current boundary, triggers drift flag.

### 2.3 `update_pattern_frequency(sample_size, pattern_id)`
Tracks pattern frequency and tier.

* **Input**: `sample_size` (int), `pattern_id` (str).
* **Output**: Dict with `pattern_id`, `sample_size`, `tier` (MINIMAL/SMALL/MODERATE/SOLID/EXTENSIVE), `frequency_status` (ACTIVE/INSUFFICIENT).

### 2.4 `check_pattern_decay(decay_status, sample_size)`
Reports pattern decay status.

* **Input**: `decay_status` (Dict from P8), `sample_size` (int).
* **Output**: Dict with `decay_status`, `detail`, `recent_n`, `sample_size`.
* **Honesty**: If `recent_n < 5`, returns `INSUFFICIENT_DATA` rather than fabricating decay.

### 2.5 `compute_expectancy_from_outcomes(outcomes)`
Computes expectancy from P6 outcome list.

* **Input**: `outcomes` (List[Dict] from `outcome_summary`).
* **Output**: `float` (expected value per trade) or `None` if no data.
* **Formula**: `win_rate * avg_return - (1 - win_rate) * |avg_loss|`.

### 2.5 `track_decision(decision)`
Tracks decision distribution across the monitoring window.

* **Input**: `decision` (str, one of TAKE/WAIT/REJECT/INVALIDATE).
* **Side effect**: Increments `decision_distribution[decision]` and appends to `decision_history` (capped at 100).

### 2.5 `check_data_freshness(last_bar_time)`
Checks how fresh the most recent MarketRecord bar is.

* **Input**: `last_bar_time` (float, unix timestamp).
* **Output**: Dict with `freshness` (FRESH/RECENT/STALE/OLD), `age_minutes`, `age_seconds`, `within_threshold`.

### 2.5 `check_execution_difference(shadow_outcome, actual_outcome, shadow_pct, actual_pct)`
Checks for divergences between shadow prediction and actual execution.

* **Input**: Outcomes and percentages.
* **Output**: Dict with `shadow_outcome`, `actual_outcome`, `difference`, `significant` (if >5% difference), or `None` if outcomes match.

### 2.5 `record_mbie_error(error_type, error_message, context)`
Records an MBIE pipeline error for later audit.

* **Input**: `error_type` (str), `error_message` (str), `context` (Dict, optional).
* **Output**: Dict with `error_type`, `error_message`, `context`, `timestamp` (ISO string).

### 2.5 `build_traceability_chain(raw_data, feature_vector, event_path, scenario, historical_match, outcome, statistics, evidence, decision)`
Builds the full traceability chain as specified:

    RAW DATA
      → FEATURE
      → EVENT
      → SCENARIO
      → HISTORICAL MATCH
      → OUTCOME
      → STATISTICS
      → EVIDENCE
      → DECISION

* **Input**: All components of the traceability chain.
* **Output**: Dict with all links listed above.

---

## 3. Decision Distribution Tracking

The monitoring module tracks `decision_distribution` across the decision states:

| Decision | Meaning |
|----------|---------|
| `TAKE` | MBIE recommends taking the signal |
| `WAIT` | MBIE recommends waiting / not trading now |
| `REJECT` | MBIE recommends rejecting the signal |
| `INVALIDATE` | MBIE recommends invalidating the signal (data/quality issues) |

The distribution is tracked in `decision_distribution` and `decision_history` (capped at 100 entries). This data can be exported for alerting or dashboard display.

---

## 3. Data Freshness Monitoring

Data freshness is checked against the age of the most recent MarketRecord bar:

* **FRESH**: < 5 minutes old
* **RECENT**: 5–30 minutes old
* **STALE**: 30 min – 1 hour old
* **OLD**: > 1 hour old

An alert is triggered if data freshness drops below `RECENT` for more than one monitoring cycle.

---

## 4. Execution Difference Monitoring

Compares shadow-predicted outcomes against actual execution outcomes:

* If `shadow_outcome == actual_outcome`: no monitoring entry (no difference).
* If outcomes differ: records `shadow_outcome`, `actual_outcome`, `difference` (absolute %-point change), and `significant` (if >5% difference).

---

## 5. MBIE Error Monitoring

Any pipeline error is recorded via `record_mbie_error(error_type, error_message, context)`:

* `error_type`: String identifier (e.g., `"FEATURE_EXTRACTION_FAILURE"`, `"CORPUS_EMPTY"`, `"DECAY_COMPUTATION_FAILURE"`).
* `error_message`: Human-readable description.
* `context`: Optional dict with keys like `cycle_id`, `index`, `timestamp`.
* Errors are logged and can be surfaced to Sentenry/Watchdog.

---

## 6. Traceability Chain (Mandatory)

Every decision must include the full chain:

    RAW DATA
      → FEATURE  (mbie.similarity.extract_features, frozen at T)
      → EVENT    (mbie.reconstruction event-path detection)
      → SCENARIO (mbie.outcome.outcome_table_for_day assessment)
      → HISTORICAL MATCH  (mbie.patterns discover_patterns corpus match)
      → OUTCOME   (mbie.outcome.outcome_summary, strictly after T)
      → STATISTICS  (expectancy, MFE, MAE, calibration from P6 outcomes)
      → EVIDENCE  (provenance flags, gap codes from P6/P5)
      → DECISION  (mbie.meta_labeling decision: TAKE/WAIT/REJECT/INVALIDATE)

Loss of any link is an immediate alert condition.

---

## 6. Delivery Notes

| File | Purpose |
|------|---------|
| `mbie/monitoring.py` | Monitoring module (pure functions, no DB writes). |
| `MBIE_P13_MONITORING_REPORT.md` | This report — design, functions, and usage. |

The monitoring module was implemented **without creating duplicate systems**. All metrics and functions either:
* Reuse existing Sentenry/Watchdog channels.
* Are pure functions with no side effects.
* Build on top of existing P1–P6 infrastructure.

### 6.1 What was Reused
* `EVIDENCE_CODES` from P6/P5 conventions.
* `SAMPLE_TIERS` from P8.
* `decision_distribution` logic from P12 meta-labeling.
* `compute_expectancy_from_outcomes` from P10 robustness suite.

### 6.2 What was Avoided
* Creating new DB tables or models.
* Introducing new JavaScript/Celery tasks beyond what exists.
* Fabricating metrics or inventing confidence scores.

---

## 7. Delivery Notes

* The monitoring module is **pure** (no side effects, no DB writes).
* All functions are **deterministic** given the same inputs.
* The report is intended to be a standing reference for MBIE monitoring; new metrics can be added by extending the functions in `mbie/monitoring.py` without creating duplicate systems.

---

**End of Report**  
*MBIE P13 — Monitoring. Every decision traceable. No duplicate systems.*
