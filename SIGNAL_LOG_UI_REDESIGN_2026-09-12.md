# SIGNAL LOG UI REDESIGN — 2026-09-12

**Verdict: `SIGNAL_LOG_UI_COMPLETE`**

Both signal-log pages (`/marketdata/signal-log/` and `/signal-log/`) were redesigned into the compact F&O-terminal look, all gate checks pass, and live-browser QA at desktop/tablet/mobile widths was completed. One real display bug was found and fixed during QA (see §7).

---

## 1. Objective

Finish the UI/UX redesign of the two Signal Log pages:

- `/marketdata/signal-log/` — server-rendered engine-level log (15 columns, hour-grouped).
- `/signal-log/` — account/user-facing log (9 columns, index tabs, market strip, today stats, 30d history, 14d scalp tracker, 5m lazy chart).

Design target: compact F&O terminal look, desktop-first, usable at tablet (768) and mobile (375). Presentation-only; no trading-logic changes.

## 2. Scope Boundaries (respected)

- No signal generation / strategy / entry / SL / target / confidence / PCR / DTE / VIX / R:R / sentiment-logic changes.
- No AutoTrade, broker, execution-guard, reconciliation, live-tick, Upstox, Redis, WS, Celery, AI/LangGraph changes.
- `EXECUTION_GUARD_ENABLED=True` untouched.
- No git staging, commit, or reset; all WIP preserved.
- `SIGNAL_LOG_AUDIT_AND_FIX_2026-09-12.md` (backend/data-fix report, `SIGNAL_LOG_FIXED` verdict) NOT modified.

## 3. Data Contract (unchanged)

- `win_rate = wins ÷ (wins + losses + expired)`.
- Signal P&L = stored `pnl_pct`, rendered `—` when missing.
- T2 is the max target (never T3).
- EXPIRED treated as neutral.
- All timestamps rendered in IST (pre-formatted strings in `day`/`time_str`/`date`).

## 4. Files Changed

| File | Change |
|---|---|
| `marketdata/templates/marketdata/signal_history.html` | Full v2 rewrite of filter bar, engine chips, scoreboard, table rows, day headers, modal, JS filter/sort/highlight logic. |
| `accounts/templates/accounts/signals.html` | Full account page redesign (T2 column + P&L tooltips preserved, contract markers by design). |
| `marketdata/views.py` (`signal_history`, ~line 15328) | One-line fix: pass the **list** as `rows_json` instead of `_json.dumps(rows_json_list)`. Fixes double-encoded JSON in the `#sh-data` script tag. |

Shared base template and `design-system.css` were left untouched.

## 5. marketdata Template v2 — What Changed

- **Kicker**: `{{ total }} SIGNAL{{ pluralize }}` + per-index suffix in `<title>` / page heading.
- **Filter bar → fixed strategy buttons** (Trend / Scalp / VP / SM / Night / Harm) with inline `onclick="setFilter('strategy',<VAL>,this)"`. No generated-list loop.
- **Index filter → server-side links** (`<a href="{% url 'signal_history' %}?index=…">`); All/Index active classes server-rendered.
- **Reset → navigation link** (`href="{% url 'signal_history' %}"`); JS only toggles its visibility.
- **Engine weight chips**: `weight>=1` → green `AUTO ×w`; `>0` → amber; else grey `AUTO OFF`; hover title shows `weight_reason`.
- **Rows**: `data-outcome` / `data-dir` / `data-strategy` / `data-sid` / `data-day` attributes + inline `data-search` string for filtering/search.
- **Confidence cell**: inline h/m/l class by threshold (65/40) + `%` suffix.
- **Direction badge**: `BUY CE` / `BUY PE`.
- **Day headers**: `<tr class="day-hdr-row" data-day-hdr="…">`; collapse logic matches `hdr.dataset.dayHdr` ↔ `tr.dataset.day`.
- **Modal header icon**: static `<i class="bi bi-bar-chart-line">`; JS swaps to `.modal-hdr-icon.CE/PE` with arrow-up/down-circle-fill on open.
- **JS state**: `{search, outcome, dir, strategy}`; `highlightRow(id)` toggles `.row-focused` by `data-sid`; sort reads numeric cells via `/₹,%+/g` strip.

## 6. Known Bugs Fixed During v2

All 10 defects found in the v1 rewrite pass were corrected:

1. `strategies` loop → fixed buttons (context key absent).
2. Index filter JS `data-group="index"` → server-rendered anchors.
3. `conf_class` context key → inline threshold classes.
4. `search_str` per-row key → inline `data-search` composition.
5. `st.auto` → real weight chips.
6. `75` hardcoded → `{{ total }}` kicker.
7. `cut:'E'` badge text → `BUY CE` / `BUY PE`.
8. Day-header JS vs server `data-day` mismatch → `data-day-hdr`.
9. Modal icon class mismatch → CE/PE class + innerHTML swap.
10. `url 'daily_setup'` → `url 'daily_trade_setup'` (NoReverseMatch in tests).

Plus polish: day pills gated on section counts; first table cell simplified to time.

## 7. Bug Found & Fixed During DOM QA

- **Symptom**: clicking any `Analysis` button logged `TypeError: rows.find is not a function`; modal never opened.
- **Root cause**: `rows_json` was already a `json.dumps`ed **string** in context (views.py:15328). `{{ rows_json|json_script }}` serializes it again, so the `#sh-data` script content was an escaped string containing JSON; `JSON.parse` yielded a `string`, not an array.
- **Fix**: pass `rows_json_list` (the Python list) so `json_script` serializes exactly once. `JSON.parse` now yields the 76-row array; modal opens and populates correctly. Only consumer of `rows_json` (confirmed via repo-wide grep); no contract test referenced the value type.

