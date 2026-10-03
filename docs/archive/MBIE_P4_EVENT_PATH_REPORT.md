# MBIE Phase 4 — Event / Path Engine

**Module**: `mbie/p4_event_path.py` · **Tests**: `tests/test_event_path.py` (21 passing)
**Requirement satisfied**: *Complete missing event/path detection using existing systems.
Every event carries a timestamp + evidence. No arbitrary hard-coded thresholds.
Paths built from the chronological narrative stream.*

---

## 1. What was confirmed missing (and what was NOT added)

Phase 3 (`MBIE_P3_DAY_RECONSTRUCTION_REPORT.md`) already detects the structural
and level-interaction classes from the required list. This phase adds the
confirmed-missing classes only:

| Missing class (added in P4) | Rule (reuses existing system) | Evidence |
|---|---|---|
| `UP_MOVE` / `DOWN_MOVE` | Bullish/bearish **displacement** impulse bar detected by `swing_detector.detect_displacement` (body > 2× recent avg, body ≥ 55% of range) | magnitude, body, avg_body, body_ratio |
| `MOMENTUM_FAILURE` | A move's **displacement body retraces ≥ 50%** inside `LEVEL_FOLLOW_WINDOW` (3 bars) | retrace, retrace_pct, threshold, anchor_idx |
| `NO_FOLLOW_THROUGH` | Initiator bar (UP/DOWN_MOVE, BREAKOUT/BREAKDOWN, REVERSAL) makes no new swing extreme **and** closes back through its opening bar within 3 bars | anchor_idx, anchor_high/low, close, window_bars |
| `FALSE_BREAKOUT` / `FALSE_BREAKDOWN` | A P3-confirmed break whose close snaps back **through the broken level** within 3 bars | level, label, close_after_break, bars_after_break |
| `BREAKOUT_FAILURE` / `BREAKDOWN_FAILURE` | **Tape days only**: a confirmed break is not corroborated by flow — running CVD `≤ 0` (breakout) / `≥ 0` (breakdown) within the window | level, label, cvd_rise |
| `TREND_CONTINUATION` | New `HL` in an established uptrend / new `LH` in a downtrend (reuses `detect_choch`'s `min_trend_swings=2` rule) | trend, swing_kind, swing_price, swing_idx |
| `REVERSAL` | Structure flips `BULLISH ⇔ BEARISH`, **or** transitions to `REVERSAL` — `determine_output` already returns `"REVERSAL"` on fresh CHOCH | from_structure, to_structure, choch_direction, optional gex_flip, candle confirm |

Already handled by P3 — **not duplicated**: `GAP_UP/GAP_DOWN`,
`SUPPORT_TEST`/`RESISTANCE_TEST`, `BREAKOUT`/`BREAKDOWN`,
`LIQUIDITY_SWEEP`, `RECLAIM`, `REJECTION`, `VWAP_RECLAIM`/`VWAP_REJECTION`,
`VOLUME_EXPANSION`/`VOLUME_CONTRACTION`, plus the SMART-MONEY-level events.

---

## 2. Reuse table (never re-implemented)

| System | Used for |
|---|---|
| `marketdata.services.swing_detector` | `detect_swings`, `classify_structure_events`, `detect_choch` (min_trend_swings=2), `detect_displacement` (body_mult=2.0, body_ratio=0.55, min_candles=10), `compute_market_structure_score`, `compute_institutional_bias_score`, `determine_output` |
| `marketdata.pattern_detector.PatternDetector` | corroborating candlestick reversal pattern on a REVERSAL bar (optional evidence) |
| `marketdata.signal_engine._classify_regime` | historical regime reference (`vix`, `pcr_overall`, `change_pct`) |
| `traps.cvd_engine._approx_gamma` | historical GEX reference: `GEX = OI×γ×spot²×0.0001`, flip = strike where \|cumulative net GEX\| < 0.5 (identical to `get_gex` math) |
| `mbie.reconstruction` | `session_vwap_proxy`, `_state_snapshot`, `ist_datetime/_iso`, `SWING_LOOKBACK`, `LEVEL_FOLLOW_WINDOW=3`, `VOLUME_EXPAND_MULT=3.0`, P3 events (BREAKOUT/BREAKDOWN anchors, GAP, RECLAIM…) |

## 3. Threshold policy

Every threshold used is an **existing project rule** except one:

| Constant | Value | Origin / justification |
|---|---|---|
| `LEVEL_FOLLOW_WINDOW` | 3 | `mbie.reconstruction` (already documented in P3) |
| `VOLUME_EXPAND_MULT` | 3.0 | `mbie.reconstruction` (P3) |
| body_mult / body_ratio / min_candles | 2.0 / 0.55 / 10 | `swing_detector.detect_displacement` defaults |
| min_trend_swings | 2 | `swing_detector.detect_choch` rule |
| `GEX_DEALER_SCALE` / `GEX_FLIP_NEAR_ZERO` | 0.0001 / 0.5 | `traps.cvd_engine.get_gex` formula (identical) |
| **`DISPLACEMENT_RETRACE_PCT`** | **0.5** | **NEW — the only added rule.** Standard impulse-retrace confirmation (50% of the displacement body). No existing project rule defines momentum failure, so it is documented here and in the module docstring as a named constant. |

**Gating rules** (anti-fabrication):
- `BREAKOUT_FAILURE`/`BREAKDOWN_FAILURE` are **never emitted without tape** — a
  break is only deemed a flow failure if rate data exists to measure it.
- `NO_FOLLOW_THROUGH` requires a **confirmed swing extreme** to establish
  "followed"; no fabricated extremes are used.
- Every event has `timestamp`, `evidence`, `phase`, `source_feature`,
  `state_after`, `synthetic=False` — leak-safe (only data ≤ the bar).

---

## 4. Paths

`build_paths(events)` reduces the fully-merged chronological stream into
narrative *episodes*, each anchored on an initiator and terminated by a
terminal:

- **Initiators** (each impulse = its own episode): `UP_MOVE`, `DOWN_MOVE`,
  `BREAKOUT`, `BREAKDOWN`, `GAP_UP`, `GAP_DOWN`. A new initiator **flushes the
  current episode** (a single move is one story — this fixed the P4 bug where
  a 13-event chain swallowed the day).
- **Terminals**: `REVERSAL` always ends an episode; orphans before the next
  initiator are dropped (no fabricated story).
- **Canonical recognition** via `_classify_path`:
  - `UP_MOVE → NO_FOLLOW_THROUGH → REJECTION → REVERSAL` ⇒ **BEAR_TRAP_PATH**
  - `DOWN_MOVE → NO_FOLLOW_THROUGH → RECLAIM → REVERSAL` ⇒ **BULL_TRAP_PATH**
  - otherwise a descriptive `INITIATOR→LAST_EVENT` label (e.g. `DOWN_MOVE→REVERSAL`).

Each path carries `started_at`, `ended_at`, `sequence`, and the event refs.

---

## 5. Real-data sample (SENSEX 2026-07-10)

29 base events + 10 P4 events = 39 merged events; 3 paths:

```
GAP_UP→REJECTION                     [GAP_UP, REJECTION]
UP_MOVE→POSSIBLE_BULL_TRAP           [UP_MOVE, MOMENTUM_FAILURE, POSSIBLE_BULL_TRAP]
DOWN_MOVE→REVERSAL                   [DOWN_MOVE, MOMENTUM_FAILURE, TREND_CONTINUATION,
                                      POSSIBLE_BEAR_TRAP, REVERSAL]
```

Verified invariants: merged events chronological; every path's events
chronological; JSON round-trip == and deterministic (two runs byte-identical).

## 6. GEX / regime / smart-money references (leak-safe)

- `gex_reference` — historical GEX flip level computed from that day's
  **first OI snapshot** (`up_to_ts` = first snapshot; no future data). SENSEX
  has no OI rows ⇒ `None` + gap `NO_HISTORICAL_GEX`. NIFTY 2026-09-17/18:
  `flip_level=23800`, `is_positive=True`, `strikes_used=25`.
- `regime_reference` — `_classify_regime(0, pcr_overall, change_pct)` at the
  first snapshot. VIX is unpopulated historically (`VIXIndicator` empty) ⇒
  vix input `None`, documented in the note field.
- `smart_levels` — surfaced from `traps.SmartMoneyLevel`; present only on
  days that hold them (NIFTY 2026-09-18: 7 levels). Absence is honest
  (`NO_SMART_LEVELS` gap).

## 7. Honest low-signal days

NIFTY 2026-09-17/18 have only 3 bars pre-07:00 UTC (partial BHAV-free days), so
**no displacement/swing-based events can fire** (`min_candles=10`). The module
emits no fabricated events: `p4_events=[]`, `paths=[]`. This is the same
honest behavior documented in P3.

## 8. Tests — `tests/test_event_path.py` (21 tests)

- **Event ordering**: merged events and every path strictly chronological;
  required schema fields; path `started_at < started_at` across episodes.
- **Canonical paths**: BEAR_TRAP_PATH / BULL_TRAP_PATH recognized exactly;
  new-initiator episode splitting; REVERSAL resets and orphans dropped;
  single initiator ⇒ no path.
- **Detection on crafted bars**: UP_MOVE/DOWN_MOVE on displacement;
  MOMENTUM_FAILURE at ≥50% retrace; NO_FOLLOW_THROUGH on close back through
  anchor low; REVERSAL on CHOCH structure transition; TREND_CONTINUATION;
  FALSE_BREAKOUT/FALSE_BREAKDOWN from P3 BREAKOUT/BREAKDOWN anchors;
  BREAKOUT_FAILURE **only with falling tape; never without tape**.
- **Assembler**: determinism, JSON serializability, gap notes when
  smart-levels/OI absent, GEX reference computed from OI rows.
- Combined suite: `tests/test_day_reconstruction.py` + `tests/test_event_path.py`
  = **42 passed**; `manage.py check` clean.

## 9. Files

- `mbie/p4_event_path.py` — event detection, GEX/regime refs, path engine.
- `tests/test_event_path.py` — P4 tests.
- Reuses `mbie/reconstruction.py` (P3) unchanged.