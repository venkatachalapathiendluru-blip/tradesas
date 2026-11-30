# MBIE Phase 5 — Historical Similarity

**Module**: `mbie/similarity.py` · **Tests**: `tests/test_similarity.py` (20 passing)
**Requirement satisfied**: *"Historical Similarity: given current state T, find
historical intraday states similar to it, reusing existing market
memory/pattern infrastructure."*
**Committed to the P5 rules**: **no new database**, **leak-safe**, **reuse only**,
**evidence only — never a BUY/SELL directive**.

---

## 1. Corpus = existing stores, reconstructed per day (no new DB)

The corpus is built on demand from the **existing** `marketdata.MarketRecord` 5m
table, one day at a time, through the P3 pure reconstruction and the P4
event/path detectors. Per-day snapshots are cached in process memory
(`_CORPUS_CACHE`, keyed by `(index, day)`) — nothing is persisted to a new table.

| Index | 5m days | Bars | Representative capability |
|---|---|---|---|
| SENSEX | 57 | 4,275 (75/day) | Full |
| BANKNIFTY | 57 | 4,275 (75/day) | Full |
| NIFTY | 4 | 228 (last day 3 bars) | Honest gap below |

`sample_id` = the MarketRecord row PK. Rows carry the raw `vix`/`pcr`/`volume`
columns; on the 5m table these are `None`/`0` (not invented), which the feature
builder reads as missing dimensions (weight 0).

## 2. Reuse table (nothing re-implemented)

| System | Used for |
|---|---|
| `marketdata.services.swing_detector` | `_confirmed_swings`, `classify_structure_events`, `detect_choch`, `detect_displacement`, `compute_market_structure_score`, `compute_institutional_bias_score`, `determine_output`, `compute_opening_range` (existing thresholds only) |
| `marketdata.signal_engine._classify_regime` | regime dimension (same semantics as P4 `regime_reference`) |
| `mbie.reconstruction` (P3) | `reconstruct_day_from_data` (base events), `session_vwap_proxy`, `load_reference_context`, `load_tape_minute_deltas`, `ist_datetime`/`_iso` |
| `mbie.p4_event_path` (P4) | `reconstruct_day_p4_from_data` (UP/DOWN_MOVE, traps, paths) |
| `marketdata.night_engine._query_historical_validation` | already-existing historical lookup (reported as the seam for similarity in that module; not modified) |
| `optionchain.signal_engine_v2.build_historical_analog` | the project's pre-existing "until DB-backed pattern matching is wired in" stub — P5 supplies that backing, without touching the stub |

## 3. Feature dimensions → source feature → existing engine

| Dimension | Feature key | Source engine | Notes |
|---|---|---|---|
| Time of day | `session_minute` | session open (09:15) | minutes from open |
| Regime | `regime` | `_classify_regime(vix, pcr, change_pct)` | VIX/PCR historically unrecorded → change%-driven |
| Volatility | `volatility_pct` | rolling mean true-range% (window 5) | existing rule, no new constants |
| Structure | `structure` | P4 confirmed-swing walk → `determine_output` | exact P4 label |
| VWAP offset/side | `vwap_offset_pct`, `vwap_side` | `session_vwap_proxy` | |
| Volume | `volume_z` | 5-bar z-score | **gated**: all-zero volume days → `None` |
| Tape flow | `cvd_net` | `_cvd_at` over P3 tape deltas | **gated**: no `OrderFlowBar` → `None` |
| Intraday profile | `intraday_position`, `or_break` | day H/L + `compute_opening_range` | |
| Liquidity | `level_distance_pct`, `liquidity_sweep_seen` | prev/week H/L + OR levels; P3 `LIQUIDITY_SWEEP` | |
| Traps | `trap_set` | P4 trap event types | Jaccard |
| Event sequence | `event_tail` | merged P3+P4 event stream | last ≤3 event types |
| Recent narrative path | `active_path` | P4 active path label | `None` when target has no path |

Leak-safety of every feature: only bars `[:i+1]` and events/deltas with
`timestamp <= bar[i]` contribute. `day_bars_full` is used for exactly one thing —
the *per-day data-quality gate* ("does this day carry volume at all"), never a
value.

## 4. Scoring (documented caps only — no griped thresholds)

Weighted per-dimension scoring; a dimension is **active** only when both sides
carry a value. Inactive dimensions drop out of the denominator (honest: nothing
is guessed).

```python
SIM_DIMENSION_WEIGHTS      # time 0.25 · regime 0.20 · structure 0.20 · vwap 0.10 ·
                           # volatility 0.10 · volume_z 0.03 · cvd_net 0.03 ·
                           # profile 0.02 · liquidity 0.02 · traps 0.02 ·
                           # event_tail 0.02 · active_path 0.01
MATCH_DIM_THRESHOLD = 0.8  # per-dim "matched" report criterion
SIM_TIME_CAP_MINUTES = 90  # time score = 1 − Δmin/90, floors at 0
SIM_VWAP_CAP_PCT = 2.0     # vwap distance tolerance (same scale as usage elsewhere)
SIM_VOL_CAP_PCT  = 3.0     # volatility pct tolerance
SIM_LEVEL_CAP_PCT = 1.5    # level-distance tolerance (pre-open level buckets)
SIM_POS_CAP = 1.0          # intraday position is 0..1 by construction
SIM_MIN_HISTORY_BARS = 5   # a corpus bar needs ≥5 bars of history to co-feature
SIM_CURRENT_MIN_BARS = 3   # ...the live state needs ≥3 bars before searching
SIM_TOP_K = 20             # top samples returned
SIM_EXCLUDED_LIST_CAP = 5  # per-reason example cap in excluded_samples
```

