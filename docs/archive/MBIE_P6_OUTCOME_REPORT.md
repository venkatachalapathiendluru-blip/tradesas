# MBIE Phase 6 — Historical Outcome Engine

**Module**: `mbie/outcome.py` · **Tests**: `tests/test_outcome.py` (17 passing)
**Requirement satisfied**: *"For every historical decision timestamp T calculate
what happened AFTER T. Supported horizons 5/15/30/60/EOD with TARGET/STOP/TIME_LIMIT
labels, plus return / MFE / MAE / time-to-target / time-to-stop / target-stop-
timeout probabilities. Features before T may not contain future data; future
data only for the outcome AFTER T. FEATURE_TIME / DECISION_TIME / OUTCOME_WINDOW
kept separate. Reuse existing outcome/backtest functionality."*

---

## 1. What is computed

For each historical **decision timestamp T** (any bar in the session with ≥5
bars of prior feature context) the engine measures the premium path strictly
after T across five windows:

| Horizon | Window | End |
|---|---|---|
| `5m` / `15m` / `30m` / `60m` | `(T, T+horizon]` | last bar with `ts <= T+horizon` (boundary **inclusive**) |
| `EOD` | `(T, last session bar]` | last reconstructed bar of the day |

First event to trip inside the window determines the label:

- **`TARGET_FIRST`** — premium reaches `target` first → exit at target bar.
- **`STOP_FIRST`** — premium reaches `stop` first → exit at stop bar.
- **`TIMEOUT`** — neither within the window → exit at window-end premium.

Per-decision metrics: `return_pct`, `mfe_pct` (max favorable excursion),
`mae_pct` (max adverse excursion) over the window, `time_to_target` /
`time_to_stop` (minutes, `None` when not hit), `window_bars`, `exit_premium`.
Per-horizon population aggregates (over a day's fixed T-table, or a replay of
stored TradeSignals): `target_probability`, `stop_probability`,
`timeout_probability`, averages of return / MFE / MAE / times.

## 2. Reuse table (no duplicated outcome model)

| System | Used for | Where |
|---|---|---|
| `optionchain.services._bs_price` | Black-Scholes premium at every bar (CE/PE) | exact pricing path |
| `optionchain.services._vix_term_scale`, `INDEX_IV_MULT`, `RISK_FREE_RATE=0.065` | decision-time volatility model (identical to the live option-chain path) | `_sigma` |
| `optionchain.services._next_expiry(index, 0, from_date=day)` | holiday-adjusted expiry → DTE | `resolve_dte` |
| `MarketRecord` 1d `vix` column | daily historical India-VIX for the decision day | `resolve_day_vix` |
| `marketdata.IndexConfig.get_index_config` | strike-step → ATM strike | `_premium_meta` |
| `mbie.similarity.extract_features` (P5, itself P3/P4 reuse) | leak-safe feature vector frozen at T | `decision_features` |
| TradeSignal residential rule SL=entry×(1−25%), T1=entry×(1+35%) | default stop/target levels | `STOP_PCT_DEFAULT` / `TARGET_PCT_DEFAULT` |

