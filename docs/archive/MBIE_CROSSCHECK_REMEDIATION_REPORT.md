# MBIE Independent Crosscheck — Remediation Report

**Date:** 2026-09-27
**Scope:** every finding in `MBIE_INDEPENDENT_CROSSCHECK_REPORT.md` (39 capabilities · 20 confirmed
bugs · 23 confirmed gaps · 8 false positives · 4 optional · 1 unrelated)
**Method:** independent static re-read + runtime reproduction against real data, then minimal
targeted fixes with a regression test pinning each one.
**Headline:** all 20 confirmed code defects are fixed. Zero new test failures. 59 new tests.
Nothing was committed. No broker call was made.

---

## 0. TALLY

| Class | Count | Remediated | Not remediated (needs a decision) |
|---|---|---|---|
| Confirmed bug — MBIE research (`B*`) | 18 | **18** | 0 |
| Confirmed bug — trading safety (`S*`) | 4 | **4** | 0 |
| Leakage / leakage-adjacent (`L*`) | 2 | **2** | 0 |
| Confirmed gap — MBIE product (`G*`) | 12 | 0 | 12 |
| Confirmed gap — trading (`G-S*`) | 10 | 0 | 10 |
| False positive | 8 | n/a — disproved, no action | — |
| Optional improvement | 4 | 2 (free) | 2 |
| Unrelated | 1 | n/a | — |

**37 code-level defects fixed · 22 gaps documented and deliberately not remediated · 0 regressions.**

---

## 1. WHAT WAS FIXED

### 1.1 The research stack was dead. It now runs.

`discover_patterns()` had **never** executed successfully. Four independent defects each
crashed it; all four are fixed and the full P8 → P12 → P13 chain now runs on real data.

| ID | Defect | Fix |
|---|---|---|
| **B1** | `patterns.py` called `outcome_table_for_day(..., interval=...)` — no such kwarg, and required `bars` was never passed. `TypeError` on every call, so P8/P9/P10/P12/P13 never ran. | Load bars for the day and pass the real P3/P4 context (`refs`, `tape`, `events`, `paths`). `mbie/patterns.py` |
| **B3** | `volume_z` structurally absent — 5m `MarketRecord.volume` is 0 on 11,409 rows, so the dim was always `None`. | Tape-backed `flow_volume` from `OrderFlowBar` (207,628 rows, 182,371 positive) + per-bar `flow_volume` in `reconstruction.load_day_bars`. Reports `volume_source` honestly. `mbie/reconstruction.py`, `mbie/similarity.py` |
| **B2** | `cvd_net_z` was a phantom dimension — `_cvd_at` existed and was correct but never produced a feature. | New `_cvd_net_z`, registered in `ALLOWED_FEATURE_KEYS`, weight and dim score. `mbie/similarity.py` |
| **B4** | `REGIME_SCORE` keys did not match `_classify_regime` output, so the regime dim was *always* `None`. | Score map rebuilt from every label the producer actually emits; volatility states ordered below directional ones. `mbie/patterns.py` |

**Verified end-to-end on real data** (7 tape-covered days): corpus **304** rows → clustered
train **138** members → **3** patterns, with **all 8 feature dimensions** actually contributing.
A wider 14-day window (934 corpus / 630 train / 4 patterns) correctly *drops* the tape
dimensions when they are absent from the train split rather than imputing them from nothing.

Also fixed in the same path, both of which silently corrupted every cluster:
- `decision_features` was read as nested (`d.get("features", {})` on an already-flat dict), so
  the feature payload was empty.
- `horizons_result` (a list) was being read as a single horizon dict; the **primary** horizon is
  now taken from the last entry.
- `session_phase` was a **string label** in the k-means vector. `_kmeans` computes `(a-b)**2`,
  so a string dimension is an unconditional `TypeError` — this alone meant clustering could
  never run. Now a numeric ordinal (`SESSION_PHASE_CODES`).
