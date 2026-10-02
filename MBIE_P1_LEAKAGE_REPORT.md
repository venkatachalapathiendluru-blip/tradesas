# MBIE P1 — Data Leakage Hardening Report

> **Scope**: Audit the full signal → backtest → ML → historical-data stack of
> TRADEASSIST PRO for look-ahead bias / data leakage, fix **confirmed** leaks
> with the smallest safe change, add regression tests, and document every
> candidate classified.
>
> **Fundamental rule enforced**: *A decision made at time T may use ONLY
> information that was available at or before T.*
>
> **Date**: 2026-09-20 · **Status**: COMPLETE

---

## Executive Summary

One genuine data-leakage defect was found and fixed, plus a latent (currently
inert) leak vector was documented. Every other suspected leak from the audit
and the 16-class checklist was investigated with file/line evidence and
classified **NOT_A_LEAK** (causal by construction or identical-instant data).

### Confirmed & fixed (1)

| # | Module | File:line | Leak | Class |
|---|---|---|---|---|
| L1 | Backtest Tier-1 (BHAV) | `marketdata/backtest_engine.py` `_bhav_signal()` | Backtest decides + enters at **day-`dt` close** but read **day-`dt`** NSE BHAV **EOD** option-chain (OI/PCR/max-pain/OI-walls). NSE BHAV copies are finalised **after** market close (~4:30 PM), so same-day EOD OI is information published *after* the decision instant. | Class 7 — current-day daily metrics used at decision |

**Fix (smallest safe)**: `_bhav_signal()` now reads the most-recent BHAV
snapshot **strictly before** `dt` (`date__lt=dt`, `order_by("-date").first()`).
This is exactly the data an intraday trader on day `dt` actually had. Every
downstream computation (PCR, max-pain, OI walls) and the `expiry` selection
(still `>= dt`, relative to the decision day) is untouched. When no prior BHAV
exists it returns `None` and `run_backtest` falls back to Tier-2 (yfinance+BS)
as before. When `HistoricalOptionSnapshot` is empty (current DB state), the
Tier-2 path is byte-for-byte unchanged.

### Investigated, no action needed — summary table

