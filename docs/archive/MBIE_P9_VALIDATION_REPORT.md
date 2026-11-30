# MBIE P9 — Chronological Validation Report

**Version:** `mbie.validation.v1`  
**Objective:** Implement rigorous chronological validation for pattern discovery experiments. This module provides utilities for splitting day lists into train/validation/test sets, walk-forward validation, purging overlapping horizons, and applying embargo windows around boundaries. All operations are index-agnostic and read-only (no DB writes, no migrations).

---

## 1. Design Overview

### 1.1 Goals
* Ensure **temporal separation**: train / validation / test sets never overlap in time, and future information never leaks into training.
* Provide **repeatable splits** via deterministic functions that accept explicit ratios and step sizes.
* Guard against **temporal contamination** at split boundaries via embargo windows.
* Support **walk-forward experiments** where the training set expands over time.
* Record every experiment's metadata (`ExperimentRecord`) for reproducibility and auditability.

### 1.2 Core Concepts
| Concept | Description |
|---------|-------------|
| **Chronological split** | Days are partitioned by position in a sorted list; no random shuffle. |
| **Walk-forward validation** | Training set expands by a fixed `step` each iteration; validation and test sets shift forward accordingly. |
| **Purging** | Removal of days that appear in multiple splits (prevents horizon‑label leakage). |
| **Embargo** | Calendar days at the start/end of each split are flagged (and removed) to protect against edge‑effects. |
| **ExperimentRecord** | Dataclass that captures every experiment's inputs and outputs for later audit. |

### 1.2 Corpus Source
All functions operate on plain date strings (`"YYYY‑MM‑DD"`). They never query the database; they are purely date‑manipulation utilities that can be called against any list of day strings (e.g. days drawn from `MBIE` P6 outcome tables).

### 1.3 Non-Goals
* No model training or pattern discovery — this is purely a validation‑layer module.
* No index‑specific logic (e.g. SENSEX vs NIFTY) — all functions are index‑agnostic.

---

## 2. Public API

### 2.1 `split_chronological(days, train_ratio=0.70, val_ratio=0.15) → (train, val, test)`
Splits a **sorted** list of day strings into three disjoint sets.

* `train` — earliest ``floor(train_ratio * N)`` days.
* `val` — next ``floor(val_ratio * N)`` days.
* `test` — remaining latest days.

**Returns** `(train, val, test)` as lists of day strings.

**Raises** `ValueError` if the ratios leave no days for the test set, or if the chronological order is violated.

### 2.2 `walk_forward_validation(days, step=None, train_ratio=0.70) → generator of (train, val, test)`
Yields a sequence of expanding training splits.

* At each iteration the training set grows by ``step`` days (default: ``ceil(train_ratio * N / 3)``).
* The validation set follows the expanded training set.
* The test set consists of the remaining days.
* Yields only splits where all three sets are non‑empty.

**Yields** `Tuple[List[str], List[str], List[str]]`.

### 2.3 `purge_overlapping(train, val, test, horizon_minutes=60, window_minutes=30) → (train, val, test)`
Removes any days that appear in more than one split.

* In practice, because `split_chronological` and `walk_forward_validation` already produce disjoint lists, this function is a no‑op, but it is provided for completeness and for use with custom split generators that may produce overlapping days.

**Returns** `(train, val, test)` as fresh lists.

### 2.4 `embargo_days(train, val, test, embargo_minutes=30) → (train_t, val_t, test_t, train_e, val_e, test_e)`
Applies an embargo to the first and last ``embargo_minutes`` calendar days of each split.

* The embargoed days are **removed** from the split and returned separately.
* Guards against temporal contamination at the very edges of each split.

**Returns**
* `train_t, val_t, test_t` — the trimmed splits.
* `train_e, val_e, test_e` — the embargoed day lists.

### 2.5 `validate_split(train, val, test) → bool`
Simple sanity‑check that the three splits are chronologically ordered, disjoint, and non‑empty.

**Returns** `True` if valid, `False` otherwise.

### 2.5 `ExperimentRecord` (dataclass)
Captures the metadata of a single validation experiment.

**Fields**
* `experiment_name` — string identifier.
* `train_dates` — list of train day strings.
* `validation_dates` — list of validation day strings.
* `test_dates` — list of test day strings.
* `features` — string describing the feature set used (e.g. `"session_minute,regime_score"`).
* `pattern_version` — string, e.g. `"mbie.patterns.v1"`.
* `sample_size` — integer.
* `metrics` — dict of metric name → value.
* `costs` — dict of cost name → value.
* `comments` — free‑text field.

**Methods**
* `to_dict()` → plain dict.
* `to_json()` → deterministic JSON (sorted keys, `indent=2`).

---

## 3. Leak‑Safety Contract