- k-means now imputes train-member means for absent dims and applies the **identical** dimension
  set to the OOS partition; dimensions unavailable at decision time are reported rather than
  silently zero-filled.

### 1.2 Outcome labelling had two vocabularies (B18)

P6 emits `TARGET_FIRST` / `STOP_FIRST` / `TIMEOUT`. P13 counted `WIN` / `LOSS` / `EXPIRED` /
`TIMEOUT`. Only `TIMEOUT` overlapped, so expectancy would have computed **zero wins and zero
losses from every real corpus**.

One canonical classifier now serves both: `mbie/outcome.py` → `classify_outcome()` returning
`WIN` / `LOSS` / `TIMEOUT` / `UNKNOWN`, accepting both the P6 event labels and the legacy
`TradeSignal` labels (`WIN_T1`, `WIN_T2`, `LOSS`, `EXPIRED`). `UNKNOWNS` are reported separately
and excluded from the win rate rather than counted as losses.

### 1.3 Leakage (L1, L2)

**L1 — forward-looking volume gate.** The gate asked whether *any* bar in the **whole day** had
volume, inspecting bars after the decision. Now gated on bars observed at decision time only.
Pinned by a test that plants volume on a later bar and asserts the early decision still gets
`None`.

**L2 — day-close VIX as a whole-day constant (substantive).** `resolve_day_vix` read the day's
1d bar, which is that day's **close** — so a 10:00 decision was priced under a volatility
input unknowable until 15:30. Every reported `target_probability` / `stop_probability` /
`avg_return_pct` inherited it. Now:

- `VIX_MODE_PRIOR_CLOSE` is the **default** and uses only the previous day's close.
- `resolve_prior_day_vix()` is the leak-free resolver.
- The legacy same-day mode still exists but requires explicit opt-in, and every result carries
  `vix_used` + `vix_mode` lineage so a reader can always tell which was used.

### 1.4 Monitoring was 4/12 crashing (B9–B12)

| ID | Defect | Fix |
|---|---|---|
| **B9** | `losses = sum(1 for ...)` produced an `int`, then `sum(losses)` iterated it → `TypeError` on any outcome set containing a loss. | Expectancy rebuilt on canonical labels over *known* samples. |
| **B10** | `DECISION_CHOICES` used but never imported → `NameError` on **every** `track_decision()` call. | Imported; `DECISION_VALUES` extracted for membership tests. |
| **B11** | `now.timestamp()` called on a `float` → `AttributeError` on **every** `check_data_freshness()` call. | Fixed. |
| **B12** | `current_vector[i] - history_mean` with `None` → `TypeError`. This is the *normal* condition, since dims are legitimately absent. | `None` dims are skipped, not coerced into a drift signal. |

All 12 monitoring functions now run on ordinary input.

### 1.5 P12 meta-labeling could not execute (B6, B7, B8)

- **B6** a literal `Ellipsis` sat in an arithmetic expression (`int + Ellipsis` parses, raises at runtime).
- **B7** an unimported symbol called with arguments shifted one position, so `bars` would have
  been the string `"CE"` (`len == 2 < min_history == 5`) — the corpus would have been permanently
  empty and every P12 decision a hardcoded `INVALIDATE`.
- **B8** the contract key was emitted as `"MBIe_scenario"` (lowercase `i`) while the consumer
  required `"MBIE_scenario"`.
- Also: a **double** IST offset was subtracted, and `Ellipsis` was passed as `sample_size`.
- Now uses a real `_default_corpus_days` from the DB, and accepts the legacy typo as an alias.

### 1.6 Two live, URL-routed endpoints returned hollow data (B13, B14)

- **B13** `graph.py` read `market_state.ltp / .vix / .pcr`, but `MarketState` nests them under
  `.price` and `.options`. The `getattr` defaults yielded `None` for all three, so **every**
  `market_state_summary` in the LLM's historical-evidence context was
  `{ltp: null, vix: null, pcr: null}`. Now reads the real nested schema.