| Class | Engine / module | Verdict |
|---|---|---|
| 1. Future VIX | backtest (`vix_aligned.iloc[abs_i]`, EMA index verified causal); global VIXIndicator latest-row reads across `views.py`, `api_views.py`, `night_engine.py`, `tre_engine.py`, `stock_signal_engine.py` | `vix_aligned` reindexed+ffill → causal. VIXIndicator rows are `update_or_create(date=today)` intraday (`data_fetcher.update_vix`) → same-instant data, never next-day. **NOT_A_LEAK** |
| 2. Future PCR | live engines read `optionchain.data_cache` (live refresh); backtest now Tier-1 prior-day only | **NOT_A_LEAK** (live) / **FIXED** (backtest) |
| 3. Future max-pain | live: data_cache live chain; backtest: fixed with L1 | **NOT_A_LEAK** (live) / **FIXED** (backtest) |
| 4. Future option-chain snapshots | `HistoricalOptionSnapshot` now only read with `date__lt=dt` in backtest; `marketdata/services/institutional_data_engine.py` `_compute_monthly_pcr` reads last-35d → old data only | **NOT_A_LEAK** / **FIXED** |
| 5. Current-day daily close used intraday | `master_signal_engine` (`_build_mtf_signal` d1d / `_day_high` fallback), `historical_context`, `night_engine._compute_technicals`, `views.py` MarketRecord 1d writers (5m-aggregate, causal), `condition_engine._get_ohlcv` | yfinance daily/intraday bars fetched at decision time are **partial → causal**; MarketRecord 1d rows are written from partial 5m aggregates, never post-close-for-today. **NOT_A_LEAK** |
| 6. Future high/low | `_day_high/_day_low` (dc live or yfinance 5m partial) | **NOT_A_LEAK** |
| 7. Future volume / volume profile | FRVP (`frvp_engine.py` partial 5m bars), VPIE (`volume_profile_engine.py` real-time tick accumulation incl. today-until-now) | **NOT_A_LEAK** |
| 8. Future news | `news_engine.py` RSS fetch on request; sentiment window `now-36h → now` | Feeds pulled at call time; no scheduled pre-fetch path feeding decisions. **NOT_A_LEAK** (RSS latency notes below) |
| 9. Future regime | `regime_learning.log_regime` snapshots current values; accuracy updated only after outcomes resolve | **NOT_A_LEAK** |
| 10. Future labels as features | `ml_signal_enhancer.learn_from_signals` trains only on `outcome IN (WIN_T1,WIN_T2,LOSS,EXPIRED)` — resolved signals; `RegimeAccuracy` likewise | **NOT_A_LEAK** (offline training is legitimate; deltas applied to *current* live features) |
| 11–14. Normalization/clustering with future data | No global scaler/fit across the time axis in any decision path; GPT/AI providers get only current context (cai, trade_plans) | **NOT_A_LEAK** |
| 15. Complete-day feature calc | All daily-series features computed over rows `<= today` at compute time; partial-day rows are causal | **NOT_A_LEAK** |
| 16. `fii_net_flow` cache signal | `master_signal_engine.py`, `views.py` read `cache.get("fii_net_flow")` — key is **never written anywhere** in the codebase | Dormant code; forces neutral 0. **NOT_A_LEAK** but flagged as latent (see §5) |
| — | `strategy/advanced_backtester.py`, `strategy/backtester.py`, `options_backtester.py`, `reaction_tracker.py` | Evaluators use point-in-time `series.iloc[idx]` / `df.iloc[:i]`; `reaction_tracker` look-forward is *post-hoc outcome analysis*, not a decision input. **NOT_A_LEAK** |

---

## 1. Confirmed leak L1 — detail

- **File/function/line**: `marketdata/backtest_engine.py` (module), `_bhav_signal()`
  (function), call site `run_backtest()`.
- **Input**: `HistoricalOptionSnapshot.objects.filter(date=dt, index=index)` —
  the NSE F&O BHAV copy for **day `dt`**.
- **Decision timestamp**: day-`dt` close. `run_backtest` iterates
  `test_rows = df.iloc[start_idx:-1]`; for each row `spot = Close[dt]` and the
  signal/entry is taken at that close.
- **Publication timestamp of input**: NSE publishes a trading day's BHAV copy
  after market close (~4:30 PM same day). Final OI / max-pain / PCR for day
  `dt` is therefore **not known at 3:30 PM close** when the decision is made.
- **Why it is genuine leakage**: the end-of-day OI build-up (OI change, walls,
  PCR, max-pain) for day `dt` partially reflects the day's price action; using
  it to decide an entry *at day-`dt` close* peeks at outcomes (especially
  directional CE/PE OI walls) that only become knowable post-close.
- **Fix**: read the latest snapshot with `date < dt`. Applied.
- **Regression tests**: `tests/test_backtest_leak_guard.py` (5 tests) — creates
  prior-day + same-day BHAV sets with deliberately opposite OI skews and
  asserts: (a) same-day CE-heavy OI never leaks in (PCR reflects prior day),
  (b) same-day-only snapshots → `None` (fallback rather than leak),
  (c) expiry selection still keys off the decision day.

---

## 2. Full candidate audit (evidence trail)

### 2.1 Backtest engine (`marketdata/backtest_engine.py`)

- `run_backtest`: `df` spot daily, `vix_df` ^INDIAVIX daily.
  `vix_aligned = vix_df["Close"].reindex(df.index).ffill()` — VIX aligned to
  spot trading calendar with forward-fill; **no next-day peek**.
  `float(vix_aligned.iloc[abs_i])` = VIX on day `dt` (same-instant at close). OK