## 8. Gates (all green)

- `manage.py check` → `System check identified no issues (0 silenced).`
- `makemigrations --check --dry-run` → no changes detected.
- `npx tsc -b` (frontend) → exit 0.
- `pytest tests/test_signal_log_contract.py -q` → **13 passed**.
- `pytest -q` (full suite) → **1371 passed** (13 warnings, pre-existing).

## 9. Visual QA Performed (live browser, authenticated)

QA user: temporary staff account `qaqa` (pro/lifetime), created for this session, **deleted afterward** (see §12).

### Desktop 1440×900 — `/marketdata/signal-log/`
- Scoreboard renders: Total 76 · Wins 14 · Losses 11 · Expired 51 · Win Rate 18% · Net P&L +408.6%.
- Kicker `76 SIGNALS`, day headers (`12 Sep '26 · Sat`), T2 column, conf `75%`, `BUY CE/PE`.
- Interactions verified:
  - Result filter `Loss` → 11 visible, all `data-outcome=loss`; count `11 signals`; non-matching day headers hidden (4 remaining); `Clear filters` link appears. Reverted via `All`.
  - Search `BANKNIFTY` → 26 rows, all `idx-badge = BANKNIFTY`, count updates.
  - Sort on Conf column → desc/asc/desc toggle correct.
  - Analysis modal opens; header `18000 CE`, sub `NIFTY · 12 Sep '26 07:46 IST`, icon `modal-hdr-icon CE` + arrow-up-circle-fill; Entry/SL/T1/T2/Spot/Conf/R:R/VIX/PCR populated; outcome box `T1 Hit / +10%`; row `.row-focused` highlight applied. Close works.
  - Index filter `SENSEX` (server link) → navigates to `/?index=SENSEX`; title `Signal Log · SENSEX`, kicker `23 SIGNALS`, 23 SENSEX rows, active pill correct.
  - Strategy filter `SM` → 16 rows all `SMARTMONEY`, count `16 signals`, active chip `SM`, page scrolls to table; reset to `All` restores 23.

### Desktop — `/signal-log/`
- All contract markers present: `<th>` headers incl. `T2`; body contains `+71.4%`, `-3.9%`, `+13.4%`, and `150`.
- Lazy chart button (`5m`) and `#sig-lw-overlay` present.
- Full-page screenshot captured (`accounts-signal-log-full.png`).

### Tablet 768 / Mobile 375
- Both pages: no horizontal document overflow (`scrollWidth <= clientWidth`).
- marketdata table wrapper fits 355px at 375; card layout intact; Analysis button opens/closes modal on mobile.
- accounts page renders full 9-column history without overflow.

## 10. Recent Changes Made During This QA Cycle

- `marketdata/views.py`: `rows_json` one-line type fix (see §7).
- daphne restarted after the edit (ASGI does not auto-reload; template cache also purged).

## 11. Running State

- daphne (ASGI, :8002) restarted and healthy; serving both pages with the new templates.
- Chorus: relaunch daphne with `bash start_trading.sh` or the setsid form after any future template edit (template cache).

## 12. Cleanup

- Temp QA user `qaqa` deleted (confirmed via shell).
- No commits made; `git status --short` preserves the pre-existing WIP list; only the two signal-log files plus the one view line touched in this task.

## 13. Screenshots

Captured (for the user's own review — not viewable in this AI session, which has no image input support):

- `accounts-signal-log-desktop.png` — /signal-log/ viewport.
- `accounts-signal-log-full.png` — /signal-log/ full page.

## 14. Caveats

- Screenshots could not be visually confirmed by the agent (no image input in this session); layout correctness was verified via accessibility snapshots, DOM geometry checks (no overflow), and contract-marker assertions. Human eyeball pass on the two PNGs is recommended.
- 13 pytest warnings are pre-existing and unrelated.
- `#sh-data` JSON is now a real array; if the backend ever adds another consumer expecting the old string form, it must be updated to the list form.

## 15. Files Touched This Session

- `marketdata/templates/marketdata/signal_history.html` (v2 completed in prior sessions; this session: QA + verification only)
- `marketdata/views.py` (one-line `rows_json` fix)
- `SIGNAL_LOG_UI_REDESIGN_2026-09-12.md` (this report)

## 16. Next-Session Notes

- Accept signs: the two redesigned templates are final; contract tests pin the data contract.
- If the human eyeball pass finds CSS polish issues, they are template-only edits → restart daphne after each change.
- No further code changes foreseen for this task.

## 17. Acceptance Checklist

- [x] Both pages redesigned to compact terminal look
- [x] T2 column present on accounts page; contract strings intact
- [x] Filter/search/sort/day-collapse/modal/index/strategy/reset all functional
- [x] No page-level horizontal overflow at 1440 / 768 / 375
- [x] 13 contract tests + 1371 full suite green; `manage.py check` clean
- [x] `rows_json` double-encode bug fixed
- [x] Temp QA user removed; no commits/staging

## 18. Final Verdict

`SIGNAL_LOG_UI_COMPLETE`

The signal-log UI redesign is finished, verified, and green. Next concrete step (if any): human visual pass on the two screenshots; otherwise the task is closed.