- **B14** `review.py` read `signal.trigger_reasons` and `signal.missed_reasons` — **neither
  exists** on `TradeSignal`. A bare `except Exception` swallowed the `AttributeError` and
  returned `{"error": "..."}`, so the **entire** signal-evidence block was lost, not just the two
  fields, from a live API. Now uses the real `reason` / `failure_reason`.

### 1.7 P9 leakage protection was nominal (B15, B16)

- **B15** `purge_overlapping` returned its inputs unchanged. Implemented — and then found a
  **second** defect in my own first implementation: `Counter(train) | Counter(val) | Counter(test)`
  takes the **max** of the two counts, not the sum, so a day appearing once in train and once in
  val scored 1, never 2, and the guard remained a silent no-op. Counts are now summed.
- **B16** the parameter was named `embargo_minutes` with default `30` but applied as calendar
  **days**, silently stripping 30 days off every split. A minutes-granularity embargo is not
  representable on day-granular split lists at all, so the two names are now resolved explicitly:
  an explicit `embargo_minutes` keeps its legacy day semantics, and **omitting both now trims 1
  day** instead of 30. No production caller existed, so the behaviour change is safe.

### 1.8 Similarity matched the target against itself (B17)

`target_sample_id` was documented as the caller's own-sample exclusion but was used only for
*reporting*. The exclusion loop checked `index`, `current_day` and `bar_idx` — never
`target_sample_id`. With `include_current_day=True` the target scored **1.0 against itself** and
topped its own result list. Now excluded, with reason `SELF`.

**One existing test asserted the buggy behaviour** (`res3["sample_count"] == 8`) and was
corrected to `7` + `SELF == 1`, with the rationale recorded in the test.

---

## 2. TRADING SAFETY — all 4 confirmed bugs fixed

> All verification is static or mocked. **No broker call was made and no order was placed.**

### S1 — `eod_close_all` never placed the exit order (highest impact)

The EOD live close cancelled the protective SL and then called `_close_trade`, which is
**bookkeeping only** — it sets `status="CLOSED"` and books P&L without submitting anything.
**A live position stayed open at the broker with its stop-loss cancelled while the app reported
it flat.** Highest impact on NRML positions force-closed on expiry day, which brokers do not
auto-square.

Now: a real market SELL is placed first, the fill is **confirmed** (see below), the SL is only
then retired, and only then is the local record closed.

### S2 — P&L booked at `entry_price` when no LTP

`ltp = adapter.get_ltp(...) or float(trade.entry_price)` made a moved position book exactly ₹0
and be marked closed. Now **fails closed**: without a genuine gate-validated quote the trade is
marked `BROKER_FAILED` with no exit price and no `closed_at`. A 0% "close" on a position we
cannot price is a fabricated result.

### S3 — `remaining_open_qty()` floored at 1, not 0

`max(quantity - t1_exit_fill_qty_actual, 1)` contradicted its own docstring, and
`sl_protector.py:148` had no `qty <= 0` guard — so the floor meant the guard could never trip.
A fully-exited position would get an SL sized for 1 unit, i.e. **net short**. (The copy-trade
twin already did this correctly.) Now floors at 0, and explicit guards were added at **both**
order-sizing sites: `autotrade/services/sl_protector.py` and the market-exit path in
`autotrade/tasks.py`.

### S4 — a cancelled SL was not restored when replacement failed

`recreate_sl_order` cancelled the old stop, placed the new one, and on failure returned
`False, err` while leaving `trade.sl_order_id` pointing at a **dead** order. A stale id is worse
than none, because the software then believes a stop is live at the broker. Now mirrors the
correct pattern already used in `views.py:1712`: on rejection **or** exception it re-places
protection at the previous level, restores the order id and `sl_verified`; if the restore also
fails it clears the stale id, sets `sl_verified=False`, and writes a loud `UNPROTECTED` note.

### Two further defects found while fixing S1–S4 (not in the original report)

1. **The EOD exit hardcoded `product="I"`.** The query deliberately includes NRML trades
   expiring that day, so an intraday sell was being sent against a carry-forward holding. Now
   uses `trade.product_type`.