- EMA series: `_ema_series(closes, 20/50)` computed over all closes; index
  arithmetic `_ema_idx = abs_i - start_idx + len(ema20_series) -
  len(test_rows) - 1` verified to equal `abs_i` (point-in-time EMA through day
  dt). OK
- CPR: built from `df.iloc[abs_i - 1]` (previous day OHLC). OK
- DTE: `_nearest_expiry(index, dt)` uses deterministic NSE expiry calendar,
  `>= dt`. OK
- Outcome: uses `df.iloc[abs_i + 1]` (next day) and B-S with `dte - 1` —
  outcome only, not a decision input. OK
- Only leak found: BHAV same-day EOD (L1). **FIXED.**
### 2.2 Master signal engine (`marketdata/master_signal_engine.py`)

- Decision context built in `generate_trade_signal_for_index` (around line
  3236+): spot/vix/pcr/max-pain/chain/expiry all come from the live `dc`
  option-chain cache (live refresh, causal). DTE computed from real contract
  expiry vs today (`dte = max((exp_date - today).days, 0)`) — the truthfulness
  fix documented inline is **causal** (contract calendar info, not market
  outcome).
- `_build_mtf_signal` (line 1053): yfinance `period="1d"` 5m + `"5d"` 15m +
  `"60d"` daily, fetched at call time → partial bars at the decision instant,
  causal. Cached 5 min (`_MTF_TTL`) — same-window reuse, causal.
- `_build_fii_signal` (line 844): input `net_flow` from
  `cache.get("fii_net_flow")` — key **never written** → always 0 → neutral/dormant.
  (Latent, see §5.)
- `_day_high/_day_low` fallback: yfinance `period="1d" interval="5m"` at call
  time → partial-day high/low, causal.
- `_ema20` via `nightplan:candles` cache → daily candles, last bar partial
  until close — causal.
- `hist_ctx` (historical_context), `vp_data` (FRVP), pivot from latest
  `MarketRecord` 1d (written from partial 5m aggregates — causal while market
  open; final only after close, and no intraday decision runs after-close).

### 2.3 Option-chain / PCR / max-pain / VIX

- `optionchain/data_cache.py`: background thread refresh every ~15 s; public
  `get` = live snapshot; `get_age` freshness gate used by
  `accounts/signal_engine.py` (180 s stale → refetch). Causal.
- `optionchain/signal_engine_v2.py`: deprecated; weights table over live chain
  inputs.
- `accounts/signal_engine.py`: reads `data_cache` live with staleness gate;
  `_get_technical_indicators` yfinance 15m partial bars. Causal.
- `marketdata/views.py` sync routine: `fetch_index_history(symbol, days, ...)`
  with auto mode restricted to 09:15–15:25 IST; MarketRecord 1d written from 5m
  aggregates → record is "as-of-now" during session (causal), final only after
  close.
- VIXIndicator latest-row reads everywhere are `order_by("-date").first()`
  where date = today's row updated intraday → same-day current value, not future.

### 2.4 News (class 8)

- `news_engine.py` `fetch_articles()` pulls RSS on each call (4-min cache);
  articles filtered to `now-36h → now`. There is **no** scheduled prefetch that
  could carry articles into a later decision than their publish time. RSS
  aggregator timestamps come from the feed `pubDate` — trusted as published
  time. Residual risk (non-leak, outside P1): a faulty/future feed timestamp
  could bypass the window; mitigation option noted in §5.

### 2.5 Regime / ML (classes 9–14)

- `regime_learning.py`: `log_regime` snapshots current VIX/PCR/change;
  `record_outcome` writes accuracy only after outcomes resolve; confidence
  deltas read only resolved counts. Causal.
- `marketdata/services/ml_signal_enhancer.py`: `enhance_signal` uses *current*
  features plus previously-learned `MLFeatureWeight`/`RegimeAccuracy`;
  `learn_from_signals`/`retrain_ml_weights` train on resolved signals only
  (`outcome__in` member of resolved set). Legitimate offline training — not a
  live-decision leak.
