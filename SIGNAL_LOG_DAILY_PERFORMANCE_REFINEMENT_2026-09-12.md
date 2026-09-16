# Signal Log — Trading-Day / Daily-Performance Refinement

**Date:** 2026-09-12 · **Build:** TradeAssist Pro · **Verdict:** `SIGNAL_LOG_REFINEMENT_COMPLETE`

---

## 1. What was done

`/signal-log/` now separates **genuine trading-day signals** from **non-trading-day /
demo artifacts**, adds a compact per-trading-day **DAILY PERFORMANCE** view, and gives
every aggregate an explicit definition via tooltips.

### New UI on `/signal-log/`

1. **Header meta** — `Signals N` (trading-day count), plus a conditional `Demo M` chip.
2. **Performance bar** — labels renamed with tooltips: *Signals · Resolved ·
   Wins · SL Hits · Expired · Open · Win rate · Σ Signal P&L*. Win-rate and Σ P&L
   tooltips state exact formulas; Σ P&L explicitly says it is **not** a portfolio,
   account, or rupee return.
3. **`.perf-note`** strip — one-line recap + `FILTERED` badge whenever a window,
   search, result, side, or engine filter is active.
4. **Segmented nav** — `[Signals] [Daily Performance] [Engines]`; `view=signals|daily|engines`
   selects the initial pane (default `signals`, backwards compatible).
5. **Daily Performance pane** (`#pane-daily`) — newest day first, each `<details>` day
   shows `W / L / E / O / WIN RATE / DAY P&L` on desktop (grid) with a compact label
   layout on mobile (`data-lbl` `::before`). Body collapsed by default ≤768px with a
   `Collapse/Expand` toggle (`matchMedia` + manual override).
6. **Demo / non-trading-day section** — subdued `DEMO / NON-TRADING DAY DATA` table
   rendering stored values **verbatim** (`+10%`, `—` for missing), non-clickable,
   excluded from every figure.

### id=931 handling (binding owner decision)

id=931 (`2026-09-12` Saturday, NIFTY CE 18000, `WIN_T1`, `pnl_pct=10.0`, no
exit/resolved, spot=atm=18000) is the **only** non-trading-day record in the DB.

- **Never mutated or deleted.** Rendered verbatim in the demo section: `Sat 12 Sep '26 ·
  07:46`, `CE 18000`, `76 – 80`, `57`, `110`, `T1 Hit`, `+10%`, `DEMO`.
- **Excluded from every trading-day performance figure** — header count, perf bar
  (Signals/Resolved/Wins/SL/Expired/Open/Win rate/Σ P&L), `hist_stats`, daily
  aggregation, `rows_json` (so no modal binding, no clickable row).
- No formula is recomputed for it (no T1-math implied); its stored `pnl_pct` is shown.

## 2. Classification rule

```python
# accounts/views.py — module-level, added above signals_page
def _is_nse_trading_date(d):
    if d.weekday() >= 5:                       # Sat/Sun
        return False
    if d in _india_holidays():                 # canonical MH holiday calendar
        return False
    return True
```

`_india_holidays()` from `accounts/signal_engine.py` is the calendar the signal
engine itself uses, so classification matches what would have generated the signal.
No calendar logic was edited; `marketdata/expiry_calendar.py` untouched.

## 3. Data contracts enforced (locked formulas)

1. **Win rate** = wins ÷ (wins + SL hits + expired). Open excluded from denominator.
2. **Day win rate** = same formula per trading day; 0% when no decisions.
3. **Σ Signal P&L** / **Day P&L** = arithmetic sum of **stored** per-signal `pnl_pct`
   for resolved rows. Missing P&L is **skipped, never zeroed**; an all-missing day/set
   renders `—`. Pending rows never contribute.
4. `target2` exists; no `target3`. P&L never recomputed "to T1" (stored value is truth).
5. Per-index isolation unchanged; window is inclusive 30d including today; all engines.

## 4. Tests

`tests/test_signal_log_contract.py` — new `TestDailyPerformanceContract` (7 tests):

| Test | Asserts |
|---|---|
| `test_daily_perf_groups_newest_first_with_correct_counts` | 2 days newest-first; counts per day; day WR = wins/(w+l+e); day P&L sum skips pending |
| `test_weekend_row_flagged_demo_and_excluded_from_every_figure` | Sat row → `demo_rows`, absent from `rows`, banner total, `hist_stats`, Σ P&L, daily |
| `test_day_pnl_skips_none_and_pending_dash_when_all_missing` | None-skip vs zero; all-missing day → `day_pnl=None` |
| `test_only_weekend_rows_displays_no_trading_state` | `no_trading_rows=True`, "NO TRADING SIGNALS" empty state, empty `daily_perf` |
| `test_view_daily_selects_daily_pane` | `?view=daily` → pane-daily visible, pane-signals hidden |
| `test_weekend_row_never_in_rows_json` | demo id absent from `sl-data` payload; demo banner present |
| `test_default_view_remains_signals_for_backward_compat` | default `view_sel=signals`, pane-daily hidden |

Full suite: **1398 passed** (all apps; includes the 40 signal-log contract tests).
`manage.py makemigrations --check --dry-run` → **No changes detected** (no schema work).

## 5. Browser QA (Playwright, dark + light, 375 / 1440+ px)

- Header meta, perf-bar tooltips, `.perf-note`, FILTERED chips, seg tabs all render.
- Signals pane mobile cards + desktop table intact (`Showing 1–26`).
- Daily pane: 4 trading days, newest-first; `Fri 11 Sep: 1W 2L 4E / 14% / −18.5%`,
  `Thu 10 Sep: 4W 0L 4E / 50% / +195.7%`, `Wed 09 Sep: 1W 0L 5E / 17% / +33.5%`,
  `Tue 08 Sep: 0W 0L 5E / 0% / —`. Sum of day P&L = **+210.7%** = top-bar Σ Signal P&L.
  Top-bar win rate 23% = 6/26 = Σ days (1+4+1+0 / 2+0+0+0 / SL, 4+4+5+5 expired).
- Day expansion shows 7 mini-rows with time/signal/entry/SL/T1/result/P&L.
- Demo section: id=931 verbatim `+10%`, DEMO badge; `rows_json` = 26, id 931 excluded.
- Light theme: demo P&L green survives design-system `!important` override
  (`rgb(21,128,61)`); demo badge amber. Dark theme re-verified after toggle.
- Seg pane switching (`Signals/Daily/Engines`) updates `hidden` + `.on`/aria-state.

## 6. Files changed

- `accounts/views.py` — `_is_nse_trading_date`; row fields (`date_long`, `gen_date`,
  `gen_iso`, `is_trading_day`); `trading_rows`/`demo_rows` split; stats/pagination/
  engine/index-stats over trading rows; `daily_perf` aggregation; `filtered`,
  `view_sel`, `no_trading_rows`, `demo_count` context.
- `accounts/templates/accounts/signals.html` — seg CSS + `seg-pane[hidden]`, `.perf-note`,
  `.fchip`, daily-perf grid/mobile styles, demo-table styles + light-mode `!important`
  overrides, `#pane-engines`/`#pane-signals`/`#pane-daily` markup, seg JS + daily
  collapse JS, empty-state text.
- `tests/test_signal_log_contract.py` — `TestDailyPerformanceContract` (7 tests).

No git operations performed. No database or schema changes.