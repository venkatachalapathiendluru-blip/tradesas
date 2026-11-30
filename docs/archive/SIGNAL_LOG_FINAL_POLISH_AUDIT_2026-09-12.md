# SIGNAL LOG — Final Polish & Audit Report

**Date:** 2026-09-12 · **Status:** SIGNAL_LOG_FINAL_COMPLETE

## 1. Scope

Final audit + professional UI polish of the Signal Log page (`/signal-log/`), the 30-day
prediction-tracking view backed by `accounts.TradeSignal`. All verification green:
33/33 contract tests, full suite 1391 passed (1382 baseline + 9 new), `manage.py check`
clean, no pending migrations, frontend `tsc -b` clean.

## 2. Data Integrity — Audited & Verified

- **Authoritative chain:** resolver (`accounts/tasks.py:resolve_signal_outcomes`) →
  `TradeSignal` model → `accounts/views.py:signals_page` → template. Every value the
  browser displays is served from the DB; the browser never recomputes levels, outcomes,
  exit prices, or P&L.
- **30-day rows internally consistent:** entry-mid, SL, T1, T2, R:R, confidence, VIX, PCR
  bucket, and outcome all reconcile across every non-demo row. Distinct signal dates
  2026-09-08 → 2026-09-12 in the recent window.
- **Resolution semantics verified:** `WIN_T2` / `WIN_T1` = closed above target at 3:35 PM
  resolution; `LOSS` = stop-loss triggered; `EXPIRED` = closed between entry and SL;
  `PENDING` = open, resolving later.
- **`+71.4%`, `-3.9%`, `+13.4%`, `+10%`** display verbatim (`floatformat:-1` — unchanged).

## 3. The id=931 Anomaly — Disposition (Owner decision)

**Owner decision (binding):** treat as a **demo/seed artifact**. No DB row modified, no
P&L formula or resolver touched.

| Field | Stored value |
|---|---|
| index / side | NIFTY CE 18000 "MAIN TREND" |
| generated | 2026-09-12 07:46 IST |
| entry / SL / T1 / T2 | 76–80 / 57 / 110 / 150 |
| spot / atm | both 18000 (impossible for 2026 NIFTY ~23,400) |
| outcome | WIN_T1 |
| pnl_pct | **10.0** (stored verbatim) |
| exit_price / resolved_at | **null / null** (rendered as "—") |

- `WIN_T1` + `exit_price=None` is internally inconsistent with the production resolver
  (all five resolver paths write `resolved_at`; a WIN_T1 implies exit ≥ T1 ≈ +41%).
- **No production code path generates it** — verified against `signal_engine.py`
  (`_auto_resolve_previous`), `tasks.py`, and views. Only seed/test files reference 18000.
- **UI handling (per directive):** shows stored `pnl_pct` verbatim (`+10%`), renders
  missing `exit_price`/`resolved_at` as "—", and the modal states the authoritative basis
  ("Expired above Target 1 — closed at market close resolution") without implying any
  T1-derived exit price. Nothing recomputed, nothing implied.

## 4. View Changes (additive, no behavior change)

- **`accounts/views.py`**
  - `_OUT_LBL`: LOSS label `"Loss"` → `"SL Hit"` (legend/table/modal now use "SL Hit").
  - `_make_row`: adds `"resolved_at_str"` (IST `%d %b '%y %H:%M`, or null) so the modal
    can show the authoritative resolution timestamp; `"index": h.index` retained.
  - `rows_json_list`: row dict minus `date`, then date re-serialized as IST string —
    `exit_price` / `resolved_at_str` are in the modal JSON (locked by tests).
- **`tests/test_signal_log_contract.py`**: 33 tests (24 existing + 9 new
  `TestCalculationConsistency`). New coverage: float precision, missing-exit rendering,
  PENDING "Open", reserved dash cell markup, +10% verbatim, no +41% implication,
  +240% guard for the demo vega ring. `_make_signal` helper accepts
  `exit_price=None, resolved_at=None`.

## 5. UI Polish Delivered (`signals.html` — CSS + markup + JS)