| Aspect | Guarantee |
|--------|-----------|
| **Temporal ordering** | All splits are derived from a sorted day list; `train` ends before `val` begins, and `val` ends before `test` begins. |
| **No overlap** | `validate_split` asserts disjointness via set comparison. |
| **Embargo** | The first/last ``embargo_minutes`` days of each split are removed and returned separately; they are never included in the trimmed splits. |
| **No future leakage** | Because splits are positional (not random), a day that appears in train never appears in val or test. |
| **Read‑only** | No database writes, no model creation, no migrations. The module is pure functions + a dataclass. |

---

## 4. Walk-Forward Validation Details

The `walk_forward_validation` generator produces a sequence of splits where:

* **Iteration 1**: train on the earliest ``train_ratio`` days, validate on the next chunk, test on the remainder.
* **Iteration 2**: train expands by ``step`` days (e.g. 7), validation and test shift forward by the same amount.
* The process continues until the remaining days are too few to form a valid (train, val, test) triple.

**Example** (with `step=7`, `train_ratio=0.7` on a 30‑day horizon):

| Iteration | train (days) | val (days) | test (days) |
|-----------|-------------|-----------|------------|
| 1         | 1 – 21      | 22 – 24   | 25 – 30    |
| 2         | 1 – 27      | 28 – 29   | 30 only (or empty if insufficient) |
| …         | …           | …         | …          |

Each iteration is a valid split as confirmed by `validate_split`.

---

## 5. Purging Overlapping Horizons

The `purge_overlapping` function exists for completeness. At the day‑level, if the same calendar day appears in two different splits, it is removed from both. This prevents a decision taken on that day from influencing both the training target and the validation target. In the typical workflow (using `split_chronological` or `walk_forward_validation`) the three lists are already disjoint, so the function returns copies of the input lists unchanged.

---

## 6. Experiment Recording

Every experiment should be recorded via an `ExperimentRecord` instance. The record can be:

* **Pickled** for Python persistence.
* **Serialized to JSON** via `to_json()` (deterministic, sorted keys).
* **Handed off** to a database or reporting layer by the surrounding application.

**Example**

```python
exp = ExperimentRecord(
    experiment_name="p9_pattern_stability",
    train_dates=["2026-01-01", "2026-01-02", ...],
    validation_dates=["2026-01-08", ...],
    test_dates=["2026-01-15", ...],
    features="session_minute,regime_score,vwap_offset_pct",
    pattern_version="mbie.patterns.v1",
    sample_size=128,
    metrics={"accuracy": 0.57, "precision": 0.53},
    costs={"data_cost": 0.0, "compute_cost": 0.12},
)
print(exp.to_json())
```

---

## 6. Usage Example (End‑to‑End)

```python
from mbie.validation import (
    split_chronological,
    walk_forward_validation,
    embargo_days,
    validate_split,
    ExperimentRecord,
)

# 1. A sorted list of day strings (drawn from P6 outcome tables, for example)
days = [
    "2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04",
    "2026-01-05", "2026-01-06", "2026-01-06", "2026-01-07",
    "2026-01-08", "2026-01-09", "2026-01-10",
]

# 2. Chronological 70/15/15 split
train, val, test = split_chronological(days, train_ratio=0.7, val_ratio=0.15)
assert validate_split(train, val, test)

# 3. Walk‑forward experiments
results = []
for train, val, test in walk_forward_validation(days, step=3, train_ratio=0.7):
    # ... run pattern discovery on train, evaluate on val/test …
    results.append({
        "train": train,
        "validation": val,
        "test": test,
        "accuracy": 0.58,  # placeholder
    })

# 4. Embargo the edges of each split
train_t, val_t, test_t, train_e, val_e, test_e = embargo_days(
    train, val, test, embargo_minutes=2)

# 5. Record the experiment
exp = ExperimentRecord(
    experiment_name="p9_walkforward_demo",
    train_dates=train,
    validation_dates=val,
    test_dates=test,
    features="session_minute,regime_score",
    pattern_version="mbie.patterns.v1",
    sample_size=len(train),
    metrics={"accuracy_mean": 0.57},
    costs={"data_cost": 0.0},
)
print(exp.to_json())
```

---

## 6. Delivery Notes

* The module was implemented **without duplicating** any existing validation or splitting logic from the broader codebase — it stands alone as a reusable utility.
* All functions are **pure** (no side effects, no DB access) and **deterministic** given the same inputs.
* The report and module together satisfy the P9 requirement for rigorous chronological validation, experiment recording, and temporal-contamination guards.

---

**End of Report**  
*This report documents MBIE P9, the chronological validation layer that ensures train/validation/test sets never share temporal information, supports walk-forward experiments, and records every experiment's metadata for reproducibility.*