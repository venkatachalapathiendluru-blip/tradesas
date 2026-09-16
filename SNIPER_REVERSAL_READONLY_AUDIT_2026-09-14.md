# Read-only Audit — Sniper & Reversal Signal Apps

**Date:** 2026-09-14 (Mon) 13:56–14:10 IST
**Mode:** READ-ONLY. No code/template/data modified, no migrations, no git operations staged.
**Scope:** `/sniper/dashboard/` (sniper app) and `/reversal-signals/` (option_reversal app), including all underlying engines, templates, tasks, commands, and their interaction with the live data layer.
**Verdict at bottom of report:** `READ_ONLY_AUDIT_COMPLETE`

---

## 1. Executive Summary

The two "signal" apps are **visually rich but functionally hollow right now**:

- The **Sniper** app persists real computed levels, but its frontline data (option chain → ATM premium) is **98% synthetic** (`NSE.json` fetch is Akamai-blocked; NSE option chain fails; SENSEX level history is filled with fake rows all pinned to a synthetic premium of 30.0). It is scheduled on Celery beat but the beat scheduler has not run since 2026-07-17, so the "live" computations (`compute_levels`) never execute and the page shows only stored/stale + fallback render-time values.
- The **Reversal** app has a complete detection engine, but its persistence→enrichment→backtest→PRI pipeline is **unwired**:
  1. Detection is **not scheduled** and has never run for real (manual dry run found 837/843 candidates; DB has 0 `OptionReversal` rows).
  2. Entry/target/SL are computed **in-memory only** at page render time and the `reversal.save()` is commented out (`views.py:384`) → columns stay NULL.
  3. **Backtest is blocked by its own validation gate** (`backtest_engine.py:111`) because entry/SL/targets are never persisted → `backtest_status` stays `PENDING`, PRI/drawdown/win-rate never computed.
  4. Therefore today's page literally renders **"Take Signals (0)"**, the Skip section is hidden (empty), and the template-key bugs described in §17 are latent-but-real.
- **Expiry calendar is wrong for NIFTY**: SEBI moved NIFTY weekly expiry to **Tuesday** (Oct 2024), but the backend `option_utils.py`, `expiry_helper.py` and `calculators.py` all compute **Thursday**. The page's own frontend JS (`base_trading.html` `getExpiry()`) already uses Tuesday with holiday rollback — **JS and Python disagree**.
- **Execution safety: PASS.** Neither app contains broker/order/Upstox/autotrade integration — zero execution hooks. They are informational dashboards only.
- **Tests: NOT COVERED.** Both apps ship empty `tests.py`. `manage.py test sniper option_reversal` → `Ran 0 tests, OK`.

---

## 2. Scope & Method

- Read every relevant file in `sniper/` and `option_reversal/` (views, urls, models, engines, templates, management commands, tasks).
- Rendered both pages server-side with `force_login` (HTTP_HOST=`127.0.0.1:8002`) and saved to `/tmp/sniper_render.html` and `/tmp/reversal_render.html` for analysis. Note: `testserver` host → `DisallowedHost`; must use the real host.
- Grep-based sweep for execution/order hooks across both apps (Python + HTML).
- Verified live DB state, Celery beat schedule, crontab, and logs. Ran Django test runner against both apps.
- No files modified; report is a new untracked Markdown file only.

---

## 3. System State Snapshot

- Server: `http://127.0.0.1:8002` (Daphne, daphne PID 4993; celery worker -B PIDs 5012–5031).
- Stack: Django 4.2.11, Daphne 4.0 (ASGI), Celery 5.3.4, Redis.
- Today = Mon 2026-09-14, in `NSE_HOLIDAYS` → `_market_status()` = "closed" (correct — market closed).
- git: HEAD at `b9b6744`; 31 modified files + untracked `*.md` present in working tree — **left untouched** per read-only constraint. `db.sqlite3` (296.8 MB) is gitignored.
- Recent commits: `b9b6744`, `6d72639`, `74e1e9b`, `6b42210`, `b4f473a`.

---

## 4. Routing & Access Control

Project routes (`trading_assistant/urls.py`):
- `:14` `/reversal-signals/` → `option_reversal.urls`
- `:17` `/option-reversals/` → **301 redirect** to `/reversal-signals/` (the sidebar links to the legacy URL — works, but every nav click is a redirect)
- `:19` `/sniper/` → `sniper.urls` (namespace `sniper`)

