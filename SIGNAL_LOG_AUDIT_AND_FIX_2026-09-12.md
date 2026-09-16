# Signal Log — Audit & Fix Report (2026-09-12)

> Scope: the two Signal Log pages — `/signal-log/` (`accounts.views.signals_page`) and
> `/marketdata/signal-log/` (`marketdata.views.signal_history`). Goal: one correct, internally
> consistent Signal Log. Backend aggregation first, then UI, focused tests, full regression.
> Internal audit trail: `SIGNAL_LOG_AUDIT.md`.

## Verdict

**SIGNAL_LOG_FIXED** — the Signal Log is now internally consistent across both pages.
All wins/losses/expired counts, denominators, P&L semantics, columns, and window labels
match a single documented data contract. No definitional blocker arose, so no
`BLOCKED_NEEDS_DECISION` was needed.

---

## Source of truth

`accounts.TradeSignal` (accounts/models.py) — the single table both pages read. All stats
derive from `outcome` + `pnl_pct`, which are set authoritatively by
`accounts.resolve_signal_outcomes` (accounts/tasks.py:280-460):

- `entry_mid = (entry_lo + entry_hi)/2`
- `WIN_T2` when close ≥ target2; `WIN_T1` when close ≥ target1
- `LOSS` when close ≤ stop_loss OR close < entry_lo → exit_val = `max(close, stop_loss)`
- `EXPIRED` = resolved at EOD close between entry and SL (no T1/SL hit); exit_val = close
- `pnl_pct = round((exit_val − entry_mid) / entry_mid × 100, 1)`

## Findings & decisions

| # | Finding | Decision | Resolved |
|---|---|---|---|
| A | `6W 2L 23.1% WR` on screenshot is the **scalp header**, denominator includes EXPIRED (6/26 = 23.1%). This matches the established codebase-wide convention (decorators.py:126, views.py:1940/4720/11327). The performance page and daily-setup already used it; only marketdata `signal_history` and `_today_signal_stats` deviated. | Keep `win_rate = wins ÷ (wins + losses + expired)`. Never divide by wins+losses only. Surface `E` count and total so the number is unambiguous. | ✅ |
| B | Displayed P&L is **"Signal P&L"** (entry-mid → resolution exit), not Entry→T1. Screenshot `+71.4%` (Entry 76 / T1 110) is legit (WIN closed ~130.3 at EOD). | Keep formula (authoritative). Rename column "Signal P&L", add explanatory tooltip. | ✅ |
| C | `EXPIRED` is a distinct outcome (resolved at close, signed real `pnl_pct`, never a win/loss). It was rendered as "Done" with no count. | Count it, label it "Expired", explain via tooltip. | ✅ |
| D | `target2` EXISTS on the model and marketdata page; the accounts page showed T1 only. `T3` does not exist anywhere. | Add T2 column to accounts tables. Do not invent T3. | ✅ |
| E | Signal log = generated signals + paper outcomes. No reliable FK to executions (`AutoTrade.signal_ref` is free text, FK is FundTrade-only). | Do NOT fabricate an EXECUTION column. Label the page honestly; P&L Book covers executed paper trades. | ✅ (documented) |
| F | `/autotrade/pnl-book/` is a legitimate, different population (executed auto-trades). | Leave untouched; it is not consumed by the Signal Log. | ✅ (documented) |
| G | Timezone is `Asia/Kolkata`, `USE_TZ=True`; pages render IST. `14d`/`30d` labels and windows were purely label-driven. | No code change needed; labels now reflect actual windows. | ✅ |
| H | accounts page is per-index (default NIFTY). marketdata page's empty filter = "All" indices (documented scope, index badge per row). | Keep per-index badge; count card reflects the page scope. | ✅ |
| I | Two page implementations over one source duplicated all stat logic. | Enforce ONE data contract on both; no full template merge (large refactor, high regression surface, differing UX — intentionally out of scope). | ✅ |

## Regression found & fixed (window inconsistency)

- accounts 30d MAIN history excluded today (`generated_at__date__lt=today`) but the scalp
  14d history did **not** → today's scalp appeared only in the today-cards *and* the 14d table.
- **Fixed:** scalp 14d history now also excludes today, matching the main history; today's
  scalp lives only in the live today-cards. Today's "today" stats remain live-only.