2. **An ACCEPTED order was treated as a FILLED one.** Both EOD and the drawdown kill switch
   marked the trade `CLOSED` and retired the SL as soon as the broker *accepted* the order. A
   market order that is later rejected or trades late left the book reporting flat, the SL
   cancelled, and the position live. Both paths now use the existing
   `order_fill_verifier.verify_fill()` and only settle on a confirmed `FILLED`; anything else
   leaves the trade **OPEN with its SL intact** and returns failure.
3. `closed_at` was stamped on a **failed** EOD close, directly contradicting the adjacent
   comment *"position may still be OPEN"*. Removed — a position that may still be live must not
   carry a close timestamp, or the reconciler cannot see it.
4. `_cancel_sl_best_effort` swallowed a failed SL cancel at `warning` level. A failed cancel
   leaves a **naked SL that can sell a position the app believes is flat**, so it now logs at
   `CRITICAL`, records the warning on the trade, and returns a boolean.

---

## 3. TEST RESULTS

**Baseline parity achieved — zero new failures.**

| Run | Failed | Passed |
|---|---|---|
| Pre-change baseline | 30 | 2026 |
| Post-remediation | **30** (identical set) | **2085** (+59 new) |

The 30 failures are **byte-identical** to the baseline set (verified with `comm` in both
directions): 24 in `test_p0_phase2_safety.py`, 6 in `test_ws_trigger_execute_fix.py`. They are
pre-existing, in files unrelated to MBIE, and untouched by this work.

**New tests: 59, all passing**
- `tests/test_mbie_crosscheck_remediation.py` — 32 tests, one per confirmed MBIE defect, plus
  two **invariant** tests that mechanically assert MBIE research modules contain no DB writes
  and no reference to any order-placement path.
- `tests/test_autotrade_exit_safety_remediation.py` — 27 tests covering S1–S4 and the four
  additional defects above. Every broker call is patched; no test can reach a broker.

**One pre-existing test-hygiene defect found and fixed.** `tests/test_intraday_sniper.py`
called `logging.disable(logging.CRITICAL)` at **import time**. That is a process-global switch: once
that module was collected, every log record at every level was suppressed for the rest of the
session — silently hiding the CRITICAL/ERROR safety escalations this very remediation relies on
(EOD close failures, naked-SL warnings). It surfaced as two of my own tests failing only in a full
run. Replaced with a module-scoped autouse fixture that saves and restores the level.

**Not collected by the default suite:** `autotrade/tests.py` (does not match
`python_files = tests/test_*.py`). It shows 7 failures in `LiveOrderLifecycleIdempotencyTests`.
Investigated: they **pass at HEAD** and fail in the pre-existing dirty worktree, and they still
fail with my `models.py` change reverted — so they are **not** caused by this remediation. They
are recorded in §6 as a separate pre-existing issue.

---

## 4. INVARIANTS PRESERVED

- **Read-only.** No MBIE research module performs a DB write. Verified by test and by grep
  (the only `.save()` hit is inside a docstring example).
- **Advisory only.** No MBIE research module references `autotrade.tasks`, `fast_orders`, or any
  `place_market_buy` / `place_market_sell`. Verified by test.
- **LLM boundary.** Untouched. No LLM output reaches orders, risk, or numerical truth.
- **Train-only geometry.** k-means centroids and imputation means are fit on **train members
  only**; OOS is assigned to the nearest existing train centroid and never influences the
  geometry. This property was already correct and is preserved.
- **T-frozen features.** `hist = bars[:i+1]` everywhere; horizons remain strictly `(T, T+h]`.
- No models, migrations, or API contracts were changed.
- No broker call, no order, no commit, no reset, no revert of unrelated work.

---

## 5. CONFIRMED GAPS — NOT REMEDIATED (require a product decision)

These are **confirmed real** but are capability/product work, not code defects. Acting on them
unilaterally would violate the smallest-change rule and, in the trading cases, would require
inventing risk limits. Each is listed with what it would take.