`option_reversal/urls.py` (all read): `""` → `reversal_list`; `performance/`; `listing/` → `signals_listing_view`; `update/` (POST) → `update_reversals`; `api/ticker/`, `api/performance/`, `api/reliability/`, `api/reliability/evolution/<id>/`, `api/reliability/trends/`, `api/signal-detail/<id>/`.

`sniper/urls.py`: `dashboard/`, `dashboard/nifty/`, `dashboard/sensex/`, `api/` → `sniper_api`.

**Auth matrix (verified via decorator grep):**

| View | Decorator |
|---|---|
| `sniper_dashboard` (`sniper/views.py:359`) | `@preview_for_non_pro` |
| `reversal_list` (`option_reversal/views.py:174`) | `@preview_for_non_pro` |
| `signal_performance_view` (`option_reversal/views.py:866`) | `@preview_for_non_pro` |
| `sniper_api`, `signals_listing_view`, `update_reversals`, `market_ticker_api`, `performance_analytics_api`, `reliability_summary_api`, `reliability_evolution_api`, `live_reliability_trends_api`, `signal_detail_api` | **none** (no `login_required`/`pro_required`) |

Anonymous GET on `/reversal-signals/` → 302 `/login/?next=...`. `sniper_api` and the JSON endpoints are unauthenticated (only informational, but they expose computed values/premium math without auth).

---

## 5. Sniper App — Data Flow

```
sniper/views.py
  sniper_dashboard (POST "update_sniper" → update_all_indexes; GET → render)
    └ compute_sniper_for_index(index)
        ├ data_source chain: fetch_option_chain_for_sniper(symbol) [§8]
        │     → optionchain.services.fetch_option_chain → NSE (blocked) → synthetic [§8]
        ├ SENSEX close: fetch_sensex_close() [yfinance fallback / synthetic]
        ├ calculate_sniper_value(...) / calculate_sniper_value_from_pcr(...)
        ├ _estimate_atm_premium(index, atm, option_data)
        ├ assign_action(side, sniper, close, bias) → "BUY CALL/PUT", "Range Bound", ...
        └ persists SniperLevel / SniperTrade  (marketdata.models)
  sniper_api → JSON of stored+computed levels
```

- `compute_levels` Celery beat task (`sniper/tasks.py:23`) handles NIFTY+SENSEX — **not running since 2026-07-17** (§20).
- The dashboard template (`sniper_dashboard.html`) is a **pure server render**; no JS polling of sniper data (the only live bits come from the global ticker, §10).

---

## 6. Reversal App — Data Flow

```
option_reversal/views.py  reversal_list
  qs = OptionReversal.filter(index, ...)                       ← STORED rows (currently 0)
  for reversal in qs:
      calculate_entry_target_sl_with_expiry(...)                ← in-memory ONLY
      reversal.entry_price_min/max, target_1/2/3, stop_loss     ← set on object, NOT saved (:384)
      calculate_risk_reward, calculate_confidence_score
      recommend_expiry, estimate_greeks, pivots                 ← in-memory
      detect_market_trap, analyze_historical_performance
      predict_future_expectation
      trade_plan = generate_trade_plan(...)  if entry&SL&target present (:427)   ← always true in-memory
  tradeable = [r for r if trade_plan["recommendation"]=="TAKE"]  (:554-563)
  skip     = [r for r if trade_plan["recommendation"]=="SKIP"]
  context → buyer_terminal.html

option_reversal/views.py  update_reversals (POST)
  → detect_option_reversals("NIFTY", "1d") and ("SENSEX", "1d") → redirect

option_reversal/views.py  detect_option_reversals (:1373)
  MarketRecord 1d close → streaks → confirmed reversal per row → persists
  index/interval/reversal_date/from_to_trend/streak/change/bias/spot/strikes/remarks
  (NO entry levels, NO confidence_score, NO greeks, NO pivots → they are NOT part of the create() :1473)
```

---

## 7. Reversal Detection & Persistence (verified live)