## Changes made

### Backend — `accounts/views.py` (`signals_page` + helpers)
- Scalp 14d history query now excludes today.
- `_hist_stats` and `_scalp_stats` now expose `total` and `expired`; `avg_pnl` divides by
  the count of non-None pnls (not by all resolved), fixing a skew when pnl_pct was None.
- `_today_signal_stats` rewritten to align denominators and expose
  `total/wins/losses/expired/pending/win_rate/best_pnl` (win_rate = wins ÷ resolved).

### Backend — `marketdata/views.py` (`signal_history`)
- Scoreboard `win_rate` now `wins ÷ total_closed` (total_closed = total − active),
  matching the established convention.
- Per-strategy stats now compute `decided = wins + losses + expired` for weight/win-rate.
- `expired` passed into the render context.

### UI — `accounts/templates/accounts/signals.html`
- 30d + scalp headers show `{W}W {L}L {E}E {WR}% WR /{total} resolved` (E in grey with an
  "Expired — closed between entry and SL on expiry" tooltip; WR tooltip with the formula).
- Main history + scalp tables: added **T2** column; renamed **P&L → Signal P&L** with a
  "resolved exit vs entry (wins/expired book at close, losses at SL)" tooltip.
- Today's scalp card badge `Done → Expired`; today-stats hero gained an Expired stat-box.
- Mobile: history/scalp table cards are now horizontally scrollable (`overflow-x:auto`,
  `max-width:100%`) and the grid allows cell shrinkage (`min-width:0`), so the new T2 /
  Signal P&L columns are reachable on small screens. **No page-level horizontal overflow at
  tablet (768px) or mobile (375px).**

### UI — `marketdata/templates/marketdata/signal_history.html`
- Win-rate card sub-label now `13W · 11L · 51E` (populated, tooltip with formula).
- "Net P&L → Net Signal P&L", sub-caption "Closed trades only · resolution close".
- Sortable `P&L` header → `Signal P&L`.
- Per-strategy cards append `· {N}E` when the strategy has expired signals; table wrapper
  also scrollable on mobile.

### Tests — `tests/test_signal_log_contract.py` (new, 13 tests)
- Denomination contract: `6W 2L 18E → 23.1%` (accounts), zero-safe division.
- P&L passthrough vs naive Entry→T1 recompute (guards Issue B).
- T2 exposed in rows; EXPIRED distinct (signed ± pnl, not win/loss).
- Scalp history excludes today; index isolation on accounts page.
- marketdata scoreboard + per-strategy win-rate parity (wins ÷ total_closed).
- All-indices scope on marketdata page when no index filter; index-filter isolation.

## Verification

- `python manage.py check` → "System check identified no issues (0 silenced)."
- `python manage.py makemigrations --check --dry-run` → "No changes detected."
- `npx tsc -b` → clean.
- Full regression `pytest -q` → **1371 passed / 0 failed** (baseline 1358 + 13 new).
- Visual (browser, staff/pro user, live DB):
  - `/signal-log/?index=SENSEX` → 30d header `2W 2L 0E 50% WR /4 resolved · Avg +66.8%`;
    scalp header `1W 1L 17E 5.3% WR /19 resolved · 14d`; T2 + "Signal P&L" columns in both
    tables; Expired rows labelled; no layout break at desktop/tablet/mobile.
  - `/marketdata/signal-log/` → scoreboard `75 closed · 13W · 11L · 51E · 17% WR
    (13/75)`; "Net Signal P&L +398.6%" with resolution-close caption; strategy cards
    `8W·4L·43E` (SM), `2W·2L·8E` (Scalp); table horizontally scrollable on mobile.
  - Temporary preview user + screenshots removed after validation.

## Intentionally unchanged (documented, out of Signal Log scope)

- `resolve_signal_outcomes` exit/P&L formulas (authoritative).
- P&L Book population (`/autotrade/pnl-book/`, `AutoTrade` rows) — different population.
- No per-signal detail route / equity chart added; marketdata page's existing
  `#analysis-modal` is the signal-detail surface.
- No strategy/formula/threshold changes; no execution changes; no production APIs changed.
- No git commit made (per protocol, no destructive actions; all WIP preserved).