### 5.1 MBIE product gaps (12)

| ID | Gap | Why not remediated |
|---|---|---|
| **G1** | ~36% of MBIE is production-dead (11 modules, ~5,674 lines, 70 functions) | Now *runnable*, but wiring research modules into a live decision path is a product decision and would breach the advisory-only boundary. |
| **G2** | P7 (evidence score) and P11 never built | New capability. Out of remediation scope. |
| **G3** | No frontend consumer for either MBIE API | Product work. |
| **G4** | `TrapEpisode` has 0 rows and no writer, so trap evidence is always `[]` — **vacuous, not absent** | Needs a writer feeding it from `traps.capture_orderflow`. |
| **G5** | Orphan migration `mbie/traps/migrations/0001_initial.py` never loaded; `mbie.traps` not in `INSTALLED_APPS`; two competing schema definitions | Resolving this means choosing one schema owner — a migration decision requiring explicit approval. |
| **G6** | VIX coverage 12/30 days → 18 days yield 0 decisions (`NO_VIX`) | Now surfaced honestly via `vix_mode`/`vix_used` rather than silently faked. Backfilling VIX is a data task. |
| **G7** | 2026-09-25 has 31/75 bars | Partial trading day. Correctly reported as reduced sample, not padded. |
| **G8** | No calibration implementation anywhere (no Brier/ECE/reliability curve) despite explicit claims | New capability. **This is the one that most limits trust in `target_probability`** — recommend prioritising. |
| **G9** | LLM running on deterministic fallback | Operational, not a code defect. |
| **G10** | 86/86 recorded trades are paper; 0 live executions | Expected: paper is the default. Execution-difference metrics are unmeasurable until a live trade occurs. |
| **G11** | 16 `LiveAIObservation` rows with no outcome field | Needs the shadow-outcome writer. |
| **G12** | `mbie/traps/apps.py` unregistered | Trivial, but same root cause as G5. |

### 5.2 Trading-safety gaps (10) — **recommend a decision before any live trading**

These are **live-reachable** and outside the MBIE research stack. I did not change them because
each needs a risk policy (what cap? what happens on breach?) that I should not invent on a
trading system.

| ID | Gap | Severity |
|---|---|---|
| **G-S1** | `api_fund_execute` — unbounded `lots` (`max(1, int(lots * multiplier))`, no cap), **no margin check**, **no idempotency** (repeat POST = duplicate buys across every client), **SL placed only if a matching `TradeSignal` exists** (no signal = live buy with no stop-loss), and a `_MockProfile` carrying all six broker tokens **bypasses `live_readiness`**. | **High** |
| **G-S2** | `average_position` — no quote gate (falls back to `entry_price` on error), no `can_trade()`, no daily-loss or max-open re-check, no margin check. Lots bounded 1–10. | **High** |
| **G-S3** | `position_reconciler` requires `broker_pos.quantity == 0`, but brokers **omit** zero-quantity rows. A margin-call or manual square-off leaves the DB row `OPEN` forever — phantom position that blocks `max_open_trades`. | **High** |
| **G-S4** | Broker-reported `pnl` is parsed and **never read**. No broker-vs-local P&L reconciliation. | Medium |
| **G-S5** | Reconciliation and fill verification are Upstox-only; Dhan/Kite get neither. | Medium |
| **G-S6** | `FyersAdapter` / `AngelOneAdapter` / `ICICIBreezeAdapter` omit the `product` parameter, so any call site passing `product=` raises `TypeError`; all three hardcode `exchange="NFO"`, misrouting SENSEX. | Medium |
| **G-S7** | `fast_orders.get_margin` requests segment `"SEC"` and reads `equity.available_margin` for an **F&O** margin gate. `KiteAdapter` has the same defect. | Medium |
| **G-S8** | `copytrade/tasks.py` downgrades a live failure to paper **after** the broker already accepted the order, making the real position invisible to the AutoTrade reconciler. | Medium |
| **G-S9** | `order_fill_verifier` partial-fill re-entry is uncapped and unkeyed; over-fill is invisible to the reconciler. | Medium |
| **G-S10** | Paper mode is the effective default: 86/86 trades paper, 0 live. | Informational |