- `cai/` (analytics/evidence/ai_service): decision-time context only; AI
  produces narrative from the provided current evidence dict — no future
  evidence injected.

### 2.6 Strategy backtesters (class 15)

- `strategy/advanced_backtester.py`: indicators precomputed once on the full
  series but read **point-in-time** via `series.iloc[idx]` (line 288) → causal.
- `strategy/backtester.py`: `hist = df.iloc[:i].copy()` before computing
  indicators → causal.
- `strategy/options_backtester.py`: uses `df_spot.iloc[i]`, `prev_close` from
  `iloc[i-1]` → causal.
- `marketdata/reaction_tracker.py`: `lookforward_candles` are used for
  *post-pattern outcome analysis* (success-rate stats), never as an input to a
  live entry decision → causal/invalid to classify as leak.

---

## 3. Files modified

| File | Change | Type |
|---|---|---|
| `marketdata/backtest_engine.py` | `_bhav_signal()` now reads latest BHAV snapshot with `date < dt` (prior published copy) instead of same-day `date=dt`. No other logic touched. | Bug fix |
| `tests/test_backtest_leak_guard.py` | New regression suite (5 tests) pinning the leak guard. | New test |

No new DB models, no migrations, no schema changes, no broker-execution code
touched, no new engines created, nothing committed to git.

---

## 4. Verification run

```bash
venv/bin/python manage.py check            # no issues
venv/bin/python -m pytest tests/test_backtest_leak_guard.py            # 5 passed
venv/bin/python -m pytest \
  tests/test_expiry_calendar.py \
  tests/test_day1_fixes.py \
  tests/test_signal_engine_scoring.py \
  tests/test_entry_exit_calculator.py \
  tests/test_risk_reward.py \
  tests/test_strike_calculator.py          # 91 passed
```

---

## 5. Latent / forward-looking concerns (no action in P1)

1. **`fii_net_flow` cache key is never written.** `_build_fii_signal` and the
   daily-setup FII strip read `cache.get("fii_net_flow")` which always misses →
   net_flow 0 → NEUTRAL weight 0. Not a leak (inert), but the FII signal is
   silently dead. If later enabled, the writer MUST only write **previous-day**
   (published) FII/DII figures, never an intraday "live" value, or it becomes a
   Class-16 leak. Leave disabled / wire to `FiiDiiRecord` most recent
   resolved date only.
2. **RSS `pubDate` is source-controlled.** Consider clamping
   `published_at = min(pub, now)` at parse time in `news_engine.fetch_articles`
   so a future-timestamped feed item cannot count as recent news. Today the
   `now-36h` window makes this theoretical, so it was not changed in P1.
3. **`nightplan:candles` 30-min cache & FRVP 1-hour cache**: staleness is a
   freshness concern, not leakage. Both fetch partial-day data at call time.
4. **BHAV backfill not yet populated**: `HistoricalOptionSnapshot` is currently
   empty, so the Tier-1 path is dormant. When `download_nse_bhav`/
   `backfill_bhav` populate it, the fixed prior-day semantics is what makes
   Tier-1 results trustworthy. Values produced by `run_backtest` on an
   empty tables remain identical to before (Tier-2 path unchanged).

---

## 6. Classification key used

- **GENUINE_LEAK**: decision uses information whose availability timestamp
  (publication time) is strictly later than the decision timestamp. → fixed.
- **NOT_A_LEAK / causal**: input is (a) a deterministic calendar/constant,
  (b) live data measured at the decision instant, (c) a partial current bar,
  (d) a resolved (past) outcome, or (e) training labels used only for offline
  model fitting and applied to present features at inference time.
- **LATENT**: code path that would be a leak IF its input source were ever
  populated incorrectly; currently inert (always neutral / missing).