All caps are scales for continuous features, documented constants (no magic
numbers inline). Categorical dims (regime/structure/vwap_side/or_break,
liquidity_sweep_seen, active_path) match exactly.

## 5. Return contract

```json
{
  "version": "mbie.similarity.v1",
  "index": "SENSEX",
  "state_sample_id": 16695,
  "evidence_only": true,
  "note": "Similarity is evidence only; this result is never a BUY/SELL directive.",
  "sample_count": 3976,
  "top_samples": [ { "rank", "sample_id", "day", "timestamp", "score",
                     "matching_dimensions", "feature_summary" } ],
  "dimension_weights": {...}, "active_dimensions": [...], "missing_dimensions": [...],
  "excluded_counts": {"INSUFFICIENT_HISTORY": 224},
  "excluded_total": 224,
  "excluded_samples": [ { "sample_id", "day", "timestamp", "reason" } ],
  "data_gaps": [ {"code": "NO_VOLUME_DATA", "detail": "..."},
                 {"code": "NO_ACTIVE_PATH", "detail": "..."} ]
}
```

## 6. Exclusions

`excluded_counts` / `excluded_samples` (capped at 5 examples per reason) report
every corpus bar that did **not** score and why:

| Reason | Rule |
|---|---|
| `INDEX_MISMATCH` | corpus feature carries a different index (cross-index corpus safety) |
| `CURRENT_DAY` | today (default: stripped before scoring; verifiable) |
| `INSUFFICIENT_HISTORY` | bar has `< SIM_MIN_HISTORY_BARS` bars of context (first 20 min) |

`data_gaps` honesty: `NO_VOLUME_DATA` (5m volume is 0 everywhere in this store),
`NO_TAPE_CVD` (tape exists only for 2026-09-17/18), `NO_ACTIVE_PATH` (target has
no narrative path yet), `INSUFFICIENT_CURRENT_HISTORY` (fewer than 3 bars so far
— a real morning the search simply runs later).

## 7. Real outputs (full corpus, live "now" 2026-09-18 14:45 IST)

**SENSEX** — 57-day corpus, full-cache build + search **≈ 22 s once**, cached in
process memory; 3,976 scored / 224 excluded:

```
r1 id=16536 2026-09-11 14:45 score 0.899  dims: time, regime, structure, vwap_offset_pct,
    vwap_side, volatility_pct, intraday_position, or_break, level_distance_pct,
    liquidity_sweep_seen, trap_set, event_tail   | structure RANGE
r2 id=9389  2026-08-06 14:45 score 0.895  ...same dims                                  | RANGE
r3 id=16533 2026-09-11 14:40 score 0.891  ...                                         | RANGE
```

**BANKNIFTY** — 57-day corpus, 3,976 / 224 excluded, best 0.939 (2026-08-06 14:40).
**NIFTY** — 09-18 has only 3 bars ⇒ honest `sample_count=0` +
`INSUFFICIENT_CURRENT_HISTORY` (matching P4's documented low-signal behavior).

## 8. Leak-safety evidence (tests)

- Mutating **future** P3/P4 events after bar `i` → features at `i` unchanged.
- Adding **future** tape deltas → `cvd_net` at `i` unchanged.
- Extending the bar list past `i` → features at `i` unchanged (live slice == corpus slice).
- Feature keys ⊆ `ALLOWED_FEATURE_KEYS`, disjoint from
  `FORBIDDEN_FEATURE_KEYS` (`outcome`, `pnl`, `result`, `direction_type`, …).
- Injecting `outcome`/`pnl_pct` into a sample's features changes **nothing**
  (score pixel-identical): outcomes can never influence ranking.
- Result JSON contains the words BUY/SELL **only inside the disclaimer note**.

## 9. Similarity-correctness evidence (tests)

- Identity vector ⇒ `score == 1.0` and every active dim in `matching_dimensions`.
- Independently constructed identical vectors ⇒ 1.0.
- One-dim perturbation outranks a many-dim perturbation (near > far).
- Time dim: same minute = 1.0; > 2h apart = 0.0 (cap works).
- Regime mismatch ⇒ that dim 0.0 and overall < 1.0.
- Missing dims are dropped from the denominator (weight recompute verified).
- Runner: ordering by score desc, rank assignment, contract fields present,
  INDEX_MISMATCH / CURRENT_DAY / INSUFFICIENT_HISTORY reasons + counts,
  determinism, JSON round-trip.

## 10. Tests — `tests/test_similarity.py` (20 tests)

`TestLeakage` (5) · `TestSimilarityCorrectness` (7) · `TestRunner` (4) ·
`TestSnapshotBuilding` (3) · end-to-end `django_db` run over a self-seeded
MarketRecord corpus (1, incl. CURRENT_DAY strip and insufficient-current-history).
Combined suite `test_similarity.py` + `test_event_path.py` + `test_day_reconstruction.py`
= **62 passed**; `manage.py check` clean.

## 11. Files

- `mbie/similarity.py` — corpus loader, leak-safe feature extractor, weighted
  scorer, exclusion/result assembler, `similar_states_to` entry point.
- `tests/test_similarity.py` — P5 tests.
- Reuses `mbie/reconstruction.py` (P3) and `mbie/p4_event_path.py` (P4) unchanged.