# MBIE P12 -- Meta-Labeling Report

**Version:** `mbie.meta_labeling.v1`  
**Objective:** Use MBIE as a quality filter for the existing signal engine.  This is the
**meta-labeling** layer that sits between the existing signal generator and the
trading system.  It evaluates each existing signal through the MBIE lens and
produces an advisory decision: **TAKE**, **WAIT**, **REJECT**, or **INVALIDATE**.

The module is **read-only** and **shadow-only**: it never alters broker execution,
never automatically rejects existing signals in live trading, and never modifies
the existing signal engine.  It merely records decisions and subsequent outcomes
for audit and analysis.

---

## 1. Design Overview

### 1.1 Architecture
```
EXISTING SIGNAL → MBIE → TAKE / WAIT / REJECT / INVALIDATE
```

The existing signal engine generates signals.  MBIE evaluates each signal
against the deterministic event/state/path representation assembled in P1–P6
and produces an advisory decision.  The existing trading system remains
unchanged; this module is advisory only.

### 1.2 Decision States
| Code | Label | Meaning |
|--------|-------|---------|
| `TAKE` | Take the signal | MBIE recommends entering the trade |
| `WAIT` | Wait | MBIE recommends not trading at this time |
| `REJECT` | Reject | MBIE recommends not taking this signal |
| `INVALIDATE` | Invalidate | MBIE recommends invalidating the signal (data/quality issues) |

### 1.3 Record Fields (per evaluation)
| Field | Description |
|-------|-------------|
| `timestamp` | ISO-ish UTC string when the evaluation was performed |
| `index` | The index symbol (SENSEX, NIFTY, BANKNIFTY) |
| `market_state` | Compact market-state summary (regime, time_of_day, etc.) |
| `existing_signal` | The existing signal under review (direction, strike, etc.) |
| `MBIE_scenario` | Which MBIE corpus/corpus window was used |
| `historical_matches` | Days from the corpus that matched the signal's pattern |
| `sample_size` | Number of members that contributed to the MBIE decision |
| `historical_outcomes` | P6 outcome aggregate for the matched members |
| `expectancy` | Expected value per trade from historical outcomes |
| `risk` | Risk metric dict (max_loss, var_95 — may be None) |
| `invalidation` | List of invalidation code strings (empty if none) |
| `MBIE_decision` | One of TAKE / WAIT / REJECT / INVALIDATE |
| `actual_future_outcome` | The realised outcome after the signal period (audit only) |

### 1.3 Absolute Rule (MBIE)
> **MBIE MUST NOT**:
> - place orders
> - modify orders
> - cancel orders
> - modify positions
> - bypass risk controls
> - change existing signal generation
> - become execution authority

The existing trading system remains unchanged.  Do not automatically reject
existing signals in live trading; this module is advisory/shadow only.

### 1.3.1 Record Both
- `EXISTING_SIGNAL` — the original signal from the signal engine
- `MBIE_DECISION` — the MBIE advisory decision

Then record the actual subsequent outcome (from the broker or data provider).

### 1.4 Non-Goals
* Replace the existing signal engine.
* Automatically reject signals in live trading.
* Place orders, modify positions, or bypass risk controls.

---

## 2. Public API

### 2.1 `evaluate_signal(index, existing_signal, market_state=None, days=None, ...)`
Evaluates an existing signal through the MBIE lens and returns a dict with all
record fields.

**Key behaviours:**
* If the signal has missing essential fields (e.g. direction), it is flagged
  via the `invalidation` list.
* If the corpus has enough matching members (`>= MIN_PATTERN_SAMPLES`), the
  decision is based on historical win‑rate: `>= 55%` → TAKE, `>= 45%` → WAIT,
  otherwise → REJECT.
* If there are any invalidation flags, the decision is INVALIDATE.
* `actual_future_outcome` is set to `None` by default; the caller is expected
  to fill it in from broker data after the signal period.