The live `resolve_signal_outcomes` task and `backtest_engine` are **unchanged**;
their premium semantics (BS at the day's VIX/DTE, 25% SL floor, +35% target) are
what this engine reuses — it does not re-implement a second outcome model. The
BANKNIFTY weekly DTE bug in `accounts/backtest.py` is deliberately **not**
reused (it hard-codes Thursday); DTE comes from `_next_expiry` instead.

## 3. The three timestamps (explicitly separate)

Every decision record carries:

```
FEATURE_TIME    "<T>"   the instant the decision state is frozen.
                        decision_features() consumes bars[:idx+1] only.
DECISION_TIME   "<T>"   the decision timestamp (== FEATURE_TIME by design).
OUTCOME_WINDOW  {start: "<T>", end: "<= T+horizon"}     every period key
                {horizon, end_minute, window_bars}      ONLY bars in (T, end]
```

Outcome fields (`return/mfe/mae/times/label`) are computed strictly from the
`(T, end]` slice — changing any bar **before** T cannot change the outcome, and
changing any bar **after** the window cannot change `FEATURE_TIME` features.

**Data rule held by construction + tests:** features at T contain nothing after
T (P5 extractor is leak-safe; covered by `test_decision_features_frozen_at_T`).

## 4. Overlapping-horizon consistency

`_event_schedule` runs **one pass** over the full session tail, recording only
the *first* target and *first* stop occurrence (by minute) regardless of
horizon. Each horizon then picks the earliest candidate whose minute `<=`
horizon, else TIMEOUT. Consequences (tested):

- 5m TIMEOUT can become TARGET_FIRST at 15m — but the hit time/return are the
  same for every longer horizon (event identity preserved).
- STOP_FIRST at 10m that is followed by a target at 15m stays STOP_FIRST in
  30m/60m (earliest event wins, not the latest).
- `first_target` / `first_stop` are horizon-independent (`test_events_never_depend_on_horizon`).

## 5. Timestamp boundaries (tested)

- A bar at **exactly** `T+horizon` counts (`<=`, inclusive) — target on the
  minute-15 bar makes 15m TARGET_FIRST while 5m stays TIMEOUT.
- `EOD` end = last session bar; a target at that bar is EOD TARGET_FIRST.
- A decision at the session's **last** bar yields a zero-length window
  (`window_bars=0`, TIMEOUT, return 0, exit=entry) — honest, not dropped.
- DTE of 0 (expiry day) is handled by the shared `_bs_price` floor.

## 6. Test matrix — `tests/test_outcome.py` (17 tests)

| Class | Tests |
|---|---|
| `TestEvents` | target first (exact return/MFE/MAE/time), stop first, timeout (flat), timeout EOD ≡ 60m |
| `TestOverlappingHorizons` | 5m TIMEOUT→target in 15+/30+/60+ (identity), stop-before-late-target stays stop, events horizon-independent |
| `TestBoundaries` | inclusive horizon end, EOD end = last bar, empty window at last bar |
| `TestNoFutureContamination` | features frozen at T (future-bar mutation → identical), outcome independent of bars before T, 3-timestamp contract |
| `TestProbabilitiesAndReuse` | aggregate probabilities (2T/1S/1O → 0.5/0.25/0.25), premium == `_bs_price` direct call, DTE == `_next_expiry` |
| DB-backed | day table over a self-seeded 1d-vix + 5m trending corpus (SENSEX: 20 bars, 15 decisions, target_prob>0 at EOD, JSON round-trip); NO_VIX honest gap (NIFTY, no vix stored) |

Combined with P1–P5: `test_similarity.py` + `test_event_path.py` +
`test_day_reconstruction.py` + `test_outcome.py` = **79 passed**;
`manage.py check` clean.

## 7. Real-data sample — SENSEX 2026-09-18 (75 bars, VIX 11.39, 70 decisions)

```
        n   T_TARGET   T_STOP   T_TIMEOUT   avg_ret    avg_mfe   avg_mae   avgT2t    avgT2s
 5m    70    0.0000    0.0143    0.9857     -0.13%     -0.13%    -0.13%    None     5.0m
15m    70    0.0000    0.0429    0.9571     -0.61%     +2.01%    -2.72%    None    10.0m
30m    70    0.0000    0.0857    0.9143     -1.39%     +3.74%    -5.01%    None    17.5m
60m    70    0.0000    0.1714    0.8286     -2.61%     +6.80%    -8.53%    None    32.5m
EOD    70    0.0571    0.4143    0.5286    -19.77%    +21.70%   -24.16%   213.8m   79.0m
```

A falling-trend day: buy-CE at the ATM strike bleeds through the day (MAE grows
with horizon, stop probability rises from 1.4% → 41%), and EOD closes most
decisions near the 25% stop. Table built in ~0.5 s.

Single decision (2026-09-18 10:30, CE @ 74400, entry 492.12):

```
5  TIMEOUT  ret +0.11%  window 10:30 → 10:35
15 TIMEOUT  ret -1.18%  window 10:30 → 10:45
```

## 8. API surface (`mbie/outcome.py`)

- `decision_outcomes(bars, idx, index, option_type, day, vix, dte, levels, horizons)`
  — single decision across all horizons; `levels` overrides entry/target/stop
  so **stored TradeSignals can be replayed** with their own levels.
- `outcome_table_for_day(index, day, bars, ...)` — the fixed T-table population.
- `outcome_summary(decisions, horizons)` — probability aggregates (reused by the
  table; callable on replays).
- `decision_features(bars, idx, refs, tape, events, paths)` — leak-safe features
  frozen at T (P5 reuse).
- Gaps: `NO_VIX` (no daily VIX recorded → premium path unavailable, honest),
  `EMPTY_DAY`.

No DB writes, no migrations, no schema changes.

## 9. Files

- `mbie/outcome.py` — the engine.
- `tests/test_outcome.py` — P6 tests.
- Reuses `optionchain/services.py`, `marketdata/models.py` (`IndexConfig`,
  `MarketRecord`), `mbie/similarity.py` (P5), `mbie/reconstruction.py` (P3)
  unchanged.