# MBIE — P3: Deterministic Historical Day Reconstruction

**Phase:** P3 (post `MBIE_P1_LEAKAGE_REPORT.md`, `MBIE_P2_HISTORICAL_DATA_REPORT.md`)
**Date:** 2026-09-21 · **Branch:** `SD1` · **Status:** Implementation + tests complete.

---

## 1. Objective

Reconstruct each historical trading day as a **deterministic, measurable event
sequence** — `OPEN → INITIAL MOVE → STRUCTURE → LEVEL INTERACTION → LIQUIDITY
EVENT → VOLUME/VWAP EVENT → TRAP/FAILURE → CONTINUATION/REVERSAL → CLOSE` — from
data that actually exists in the local DB. Output is JSON-serializable and
**leak-safe**: the state at time *T* is derived only from information available
at *T*.

## 2. Hard constraints (from project protocol)

| Constraint | How honoured |
|---|---|
| No fabricated data | Every event carries `evidence` (measurable quantities) + `synthetic` flag. Synthetic-proxy VWAP is explicitly labelled; volume events appear **only** on OrderFlowBar tape days. |
| No duplicate engines | Reuses `marketdata.services.swing_detector` (pivots/HH/HL/LH/LL, BOS, CHOCH, liquidity sweep, bull/bear trap). No new swing math. |
| Deterministic | Pure function of DB rows; verified by test `test_deterministic` (two runs produce identical JSON). |
| Leak-safe | Single forward pass; swing pivots confirmed only `SWING_LOOKBACK` bars late; opening range known only after 09:30 IST; reference levels come only from 1d rows with `date__lt=day`; tape baseline is rolling-past-only. |
| No new models / migrations | P3 adds zero DB schema. Output is a Python dict / JSON doc. |
| Reusable | Entry points `reconstruct_day` (DB) and `reconstruct_day_from_data` (pure input) share one `_assemble` core. |

## 3. Event taxonomy

All 15 required event types implemented; each carries `timestamp`, `type`,
`phase`, `source_feature`, `evidence`, `state_before`, `state_after`,
`synthetic`.

| Event | Source feature | Evidence (measurable) |
|---|---|---|
| `GAP_UP` / `GAP_DOWN` | `load_reference_context` (prev 1d close, ≤T) | open vs prev_close, `gap_pct` |
| `HIGHER_HIGH` `HIGHER_LOW` `LOWER_HIGH` `LOWER_LOW` | `swing_detector.classify_structure_events` | `swing_idx`, pivot price |
| `SUPPORT_TEST` `RESISTANCE_TEST` `BREAKOUT` `BREAKDOWN` `RECLAIM` `REJECTION` | opening-range + prior-day levels, state machine | level, touched/stay-out conditions |
| `VWAP_RECLAIM` `VWAP_REJECTION` | `session_vwap_proxy` (**synthetic**) | proxy vwap, cross_from/to |
| `VOLUME_EXPANSION` `VOLUME_CONTRACTION` | `load_tape_minute_deltas` (**real tape only**) | `minute_delta`, rolling baseline, ratio |
| `LIQUIDITY_SWEEP`, `POSSIBLE_BULL_TRAP`, `POSSIBLE_BEAR_TRAP` | `swing_detector.detect_liquidity_sweep` / `detect_bull_trap` / `detect_bear_trap` | sweep/trap thresholds, confirmation |

Behavioral labels (`POSSIBLE_*`) are only emitted by the swing detector's
existing measurable logic — reconstructed events never guess.

## 4. Provenance flags

- **Synthetic VWAP** — no session VWAP exists in any historical source
  (measured earlier: `HistoricalMarketState.vwap = NULL`, intraday
  `MarketRecord.volume = 0`). Decision (user-approved): equal-weight
  typical-price VWAP proxy, flagged `synthetic=true` + `vwap_proxy=true`.
- **Volume events** — gated: a day gets volume events **only** if an
  `OrderFlowBar` tape with non-zero deltas exists for that minute. Non-tape days
  are recorded under `data_gaps` as `NO_INTRADAY_VOLUME`; volume is **never**
  fabricated.

## 5. Data measured (authoritative, this phase)

| Source | Coverage | Usable for P3 |
|---|---|---|
| `MarketRecord` 5m | NIFTY 228 rows (2026-09-11/15/16/17); SENSEX/BANKNIFTY 4,275 rows from 2026-07-01 (75 bars/day) | Full-day SENSEX/BANKNIFTY; NIFTY only partial |
| `MarketRecord` 1d | NIFTY 3,684 (2011→); SENSEX/BANKNIFTY 90 (May→) | Reference levels (prev / weekly H/L) |
| `OrderFlowBar` tape | NIFTY 2026-09-17/18, but `volume_delta` non-zero only after ~10:00 UTC | Sparse; correct via gating |
| Intraday `MarketRecord.volume` | all zero | not used |
| `HistoricalMarketState` | vwap/poc/vah/val/cvd all empty | not used for VWAP/volume |

## 6. Worked example — SENSEX 2026-07-10 (real DB, 75×5m bars)