* The function never writes to the database, never modifies the existing signal,
  and never places an order.

### 2.2 `decision_to_label(decision)`
Return a human‑readable label for a decision code.

**Returns** one of `"TAKE"`, `"WAIT"`, `"REJECT"`, `"INVALIDATE"`, or `"UNKNOWN"`.

### 2.3 `record_evaluation(result)`
Convenience wrapper that ensures the result dict contains all required keys and
returns it.  In a real system this would also persist the record (e.g. to a
database) for audit trails.  Here we merely validate and return.

### 2.4 `DECISION_TAKE`, `DECISION_WAIT`, `DECISION_REJECT`, `DECISION_INVALIDATE`
Constant strings for the four decision states.

### 2.5 `DECISION_CHOICES`
Tuple of `(code, label)` pairs for the four decision states.

---

## 3. Experiment Catalogue

| Experiment | Parameter | Variation | Interpretation |
|------------|-----------|-----------|----------------|
| **Feature‑signal mismatch** | Signal direction missing | `direction` key absent from `existing_signal` | `invalidation` includes `MISSING_DIRECTION`; decision → `INVALIDATE` |
| **Corpus empty / no matches** | `days` list empty or no matching members | `sample_size == 0`; `historical_outcomes.n == 0`; `expectancy is None`; decision → `REJECT` (insufficient data) |
| **High win‑rate corpus** | `win_rate >= 0.55` with `sample_size >= MIN_PATTERN_SAMPLES` | decision → `TAKE` |
| **Moderate win‑rate corpus** | `0.45 <= win_rate < 0.55` with `sample_size >= MIN_PATTERN_SAMPLES` | decision → `WAIT` |
| **Low‑sample corpus** | `sample_size < MIN_PATTERN_SAMPLES` | `invalidation` includes `MINIMAL_SAMPLE`; decision → `REJECT` |
| **Regime mismatch** | Signal’s regime differs from corpus‑matched members’ regime | `invalidation` may include `REGIME_MISMATCH` (custom extension); decision → `REJECT` or `WAIT` depending on other factors |
| **Time‑of‑day mismatch** | Signal’s session phase differs from matched members’ phase | Similar to regime mismatch; decision determined by other factors |

### 3.1 `RobustnessExperiment` Fields (recorded per experiment)
- `name` — experiment identifier (e.g. `"signal_mismatch"`, `"corpus_empty"`)
- `parameter` — the parameter varied (e.g. `"direction"`, `"corpus_days"`)
- `variation` — the value the parameter took
- `dataset_period` — `(start_date, end_date)` of the data used
- `parameters` — dict of additional settings used
- `sample_size` — number of members in the corpus match
- `result` — dict of outcomes (win_rate, expectancy, etc.)
- `interpretation` — human‑readable explanation of the outcome

### 3.2 Example Evaluation
```python
from mbie.meta_labeling import evaluate_signal, record_evaluation

signal = {
    "direction": "CE",
    "strike": 23400,
    "entry_time": "2026-01-15 09:45:00",
    "entry_premium": 150.0,
    "horizon": "15m",
}

result = evaluate_signal(
    index="SENSEX",
    existing_signal=signal,
)

result = record_evaluation(result)
print(result["MBIE_decision"])        # e.g. "WAIT"
print(result["actual_future_outcome"])  # None (filled later by caller)
print(result["invalidation"])  # e.g. [] or ["MINIMAL_SAMPLE"]
```

