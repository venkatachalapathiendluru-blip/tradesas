# Signal Log — Unified Merge Report

**Date:** 2026-09-12 (Saturday, market closed)
**Scope:** Collapse the two signal-log pages into ONE Pro-gated page at `/signal-log/` (accounts), with `/marketdata/signal-log/` (marketdata) permanently redirected to it.
**Constraining protocol:** No changes to the `TradeSignal` model, signal generation, outcome resolution, win-rate/P&L computations, entry/SL/T1/T2/R:R/confidence/VIX/PCR/DTE/strategy logic, AutoTrade, broker APIs, Upstox, Redis/WebSockets, live ticks, the execution guard, reconciliation, or P&L Book. `EXECUTION_GUARD_ENABLED=True` preserved. No real broker calls. No git commits/resets/cleanup. No test signal rows were inserted.
**Verdict:** `SIGNAL_LOG_MERGE_COMPLETE`

---

## 1. Objective

There were two parallel signal-history implementations:

- `/signal-log/` (accounts) — today's signal cards, quickExecute, live chart, IV context, weekend banner, subscription gate, but a shallow 30-day history with a scalp tracker bolted on.
- `/marketdata/signal-log/` (marketdata) — richer history: all engines, day-grouped 14-column table, filters, sortable columns, engine performance, perf strip, analysis modal.