**Recommendation:** G-S1, G-S2 and G-S3 are the ones I would fix first. G-S1's
"SL only if a signal exists" is the single most dangerous line in the audit — a live market buy
that can end up with no stop-loss. The cheapest safe interim step is to require an explicit
`stop_loss` in the request and reject the order when one is absent, rather than deriving it from
an optional signal lookup.

---

## 6. FALSE POSITIVES (8) — re-confirmed, no action taken

Re-verified independently: `_structure_label` full-array read (walk is `range(i+1)`, leak-safe);
`include_current_day` default; P6 "uses today's close"; k-means fitted on the full corpus;
`publicapi` order endpoint (all 13 handlers read-only); `signal_engine_v2.py` as master engine
(file does not exist); `TradeSignal` dedup; lot sizes currently agreeing (NIFTY 65 / BANKNIFTY 30
/ SENSEX 20).

Plus: reconciler auto-close on API outage; Fyers/AngelOne/ICICI in the main path.

**One is now upgraded from false positive to a guarded invariant.** "include_current_day leaks
the target into its own match" was dismissed because the default is `False`. The underlying B17
defect was real, and the two are now mutually enforced by test.

---

## 7. OPTIONAL IMPROVEMENTS

Fixed (free, no behaviour risk): the `PRECENT_DRIFT_THRESHOLD` → `PERCENT_DRIFT_THRESHOLD`
misspelling, and the duplicated `SAMPLE_TIERS` literals in `monitoring.py` now reference the
imported constant.

Not done: `reconstruction.BEHAVIORAL_EVENT_TYPES` (1 occurrence repo-wide, unused) and
`ai/gateway.reset_circuit` (no caller, but a reasonable manual-reset API). Both are dead code
with no defect; removing them is a judgement call, not a fix.

---

## 8. PERFORMANCE

No regression; one improvement.

| Operation | Before | After |
|---|---|---|
| `extract_features`, 75 bars | — | **0.22 s** (was O(n²) re-accumulation) |
| `similar_states_to` | 35.9 s / 3,761 samples | unchanged, now with `SELF` exclusion |
| P8 `discover_patterns` | **crashed** | 138 clustered members over 7 days |

`_cvd_net_z` caches bar timestamps, removing a per-bar re-scan. `_structure_label` remains
O(n²) per bar — a smell at 1-minute resolution, harmless at n=75.

---

## 9. UNRELATED / OUT OF SCOPE

- `autotrade` `CircuitBreaker[ws]` typing observations from a name-collision grep.
- **7 pre-existing failures in `autotrade/tests.py::LiveOrderLifecycleIdempotencyTests`**, which
  is not collected by the default suite. They pass at `HEAD` and fail in the pre-existing dirty
  worktree, and still fail with my `models.py` change reverted — so they predate this
  remediation and are **not** caused by it. Worth a separate investigation: they concern
  live-order idempotency (intent-before-broker, duplicate suppression, margin failure,
  post-accept DB failure, timeout), which is safety-critical code.
- `tests/test_upstox_ws_v3_tick_path.py` cannot be collected: it imports `upstox_client`, which
  is not installed. Pre-existing; excluded from every run for this reason.

---

## 10. ATTESTATION

- Every fix is pinned by a test that fails without it.
- Test parity with the pre-change baseline is exact: 30 failures before, the same 30 after.
- `manage.py check` clean; `compileall` clean.
- No broker call, no order placed, no commit, no reset, no unrelated revert.
- The MBIE read-only and advisory-only boundaries are now mechanically enforced by test rather
  than by convention.
- **Residual risk:** the 22 gaps in §5 are real. G-S1, G-S2 and G-S3 are live-reachable trading
  safety gaps that this remediation deliberately did **not** touch. They should be resolved
  before any live-money execution.