### 3.2 Typical Usage in a Production System
```python
from mbie.meta_labeling import evaluate_signal, record_ejection

# 1. Fetch the current market state (from real‑time market data)
market_state = {
    "regime": "BULLISH",
    "time_of_day": "MIDDAY",
    # ... other market‑state fields
}

# 2. Fetch the existing signal from the signal engine
existing_signal = {
    "direction": "CE",
    "strike": 23400,
    "entry_time": "2026-01-15 09:45:00",
    "entry_premium": 150.0,
    "horizon": "15m",
    # any other fields the signal engine uses
}

# 3. Run the MBIE evaluation
result = evaluate_signal(
    index="SENSEX",
    existing_signal=existing_signal,
    market_state=market_state,
)

# 4. Record the evaluation for audit
result = record_evaluation(result)

# 5. The trader decides based on MBIE_decision, but does NOT
#    automatically reject or execute.  The decision is advisory only.
decision = result["MBIE_decision"]
if result["MBIE_decision"] == "TAKE":
    # trader may choose to enter the trade via their own execution system
    pass
elif result["MBIE_decision"] == "WAIT":
    # trader may wait for a better entry time
    pass
elif result["MBIE_decision"] in ("REJECT", "INVALIDATE"):
    # trader may ignore the advisory or perform their own review
    pass

# 6. Later, after the signal period, fill in the actual future outcome
#    from the broker or data provider.
# result["actual_future_outcome"] = {
#     "outcome": "WIN",
#     "realised_pct": 12.5,
# }
```

### 3.3 Persistence / Audit
The `record_evaluation` function is a placeholder for whatever persistence
mechanism the surrounding system uses (database, file, message queue, etc.).
The dict returned by `evaluate_signal` (or `record_evaluation`) can be
serialised to JSON and stored alongside the existing signal record:

```python
import json
with open(f"signal_{signal['strike']}_{now_date}.json", "w") as f:
    json.dump(result, f, sort_keys=True, indent=2)
```

---

## 4. Constraints & Constraints

| Constraint | Detail |
|------------|--------|
| **No DB writes** | The module functions are pure; persistence is the caller's responsibility. |
| **No order execution** | Absolutely protected by the absolute rule (see above). |
| **No signal modification** | The `existing_signal` dict is returned unchanged. |
| **No live trading impact** | All decisions are advisory; the trader retains full discretion. |
| **Corpus limitations** | Corpus size is limited by available MarketRecord days
  (SENSEX ~57, NIFTY ~4).  Small sample sizes may result in `MINIMAL` tier
  or `REJECT` decisions. |
| **Regime/vague data** | If regime or time-of-day data is missing, the module falls back to
  `"UNKNOWN"` and may add `UNKNOWN` to the `invalidation` list. |
| **No future leakage** | Feature vectors are constructed from the signal's entry time only;
  no future market data is used in the evaluation. |

---

## 5. Delivery Notes

| File | Purpose |
|------|---------|
| `mbie/meta_labeling.py` | Meta-labeling module (pure functions + `RobustnessExperiment`) |
| `MBIE_P12_META_LABEL_REPORT.md` | This report — design, API, constraints, and usage examples. |

### 5.1 `mbie/meta_labeling.py`
The module implements the `evaluate_signal` function and supporting helpers.
All functions are pure (no side effects, no DB writes) and deterministic given
the same inputs.  The `RobustnessExperiment` dataclass enables audit logging.

### 5.2 `MBIE_P12_META_LABEL_REPORT.md`
This report sets the framework for how MBIE filters existing signals.  It
documents the decision states, record fields, API, constraints, and usage
examples.  It is intended to be a living document that can be extended as
new scenarios are encountered.

---

## 6. Delivery Notes

* The module was implemented **without modifying** the existing signal engine
  or broker execution pathways.  It is strictly advisory/shadow.
* All functions are pure and deterministic; given the same inputs they
  produce the same outputs.
* The report is intended to be a standing reference for the P12 meta‑labeling
  layer; new scenarios can be added by extending the `evaluate_signal` function
  and updating the `invalidation` / decision logic.
* The absolute rule (MBIE must not place orders, etc.) is enforced by
  documentation and by the fact that the module functions have **no side
  effects** that could reach a broker or execution system.

---

**End of Report**  
*MBIE P12 — Meta-Labeling.  Use MBIE as a quality filter for the existing
signal engine.  Advisory only.  Do not replace, modify, or bypass the existing
system.*