This task merged them: keep the single accounts page identity (URL, gating, today's cards, chart, IV context, weekend state) but power it with the marketdata-style unified history. One page, one URL, no duplicates.

## 2. Files Changed (this session)

| File | Change |
|---|---|
| `marketdata/urls.py` | `/marketdata/signal-log/` → `RedirectView` (301, `query_string=True`) to `/signal-log/`; `/marketdata/signal-history/` → 301 → `/signal-log/`; `/marketdata/signal-history/reset/` → 301 → `/signal-log/reset/`; `signal-log/reset/` still maps to `signal_history_reset` |
| `marketdata/views.py` | `signal_history_reset` posts redirect to `/signal-log/` |
| `accounts/views.py` | `signals_page` = merged unified view (marketdata-style history data feeds the accounts template) |
| `accounts/templates/accounts/signals.html` | Unified table (all engines, day-grouped, filters, sortable, analysis modal, engine performance, perf strip) replaces the accounts-side shallow history + scalp tracker |
| `marketdata/templates/marketdata/unified_setup.html` | Inbound "Signal History →" links (lines 1738, 2569) retargeted to `/signal-log/` |
| `marketdata/templates/marketdata/base_trading.html` | Sidebar help comment updated to reference the single merged log |
| `start_trading.sh` | Startup echo updated to reference the single merged log |
| `tests/test_signal_log_contract.py` | Contract tests rewritten for the merged page (single page + 301 redirect + unified semantics), 15/15 pass |

Historical docs that still mention `/marketdata/signal-log/` (`SIGNAL_LOG_AUDIT_AND_FIX_2026-09-12.md`, `SIGNAL_LOG_FINAL_UI_POLISH_2026-09-12.md`, `SIGNAL_LOG_UI_REDESIGN_2026-09-12.md`) were intentionally left unchanged as historical records.

## 3. Key Design Decision

Keep the accounts page as the single source (it carries the Pro gate, today's cards, live chart, IV context, weekend banner). Bring the marketdata richer history into it: all engines (Trend · Scalp · Vol Profile · Smart Money · Night · Harmonics), day-grouped 14-column table with client-side filters (Result / Side / Engine / strike-text search), sortable columns, engine-performance section, the perf strip, the `T1 Hit / T1 / SL / Expired / Active` legend, and the analysis modal. The old accounts scalp tracker section was removed — SCALP rows now appear inside the unified table (verified mixed-engine rows render).

## 4. Merged-Page Data Semantics (what `signals_page` now serves)

- Unified window: last **30 days INCLUDING today**, `direction__in=["CE","PE"]`, `[:300]`, no `signal_type` filter (previously accounts-side stats excluded today).
- `total` includes active signals; `total_closed` = resolved; `win_rate` = `wins ÷ resolved` (`resolved = wins + losses + expired`), integer, rendered as `26%` on real data. `hist_stats` (float win-rate) and `history_rows` kept as aliases for template/test compatibility.
- `days` grouping: date header rows + signal rows, 14 columns.
- Scalp signals merged: the standalone soup → unified table rows (`BUY CE · Scalp`), all stats/win-rate/include-expired semantics shared with the rest.

## 5. Redirects (verified with `curl -I` at `http://127.0.0.1:8002`)

| Legacy URL | Status | Location |
|---|---|---|
| `/marketdata/signal-log/?index=NIFTY` | 301 | `/signal-log/?index=NIFTY` |
| `/marketdata/signal-history/` | 301 | `/signal-log/` |
| `/marketdata/signal-history/reset/` | 301 | `/signal-log/reset/` |

`/signal-log/reset/` still hits `signal_history_reset`, which posts its redirect to `/signal-log/`.

## 6. Gates

| Gate | Result |
|---|---|
| `manage.py check` | Clean |
| `makemigrations --check --dry-run` | No changes detected (no schema/migration changes) |
| Full `pytest` | **1373 passed** (baseline pre-merge: 1371 → +2 net from test restructure), 14 warnings |
| `frontend/` `npx tsc -b` | TSC_OK |
| Contract tests `tests/test_signal_log_contract.py` | 15/15 pass |

## 7. Browser QA (Playwright, logged in as Pro user `qaqa`, port 8002)

> Note: `setViewportSize` reports against a display scale of ~1.107 — target 1920 → actual `documentElement.clientWidth` 2127, 1440 → 1594, 768 → 847, 375 → 411. All overflow/visibility checks use the actual rendered CSS-pixel width, which is what matters.

### 1920 target (actual 2127 — wide desktop)
- Renders merged page: perf strip, filter section, engine picker, 14-col `sh-table`, day-grouped, 27 signal rows + 5 day headers, IV & Volatility context (collapsed), Live Chart (5m/15m/1h/1D), legend.
- Real data: perf strip "Total 27 · Resolved 27 · Wins 7 · Losses 2 · Expired 18 · Win Rate 26% · Net Signal P&L +220.7% · Active 0". Mixed engines visible (TREND/SCALP/SMARTMONEY).
- Filters AND-correct: "Win" → 7 rows (T1/T2 Hit); Win + Scalp → 2 rows; strike search "23350" + filters → 0.
- Analysis modal opens with full data (levels, market context, result), closes cleanly.
- No horizontal overflow; 0 console errors.

### 1440 target (actual 1594 — desktop)
- Table intact, no overflow, perf strip present, Analysis buttons visible.

### 768 target (actual 847 — tablet)
- Grid mode (thead visible), VIX/PCR columns dropped (≤1024 rule), Analysis buttons visible, no overflow.

### 375 target (actual 411 — phone)
- Card-row mode (thead hidden, rows stack with data-labels), hamburger nav, search input, filter section, "27 signals" counter, day header groups.
- Win filter → 7 rows, all T1/T2 Hit.
- Analysis modal opens and fits viewport (375×645 inside 411×902), no horizontal overflow.
- **Defect found & fixed**: `.sh-table tbody tr.signal-row td.col-actions { display:none; }` under the 768px media query hid the Analysis button (and made the modal unreachable) on phones. Fixed to a full-width right-aligned action row (`display:flex; grid-column:1/-1; border-top:1px dashed var(--border)`). After fix, all 27 Analysis buttons visible at mobile and modal opens correctly.

### Console errors
0 in a fresh session post-restart. (7 `api/realtime` ERR_CONNECTION_REFUSED observed once mid-session were stale keep-alive sockets from the Daphne restart, not page defects — gone after reload.)

### Expected-at-weekend
2026-09-12 is Saturday: WEEKEND banner shows and today's signal card preview is absent (`hasTodayCards === 0`). That is correct market status, not a bug.

## 8. Notes / Follow-ups

- Mobile now surfaces the analysis modal for every signal row — the one functional gap found during width validation.
- No migration was created and no model was touched; the merge is entirely URL-routing + view/template consolidation.
- Legacy `/marketdata/signal-history/` URLs now 301 — any bookmarks/backtests still pointing at them will land on the merged page with parameters preserved.