- `detect_option_reversals` is **correctly written** (holiday filter, weekday filter, min 2-bar confirmation, streak grouping, `unique_together` on signal date, dedupe by `reversal_date` not streak).
- Dry-run inside an atomic/rollback transaction: NIFTY → 837 candidates, SENSEX → 843 candidates; DB row count before=0, after=0.
- **Root cause of empty feed:** nothing calls it. Not on `CELERY_BEAT_SCHEDULE` (which lists 68 tasks but no reversal task, `settings.py:414`), not on crontab, and it hasn't been run manually. Only entry point is the `/reversal-signals/update/` POST handler (`update_reversals`), which has **no auth decorator** and no rate limit.
- Persisted rows carry `entry_price_*`, `target_*`, `stop_loss`, `risk_*`, greeks, pivots, mitre as NULL; `confidence_score` stays default 50; `backtest_status` default `PENDING`; `result` default `HOLD`; `prediction_reliability` NULL.
- The page therefore recomputes everything in-memory at request time. Correctness of the card depends entirely on `spot` available at render and on `selected_expiry`.

---

## 8. Synthetic / Fabricated Data Inventory

This is the biggest data-integrity finding group.

1. **Option chain = synthetic Black-Scholes, no last price.** `fetch_option_chain_for_sniper` (`sniper/views.py:39,154`) → `optionchain.services.fetch_option_chain` → NSE direct fetch is Akamai-blocked → falls back to a synthetic chain generated with Black-Scholes carrying **only** `openInterest` + `impliedVolatility` (no `lastPrice`).
2. **`_estimate_atm_premium` formulas**: NIFTY (23400) → ₹137.6; SENSEX → ₹439.84 (ground-truth captured 2026-09-14). Formula `atm × vix × sqrt(5/365) × 0.4`.
3. **SENSEX stored levels are fabricated.** 22 `SniperLevel` rows for SENSEX **all pinned to 30.0** — clearly a synthetic stand-in, not computed from real option data.
4. **Hero card vs card contradiction on the sniper page (both live on the same render):** the hero panel shows one ATM premium (₹~128) and action "BUY CE", while the level card for the same day/index shows ₹137.6 and action "⚖ Range Bound". Different code paths, inconsistent numbers on one screen.
5. **NIFTY chain rows have `ce_iv:0, put_iv:0`**; SENSEX synthetic rows have "realistic" equal IVs (e.g. 21.4/21.4) — mixed provenance is not labeled in the UI.
6. **OptionChain in DB is stale/partial:** 34 rows, only NIFTY 23000/23500 strikes; the reversal backtester's `_fetch_option_data` (priority 1) finds these old rows rather than nothing.
7. **MarketRecord 1d** is real: NIFTY 3466 rows, SENSEX 3470 rows, 2011-09-02 → 2026-09-11.
8. **`signal_performance` / historical stats** are computed from `direction_correct` — which is only ever set by the `track_signal_outcomes` command; with 0 reversal rows the performance page shows an empty table.
9. **Reversal listing (`signals_listing.py`) hardcodes `"current_premium": 0`** ("Will be calculated from live data later" at :254/:342) — live premium is never attached.

---

## 9. Sniper Engine Formulas (verified)

