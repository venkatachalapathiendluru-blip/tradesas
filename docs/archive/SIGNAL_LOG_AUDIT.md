# SIGNAL_LOG_AUDIT — internal report (audit phase)

> Code-referenced internal audit. Not a user-facing doc. Screenshot issues verified against code + DB.

## Screenshot capture context

- User screenshot = `/signal-log/` (`accounts/views.py:2402` → `accounts/templates/accounts/signals.html`), NIFTY.
- Header chips `6W 2L 23.1% WR 14D` = **scalp tracker header** (signals.html ~730-734).
- Verified via DB: SCALP signals, NIFTY, generated in last 14d excluding today
  = 26 resolved (6 WIN, 2 LOSS, 18 EXPIRED). `wins/total = 6/26 = 23.1`. ✓ screenshot.
  `wins/(wins+losses) = 75` would be the *other* convention (not used here).

## SOURCE OF TRUTH

`accounts.TradeSignal` (accounts/models.py:331) — single table both pages read.
All stats derive from `outcome` + `pnl_pct` fields set by
`accounts.resolve_signal_outcomes` (accounts/tasks.py:280-460).

## Resolution semantics (authoritative, tasks.py:280-460)

- `entry_mid = (entry_lo + entry_hi)/2`
- WIN_T2: `close >= target2`;   WIN_T1: `close >= target1`
- LOSS: `close <= stop_loss` OR `close < entry_lo` → exit_val = `max(close, stop_loss)`
- EXPIRED: closed between entry-lo and SL at EOD, no T1/SL hit; exit_val = close
- `pnl_pct = round((exit_val - entry_mid)/entry_mid*100, 1)`
- ⇒ displayed P&L = "entry-mid → resolution exit", NOT "entry → T1".
  Screenshot +71.4% (Entry 76, T1 110) is legit: WIN closed at ~130.3 EOD.
- EXPIRED carries a real, signed pnl_pct (can be + or −). It is NOT "option expired
  worthless" and NOT "no trade". Model help text "Expired – no entry" is misleading.

## Calculation sources / population

| Definition | accounts/signals.html (this page) | marketdata/signal_history.html |
|---|---|---|
| win_rate | `wins / len(resolved)` **incl EXPIRED** (views.py:2500, 2523) | `wins/(wins+losses)` **EXCL EXPIRED** (views.py:15246) — OUTLIER |
| avg_pnl | `sum(pnl)/len(resolved)` — divides by all resolved incl. any None pnl (views.py:2501-2509) | `sum/len(non-None)` per strategy (views.py:15281) |
| window | MAIN 30d excl today; SCALP 14d **incl today** (views.py:2434-2450) | `[:300]` by `-generated_at`, all strategies, index filter optional |

Cross-page hard evidence of the established convention (wins **incl** EXPIRED):
- `accounts/decorators.py:126` (`wins/total`)
- `accounts/views.py` performance (`_today`/30d)  ~1940
- `marketdata/views.py:4720` `_strategy_win_rate`
- `marketdata/views.py:11327` daily-setup `signal_stats` (hero "Prediction Tracking")

⇒ **Established convention = wins / (wins + losses + expired); preserve it.
23.1% is correct. Do NOT hardcode 75%.**

## Primary decision (Issue A)

Signals page win rate is the established convention. The *display* is ambiguous
(`6W 2L` next to `23.1% WR`) because it shows W/L but hides the 18 expired = 26
and hides the denominator. Fix = surface `E` count + total, keep denominator.

## Issue B — P&L semantics

"Signal P&L" = entry-mid → resolution exit (% of entry-mid). Keep formula
(authoritative). Rename UI field & add explanatory label. No formula change.

## Issue C — EXPIRED

Distinct outcome state (count + label), never a loss/win. Note: pnl_pct ≠ 0 and
signed. Add legend + tooltip.

## Issue D — Targets

`target2` EXISTS on model + already shown on marketdata page. accounts page shows
T1 only → add T2 column (data already in `_make_row`). T3 does NOT exist anywhere
→ do not invent.

## Issue E — Signal vs execution

Log = generated signals + paper outcomes. No reliable FK to AutoTrade
(`AutoTrade.signal_ref` is free text; FK only for FundTrade managed path) →
do NOT add an EXECUTION column. State clearly in UI what the log is and link
to `/autotrade/pnl-book/` for executed (paper) trades.

## Issue F — P&L Book

`/autotrade/pnl-book/` (`autotrade.views.portfolio_page`, autotrade/urls.py:48) is a
legitimate, different population (executed auto-trades). NOT consumed by Signal Log. Leave.

## Issue G — Timezone

`TIME_ZONE = Asia/Kolkata`, `USE_TZ = True` (trading_assistant/settings.py:789). Both
pages render IST. 14d/30d labels & windows are fine. No hardcoded local UTC bugs.

## Issue H — Index isolation

accounts page: per-index, default NIFTY (views.py:2409). marketdata page: empty index
filter → ALL indices, but rows carry an index badge and the header shows Total (all).
That is the page's documented "All" scope. Keeping per-index badge = sufficient.

## Issue I — Duplication

Two page implementations over one source. Reconciliation strategy:
- Single **data-contract** definition (`wins/(w+l+e)`, "Signal P&L" semantics, EXPIRED
  as a state), enforced on both pages.
- Full template/endpoint merge NOT done (large refactor, high regression surface,
  different UX/scope). Both pages now render identical numbers for identical data.

## Chart / detail (Phases 6-7)

- marketdata page already has signal-detail modal (`#analysis-modal`, ~line 604,
  `rows_json`). accounts page has no modal — pointing at the marketdata page detail is
  enough (no per-signal route exists).
- No equity chart on either Signal Log page; `equity_points` lives only in the
  locked-preview decorator (accounts/decorators.py:130). No new chart is added
  (no new market-data architecture needed in Signal Log scope).