```
meta  {"index":"SENSEX","trading_date":"2026-07-10","interval":"5m"}
refs  prev_close 76,741.82 · prev_high 77,326.65 · prev_low 76,576.14
      week_high 78,664.92 · week_low 76,259.03
OR    high 77,523.42 · low 77,340.53 (known after 09:30 IST)
sum   75 bars · open 77,368.32 · close 77,569.39 · range 0.39%
      29 events
```

Event timeline (compact):

```
09:15 GAP_UP                    ⊙ OPEN
09:20 VWAP_RECLAIM  09:25 VWAP_REJECTION  09:30 VWAP_RECLAIM
09:35 RESISTANCE_TEST  09:40 REJECTION  10:05 BREAKOUT        (LEVEL_INTERACTION)
10:30 VWAP_REJECTION  10:40 VWAP_RECLAIM
10:55 POSSIBLE_BULL_TRAP  10:55 VWAP_REJECTION                (TRAP_FAILURE)
11:05 LOWER_HIGH  11:45 HIGHER_LOW  12:00 LOWER_LOW  12:15 HIGHER_LOW  (STRUCTURE)
12:25 POSSIBLE_BEAR_TRAP
13:15 HIGHER_HIGH  13:35 HIGHER_HIGH  14:00 HIGHER_LOW        (CONTINUATION)
15:00 LOWER_HIGH  15:10 HIGHER_LOW                             (walk to close)
15:25 CLOSE
```

Sample event JSON (VWAP_RECLAIM @ 10:40, synthetic labelled):

```json
{
  "timestamp": "2026-07-10T10:40:00+05:30",
  "type": "VWAP_RECLAIM",
  "phase": "VOLUME_VWAP_EVENT",
  "source_feature": "mbie.reconstruction.session_vwap_proxy",
  "evidence": {"vwap": 77510.41, "cross_from": "BELOW", "cross_to": "ABOVE", "vwap_proxy": true},
  "state_before": {"ltp": 77499.3, "vwap_side": "BELOW", "structure": "RANGE", "timestamp": "2026-07-10T10:35:00+05:30"},
  "state_after":  {"ltp": 77544.78, "vwap_side": "ABOVE", "structure": "RANGE", "timestamp": "2026-07-10T10:40:00+05:30"},
  "synthetic": true
}
```

### Partial-day honesty — NIFTY 2026-09-17 (only 3 bars exist)

```
3 bars · 3 events (GAP_DOWN, VWAP_REJECTION, VWAP_RECLAIM)
data_gaps: PARTIAL_DAY, VWAP_SYNTHETIC, NO_VOLUME_PROFILE
```

No volume events are invented for a day whose tape had no usable deltas — the
tape baseline simply produced nothing measurable before 03:55 UTC, so the
reconstruction is silent and flags the gap.

## 7. Leak-safety invariants

1. **Forward sweep only.** `_reconstruct_events` walks bars index `0..N-1`;
   `emit()` snapshots happen only at the current bar.
2. **Swing confirm lag.** Structure events reuse swing detector pivots but are
   emitted at `idx == pivot + SWING_LOOKBACK (3)`, so a pivot never reports a
   future price.
3. **Opening range timed.** `build_opening_range` used only after 09:30 IST
   (i.e., `RO_OR_HIGH/RO_OR_LOW` unknown before bar 3).
4. **Reference levels pre-open only.** `load_reference_context` queries 1d rows
   `date__lt=trading_day` (never the same day, never the future).
5. **Rolling tape baseline** uses only `volume_minutes[:-1][-10:]` — current
   minute excluded.
6. **Dedup** windows (exp 10 min / con 15 min) prevent event spam but never
   reference future bars.

Tested by `test_events_chronological_and_leak_safe`, `test_every_event_has_required_fields`.

## 8. Deliverables

| File | Type |
|---|---|
| `mbie/reconstruction.py` | Core module (`reconstruct_day`, `reconstruct_day_from_data`, helpers, `RECONSTRUCT_VERSION`) |
| `tests/test_day_reconstruction.py` | 21 tests — helpers, contract, leak-safety, provenance, tape gating, DB loader path |

### Test results

```
$ venv/bin/python -m pytest tests/test_day_reconstruction.py -q
21 passed, 2 warnings (pytest in-memory test DB; DB-path test self-seeds rows)
$ venv/bin/python manage.py check
System check identified no issues (0 silenced)
```

Real-DB path re-verified in `manage.py shell`: SENSEX 2026-07-10 →
75 bars / 29 events; NIFTY 2026-09-17 → 3 bars / 3 events with `PARTIAL_DAY`.

## 9. Known limits (recorded, not fixed)

- Synthetic VWAP is a proxy (equal-weight typical price), not true tape VWAP.
- VOLUME events only exist where OrderFlowBar deltas survived (NIFTY 09-17/18,
  late-morning start); all other days logged `NO_INTRADAY_VOLUME`.
- NIFTY intraday history is nearly absent (4 partial days) → full-day NIFTY
  reconstructions are only possible from 2026-07-01 for SENSEX/BANKNIFTY.
- Behavioral labels are emitted only by the reused swing detector's own gates;
  low-liquidity tape days may legitimately yield no trap/sweep events.

## 10. Scope notes

- No broker-execution changes. No new models/migrations. No commits made.
- Phase P3 ends here per plan; next review point is P4 (leakage analyses).