- `calculate_sniper_value(option_data, atm)` (`sniper/views.py:81`) — sniper level from option chain + ATM.
- `calculate_sniper_value_from_pcr(pcr, close, atm)` (`:140`) — PCR-based fallback.
- `_estimate_atm_premium` (`:154`): `defaults = {"NIFTY": 80, "SENSEX": 120, "BANKNIFTY": 200}` (`:191`); result `max(value, 30)`.
- `compute_sniper_for_index(record_date, index, force_update)` (`:195`): writes `SniperLevel`/`SniperTrade` rows in `marketdata.models` (`SniperLevel` :478, `SniperTrade` :499).
- Stored ground truth: `SniperLevel` (2026-09-14, 23400, 129.52, Bullish); (2026-09-12 **Saturday**, 23400, 129.52, Bullish); (2026-09-11, 24000, 450.0, Bearish); `SniperTrade` both indices both sides = 137.6 / 103.2 / 185.76 / 227.04, conf 60.
- **Bug:** a `SniperLevel` row exists for **Saturday 2026-09-12** (duplicate of Monday's with identical values) — the engine does not guard against non-trading days when writing levels.

---

## 10. Real-Time Architecture

- `base_trading.html` (1445 lines, shared): global `RT` object polls `/marketdata/api/realtime/?index=` every **2 s** to update the top ticker chips. It is used by trade_decision/daily_trade_setup/safety_dashboard/alerts — **not** by sniper or buyer_terminal.
- **Sniper dashboard:** no JS updater; values are from server render (DB + live-ish chain at render time). "Update Today's Sniper" is a POST form (`sniper_dashboard.html:37`).
- **Buyer terminal:** has "Refresh Now" button + `refreshData()` JS that reloads via query params (re-render), plus a momentum chart fed from `momentum_days_json` (`buyer_terminal.html:247`). No WebSocket.
- **Reversal APIs** (`api/ticker`, `api/performance`, `api/reliability/*`) exist and are fetchable but are **not wired** into the buyer-terminal template flow for reactive updates.
- **No WebSocket client** in either app. Reversal `R` candidates are computed from EOD (1d/2m) `MarketRecord`, so "live" reversal state is stale by design at best.

---

## 11. Expiry Calendar Bugs (HIGH)

- **SEBI Oct 2024 circular**: NIFTY weekly expiry = **Tuesday**; BANKNIFTY monthly only; SENSEX weekly **Thursday** (first week of month for weekly-index).
- Backend _everywhere_ computes NIFTY as **Thursday**:
  - `option_utils.py:16-17,30-33` — docstring "weekly expiries (every Thursday)", next-Thursday math.
  - `expiry_helper.py:13-41` — `get_nearest_expiry` next-Thursday math; `is_expiry_day` returns `check_date.weekday()==3` (:155).
  - `calculators.py:163-164` — `days_ahead = 3 - today.weekday()`.
- Consequence today (Mon 2026-09-14): backend "nearest expiry" = Thu **2026-09-17**; actual NIFTY weekly expiry = Tue **2026-09-15** (2026-09-14 is a holiday; helper doesn't even roll for it).
- **Contradiction:** `base_trading.html` JS `getExpiry(2)` uses **Tuesday** with holiday skip via `NSE_HOLIDAYS_2026` — the page's own frontend disagrees with the Python backend.
- Holiday awareness: `get_india_holidays()` (`views.py:91`) is an `lru_cache(maxsize=1)` (fine), used by detection; detection also excludes weekends (:1443). But `_next_trading_day` in `track_signal_outcomes.py:29` only skips weekends, **not** holidays.

---

## 12. Strike & Premium Engines

- `calculate_strikes(spot, signal_type, index)` (`calculators.py:15`) → ATM/ITM/OTM/deep-OTM with steps.
- `calculate_entry_exit` (`calculators.py:63`): entry = premium ±10%, T1 = 1.5×, T2 = 2×, T3 = 3×, SL = 0.7× premium.
- `calculate_risk_reward` (:104), `recommend_expiry` (:151, next Thursday), `estimate_greeks` (:199), `calculate_confidence_score` (:262), `calculate_pcr` (:312), `calculate_max_pain` (:338), `calculate_position_size` (:360), `calculate_win_rate` (:410).
- **Off-hours premium:** `option_utils.calculate_entry_target_sl_with_expiry` uses days-to-expiry to marginal premium; `current_premium` returned to the template is thus expiry-based estimate, not live quote (`views.py:310-325`).

---

## 13. Option Chain Provenance & Staleness

- Vast majority of chain path is NSE-direct → blocked → synthetic BS chain with OI+IV only.
- `SniperLevel` SENSEX history is fabricated (30.0). Mixed CE/PE IV quality (0.0 for NIFTY, 21.4 both sides SENSEX).
- `OptionChain` table (34 rows, NIFTY 23000/23500) serves as a stale, partial backtest input.

---

## 14. Trade Plan Generator & Template Key Mismatch (MEDIUM)

`generate_trade_plan` (`trade_planner.py:307`) returns (verified lines 475-515):
`recommendation` ("TAKE"/"SKIP", :506), `adjusted_confidence` (:509), `dos`/`donts` (lists, :511-512), `capital_allocation` with **`total_investment` (:475), `max_loss_amount` (:476), `potential_profit_t2` (:478), `risk_reward_ratio` (string `"1:X"`, :482)**.

**`buyer_terminal.html` uses the WRONG keys** (source lines):
- `r.trade_plan.capital_allocation.investment` (template :359) vs generator `total_investment`
- `.max_loss` (:363) vs `max_loss_amount`
- `.profit_potential` (:367) vs `potential_profit_t2`
- `.rr_ratio` (:371) vs `risk_reward_ratio` (also a **string**, so `floatformat:1` returns empty)
- `r.trade_plan.what_to_do.0` (:377) vs generator `dos` (list)
- `r.trade_plan.avoid_if.0` (:380) vs generator `donts`
- `r.skip_reason` (:418, default "Low confidence") — **never set anywhere** (grep: appears only in this template).

**Dormant only because DB is empty.** The moment any `OptionReversal` row exists, the in-memory enrichment runs unconditionally (`views.py:300-348`) and `trade_plan` is generated (`:427`); 4 of the 4 capital metric boxes + "What to do / Avoid if" would then render blank/wrong on every TAKE card. `reversal_list.html` (the older template, correct keys) is **orphaned** — no view renders it (grep across `*.py`: only `buyer_terminal.html`, `signals_listing.html`, `signal_performance.html` are rendered).

---

## 15. Prediction Reliability Index (PRI)

- Base engine `reliability_engine.py`: weights **0.4 / 0.4 / 0.2** (`compute_reliability` :34) = `hist_success×0.4 + confidence×0.4 + drawdown_risk×100×0.2`, clamped 0–100. `calculate_historical_success` (:80) needs **≥3 similar COMPLETED backtest signals**, else default 50.0.
- Live engine `live_reliability_engine.py`: weights **0.35 / 0.35 / 0.30** (`compute_live_reliability` :189); `get_live_option_data` (:33) prefers real `OptionChain`, else **theoretical**: CE/PE intrinsic + time_value ≈ `strike × 0.02`.
- With no backtests, `prediction_reliability` on every signal = NULL → templates show `default`-ed/blank values; listing page shows PRI 0 (see §8.8).
- `ReliabilityHistory`: model fine; but its **`days_held` property (`models.py:591-596`) references `self.entry_date`/`self.exit_date` which do not exist on `ReliabilityHistory`** (those fields live on `OptionTrade`). Calling it raises AttributeError (latent dead-code, copy-paste bug). `manage.py test` does not cover it.

---

## 16. Backtest Engine (blocked by persistence gate)

- `backtest_engine.backtest_signal` (:35) → `_validate_signal` (:111): requires `entry_price_min`, `entry_price_max`, `stop_loss`, and ≥1 target (`has_target` :120). Missing → returns "Missing required fields", status stays `PENDING`.
- Since detection never persists those fields (§7), **every stored signal would fail validation** — backtest/PRI/win-rate can never populate. This is a hard pipeline dead-lock independent of scheduling.
- `_fetch_option_data` (:124) priority 1 = `OptionChain` by that timestamp (34 stale NIFTY rows), priority 2 = spot-movement estimate with crude intrinsic + time_value `max(50 - days_elapsed×5, 10)`.
- `_simulate_trade` (:203): checks SL first, then T3/T2/T1 per day; PASS on any target; FAIL on SL; EXPIRED when last bar ≥ lookback−1; `profit_pct` derived from max premium.

---

## 17. Signal Outcome Tracking

- `track_signal_outcomes` command: `_estimate_option_gain` uses a **hardcoded `leverage = 4.0`**; `_next_trading_day` skips weekends **only** (not holidays).
- `result` choices on model include `EXPIRED`, but the resolution + `direction_correct` flags are only ever set by this manual command; there is **no scheduled run** for it either.

---

## 18. Execution Safety (VERIFIED — PASS)

Grep for `place_order|orders|upstox|broker|execute|trade_engine|autotrade` across both apps (Python + HTML): **0 real hits**. Neither app imports `autotrade`, `upstox_orders`, or any broker SDK. No order ticket/modal, no WS hook, no auto-placement of SL/targets. The buyer-terminal is advisory-only. (The `setup_gate`/quick-trade widgets live in `unified_setup` / AutoTrade, not here.)

---

## 19. Index Isolation (NIFTY vs SENSEX)

- Both apps separate by `index` in queries (`qs.filter(index=...)`, sniper `compute_sniper_for_index(index=...)`).
- BUT cross-index bleed risks:
  - `_estimate_atm_premium` default values differ per index, but NIFTY/SENSEX both flow through the same `optionchain.services.fetch_option_chain` fallback; SENSEX chain is synthetic with **equal IVs that "look real"**, masking fabrication in the sniper SENSEX card.
  - Reversal detection mixes indexes only via separate query sets — clean.
  - SENSEX SniperLevel history is an obvious fabrication cluster (22×30.0) that would pollute any cross-index trained stats.
- **Lot-size constants:** both apps use their own `LOT_SIZES.get(index, 50)` (reversal `views.py:250`) and defaults — not the new centralized `marketdata.IndexConfig` (`get_index_config`), so they can drift from the DB-of-record (currently NIFTY=65).

---

## 20. Scheduling — What Runs vs Never Runs

`CELERY_BEAT_SCHEDULE` (`settings.py:414`, 68 tasks) includes `sniper.compute_levels` but **no** reversal task and **no** outcome/PRI task.

- crontab: **EMPTY** (dead since 2026-07-17).
- `django_celery_beat.PeriodicTask`: **EMPTY**.
- Logs (eod/intraday/premarket/startup/celery) all `mtime 2026-07-17` — worker alive but beat schedule not executing since then; only the manual/shell tasks have run.
- Reversal feeds, backtests, PRI updates, reliability-evoution snapshots have **no beat/executor at all**.

So the "live" signal features are effectively manual: `update_sniper` POST, `/reversal-signals/update/`, and management commands (`detect_option_reversals`, `update_reliability`, `track_signal_outcomes`, `backtest_signals`).

---

## 21. Logs & Historical Stats

- Last EOD backfill rows exist only up to 2026-07-17. "trade_plans removed — signals now generated by `accounts.signal_engine_v2` via Celery" — the reversal app is not part of that flow.
- Historical "win rates" seen in logs (NIFTY 7/13=53.8%, SENSEX 8/14=57.1%) refer to the removed older pipeline, not the current code path.

---

## 22. Database Ground Truth (2026-09-14 13:56 IST)

| Table | Count | Notes |
|---|---|---|
| `option_reversal.OptionReversal` | **0** | Feed empty |
| `option_reversal.OptionTrade` | **0** | |
| `option_reversal.ReliabilityHistory` | **0** | |
| `marketdata.SniperLevel` | 3 (NIFTY) + 22 (SENSEX) | SENSEX all 30.0 fabrications |
| `marketdata.SniperTrade` | both indices, both sides | prem 137.6/103.2/185.76/227.04, conf 60 |
| `marketdata.OptionChain` | 34 | stale NIFTY 23000/23500 only |
| `marketdata.MarketRecord` (1d) | NIFTY 3466 / SENSEX 3470 | 2011-09-02 → 2026-09-11 |

---

## 23. Templates Inventory

| Template | Rendered by | Notes |
|---|---|---|
| `sniper_dashboard.html` | `sniper_dashboard` | valid; uses `s.sniper.*`, `s.trade.*` |
| `buyer_terminal.html` | `reversal_list` (main) | **wrong trade_plan keys** (§14) |
| `signals_listing.html` | `signals_listing_view` (`listing/`) | standalone (Tailwind CDN, no base); fine keys; `current_premium` 0 |
| `signal_performance.html` | `signal_performance_view` | model-field keys only; correct |
| `reversal_list.html` | **none** | orphan/legacy template, correct keys — not wired to any URL |

---

## 24. Concurrency & Caching

- `get_india_holidays()` `lru_cache(maxsize=1)` per-process — fine.
- `reversal_list` caches recent reversals / trades per-request (`_recent_rev_cache`, `_trades_cache`). No shared mutable state issues (per-request).
- No Redis-based caching of sniper/reversal outputs; API endpoints do fresh DB/engine work per request.
- Celery beat state file (`celerybeat-schedule`) stale (2026-07-17).

---

## 25. Config & Constant Drift

- Reversal `LOT_SIZES.get(index, 50)` (`views.py:250`) and `option_utils`/`calculators` do **not** use central `marketdata.get_index_config` (DB `IndexConfig`). NIFTY lot is 65 (2026). Drift risk: premium → capital math on reversed-card assumes wrong lot size if config changes.
- Sniper premium defaults `{NIFTY:80, SENSEX:120, BANKNIFTY:200}` are hardcoded fallbacks ($:191).

---

## 26. Latent Bugs & Dead Code Index

1. `ReliabilityHistory.days_held` references nonexistent fields (`models.py:591-596`) → AttributeError if called.
2. `signals_listing.py:173` filters `.exclude(backtest_status="SKIP")` but "SKIP" is not a valid choice on the model (PENDING/COMPLETED/NO_DATA) — harmless but misleading; `home_view.py:26` same.
3. `r.skip_reason` used in template but never set (§14).
4. Duplicate Saturday `SniperLevel` (2026-09-12) — non-trading-day guard missing.
5. Hero-card vs card-level premium/action contradiction on sniper page (§8.4).
6. `reversal_list.html` orphaned.
7. NIFTY expiry: backend Thursday vs frontend-JS Tuesday; no holiday rollover in Python expiry helpers (§11).
8. `signal_detail_api`/`signals_listing` `current_premium:0` placeholders.

---

## 27. Severity Matrix

| # | Finding | Severity | Area |
|---|---|---|---|
| 1 | NIFTY weekly expiry wrong (Thursday vs Tuesday) backend-wide; JS/Python disagree | **HIGH** | expiry math |
| 2 | Reversal pipeline unwired: detection not scheduled; `save()` commented; backtest validation gate blocks all downstream | **HIGH** | pipeline |
| 3 | Synthetic/fabricated data server as "live": SENSEX levels 30.0, NIFTY chain IV=0, BS-only premiums, `current_premium`=0 | **HIGH** | data integrity |
| 4 | `buyer_terminal.html` trade_plan key mismatch (investment/max_loss/profit_potential/rr_ratio/what_to_do/avoid_if) | **MEDIUM** | template |
| 5 | Sniper dashboard shows contradictory premium (₹128 vs ₹137.6) and divergent action (BUY CE vs Range Bound) on one screen | **MEDIUM** | display |
| 6 | Beat schedule dead since 2026-07-17; reversal tasks absent from runtime schedule | **MEDIUM** | ops |
| 7 | Unauthenticated JSON APIs expose computed premium/levels | **LOW-MED** | auth |
| 8 | No tests at all (0 tests across both apps) | **MED** (coverage) | QA |
| 9 | `ReliabilityHistory.days_held` AttributeError latent; `SKIP` backtest_status invalid choice; Saturday SniperLevel | **LOW** | code |
| 10 | Lot sizes not read from central `IndexConfig` | **LOW** | config drift |

**Execution safety: PASS** — no broker/order/trading hooks (§18).

---

## 28. What Is Actually Honest / Working

- Detection algorithm logic (streaks, confirmation bars, holiday/weekend filter, dedupe/unique key) is sound.
- Sniper computation maths are deterministic and stored with real MarketRecord close inputs (when invoked).
- `signal_performance` view is correct against `direction_correct` (just never populated).
- Sniper `sniper_api` returns stored levels faithfully; `_market_status()` correctly reflects the holiday.

---

## 29. Recommended Priority Order (for a later WRITE session — NOT performed)

1. Fix NIFTY weekly expiry to Tuesday everywhere (option_utils, expiry_helper, calculators); ensure holiday rollback in Python to match `base_trading.html` JS.
2. Re-wire the reversal pipeline: schedule `detect_reversals` on beat (or daily_auto_update), uncomment `reversal.save()` OR persist entry/SL/targets at detection time, then allow `backtest_signals` + `update_reliability` + `track_signal_outcomes` to run and populate PRI/backtest fields.
3. Resolve the synthetic chain: label data provenance in UI, fix NIFTY CE/PE IV=0, guard non-trading days when writing SniperLevel, align hero/card premium+action paths.
4. Fix `buyer_terminal.html` keys (`total_investment`, `max_loss_amount`, `potential_profit_t2`, `risk_reward_ratio` formatted as `X`, `dos`, `donts`); conditionals around `trade_plan` before dereferencing.
5. Wire reversal JSON APIs into the buyer-terminal or remove them; add auth decorators to the unauthenticated APIs.
6. Add tests for both apps (detection, expiry, backtest gate, PRI math, template contexts).
7. Move lot-size reads to `marketdata.get_index_config`.
8. Delete dead `ReliabilityHistory.days_held` or fix to `OptionTrade`; drop the invalid `SKIP` exclude; remove orphan `reversal_list.html` or wire it.

---

## 30. Final Verdict

```
FUNCTIONAL STATE:   Sniper = displays stored + synthetic/estimated data; real-time compute path dead (beat off).
                    Reversal = feed EMPTY (0 rows); pipeline unwired end-to-end; backtest/PRI locked.
DATA INTEGRITY:     HIGH concern — fabricated SENSEX levels, synthetic chains, ambiguous provenance, IV=0 NIFTY.
EXECUTION SAFETY:   PASS — no broker/order/autotrade hooks in either app.
EXPIRY LOGIC:       HIGH concern — Python computes Thu for NIFTY weekly (actual Tue/day-of-week mismatch), inconsistent with JS.
TESTS:              NOT COVERED (0 tests).
REPORT:             WRITTEN. No files modified; no git operations; working tree state preserved.

READ_ONLY_AUDIT_COMPLETE
```