1. **Breadcrumb**: `Home › Track › Signal Log › NIFTY` (compact, `.sep` separators,
   "Track" = sidebar group).
2. **Header**: `Signal Log NIFTY` + `ALL INDICES` tag; meta compacted to
   `Window 30d · Signals N · Server-resolved`.
3. **Market status strip**: compact, no dot glow, tokenized colors.
4. **Index tabs removed** — replaced by an **Index select** in the single filter bar
   (NIFTY / SENSEX / BANKNIFTY / ALL). `ALL` view verified: Index column + chips.
5. **Filter bar**: single row [Search · Index · Result · Side · Engine · Window ·
   rows-per-page · Clear]. Redundant "Filter" submit button removed (Enter still submits).
   Verified wrapping at 1024 (2 lines) and 375 (stacked).
6. **Perf bar**: `Net P&L` → **`Σ Signal P&L`**; window/record tags tokenized.
7. **Table**: numeric columns right-aligned with tabular-nums (`th.r`/`td.r`), centered
   `#`/Result/Detail, `scope="col"`, sortable-header arrows; secondary columns
   (T2/R:R/Conf/VIX/PCR) collapse below 1080.
8. **Levels / P&L colors**: `lvl-entry` light-blue, SL red, T1 green, T2 deep-green;
   P&L pos/neg/na. **Light-theme guard:** design-system forces `#1E2A4A !important` on
   `table tbody td` in light mode; scoped `!important` overrides restore level/P&L hues.
9. **Row affordances**: 38px rows, inset status accent on focused row, hover tint, row↔card
   consistency; detail button `title`/`aria-label`.
10. **Outcome badges**: uppercase across all states; `Open` keeps blink dot; legend dots
    tokenized; legend + footer note document P&L definition ("stored entry-mid →
    resolution, never recomputed to T1"), win-rate denominator, and Σ definition.
11. **Modal**: KPI cards (Entry/SL/T1/T2/R:R/Conf/VIX/PCR) with theme-aware colors; new
    `.m-res` facts row (`Exit` + `Resolved` from stored fields, "—" when null);
    authoritative outcome basis text per outcome; ESC closes (verified), fits mobile.

## 6. Exploration / Decisions

- **`p—` vs decimals**: test suite locks `floatformat:-1` output (`+71.4%`, `-3.9%`,
  `+13.4%`, `+10%`); switching to `floatformat:1` was **abandoned**.
- **Light theme**: tokens confirmed in `design-system.css` (`:root` dark, `[data-theme="light"]`
  overrides); base template toggles via `data-theme` + `localStorage.ta_theme` (`ver=4`).
- **Standalone page** stays semantically separate from legacy `/marketdata/signal-history/`
  (routing untouched); sidebar already groups it under **Track**.

## 7. Verification Matrix

| Check | Result |
|---|---|
| Contract suite (test_signal_log_contract.py) | **33 passed** |
| Full pytest | **1391 passed / 0 failed** (baseline 1382 + 9 new) |
| `manage.py check` | clean |
| `makemigrations --check --dry-run` | no changes |
| `frontend npx tsc -b` | exit 0 |
| Visual QA — dark 1920/1024/375 | no overflow; table↔cards switch correct |
| Visual QA — light 1920/1024/375 | tokens correct; overrides active; modal fits |
| id=931 verbatim rendering | `T1 Hit · +10%`, exit/resolved "—", no T1 math |
| ALL-index view | Index column, select=ALL, chips/title correct |
| Modal mobile | opens from card, fits 375px, ESC closes |

## 8. Files Touched (this task)

- `accounts/templates/accounts/signals.html` — UI polish (CSS/markup/JS).
- `accounts/views.py` — `_OUT_LBL`, `resolved_at_str` (additive).
- `tests/test_signal_log_contract.py` — 9 new calculation-consistency tests.
- This report.

## 9. Verdict

**SIGNAL_LOG_FINAL_COMPLETE.** Signal data is stored-truth, verbatim-rendered; the UI is
polished for dark/light + desktop/tablet/mobile; every locked contract assertion passes;
id=931 is documented as a demo/seed artifact per owner decision and displayed verbatim.