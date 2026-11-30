# Signal Log — Engines Finalization

**Date:** 2026-09-12 · **Build:** TradeAssist Pro · **Verdict:** `SIGNAL_LOG_ENGINES_COMPLETE`

---

## 1. Problem found

The **Engines pane was effectively empty**. Clicking `[SIGNALS] [DAILY PERFORMANCE]
[ENGINES]` showed only the header **ENGINE PERFORMANCE** with a blank body — a
regression/unfinished UI state even though the server was already sending authoritative
per-engine statistics.

Additionally the **Daily Performance** expanded day left visible empty vertical space
after the last signal row, and the `W / L / E / O` abbreviations were not discoverable
to new users.

## 2. Root cause

The engine table lived inside a *collapsed-by-default* `<details class="engine-summary">`.
The pane's only visible content was the disclosure bar (`▦ ENGINE PERFORMANCE`, uppercased
by CSS); the `<tbody>` was rendered but hidden until the user discovered and clicked the
disclosure. `view=engines` opened the pane, not the table.

Daily Performance: `.dayp-rows` carried a 9px **bottom padding** with no top border on the
header row, so an expanded day's container stretched a fixed amount past its last row, and
each signal row carried `5px` vertical padding — airy and not "content-sized".

`W / L / E / O` labels existed only as single letters on the desktop column header and on
the per-day summaries, with no tooltip/label text.

## 3. Changes made

1. **Engines pane** (`accounts/templates/accounts/signals.html`): the `<details>` is now
   `open` by default — the performance table is the pane body, immediately visible.
   Header bar now carries a period subtitle (`NIFTY · 30D`) and, when filters are active,
   a `FILTERED` chip. Table restructured to the preferred columns
   `Engine | Signals | Wins | SL | Expired | Open | Win rate | Avg P&L`.
2. **All engines represented**: the server now scaffolds the full canonical engine list
   (Trend, Scalp, Vol Profile, Smart Money, Night Plan, Harmonics) plus any extra strategy
   found in data, so engines **with zero signals** still appear. Zero-signal rows show
   `0` for every count and `—` for the statistics that are undefined (win rate, avg P&L);
   they are visually de-emphasized (`.eng-zero`).
3. **Zero/undefined semantics** (server-exposed flags, no client math): `0` where the
   contract uses zero (counts), `—` for undefined win rate (`decided == 0`) and avg P&L
   (`has_pnl` false). Winning/SL/avg cells are colored with the existing
   `eng-num g`/`eng-num r` tokens (red declared before green — preserving the prior
   CSS-ordering fix); zero cells use a muted `.eng-num.n`.
4. **Caption** under the table states the provenance and formulas:
   "Figures derive exclusively from stored signal values in the selected window…".
5. **Daily density**: `.dayp-rows` bottom padding `9px → 0`; signal rows `5px → 3px`
   vertical padding; header row separated with a bottom border. Expanded containers now
   end exactly at the last row (measured trailing gap: **0px**, rows **31px** each, was
   35px).
6. **W/L/E/O clarity**: desktop column header now reads `Wins / SL / Exp / Open`; every
   per-day summary keeps compact `W L E O` but gains `title` tooltips and `aria-label`s
   (`Wins`, `Stop-loss hits`, `Expired`, `Open / pending`); win-rate tooltip states its
   formula.

## 4. Data source used for engine statistics

Server-only, pre-existing: the `strategy_stats` block already computed in
`accounts/views.py::signals_page` over the **filtered trading-day rows** (`trading_rows`).
No new calculations or business rules were added; all values (counts, `win_rate`, `avg_pnl`,
`active`, `decided`, `has_pnl`) come from stored `TradeSignal` fields (`outcome`,
`pnl_pct`, `strategy_source`), using the app's established formula
win rate = wins ÷ (wins + SL hits + expired) and avg P&L = mean of stored per-signal
`pnl_pct` (missing/None skipped). `get_engine_weight` is reused only for the name tooltip.

Verified live (30d NIFTY, no filter): `Smart Money 22 / 4 / 1 / 17 / 0 / 18% / 14.9%`,
`Scalp 4 / 2 / 1 / 1 / 0 / 50% / 7.9%`, and 4 zero-signal engines (`0 … 0 — —`).
Engine signal total (22 + 4 = **26**) exactly matches the performance bar 'Signals'
figure, proving the same trading-day population feeds both.

## 5. Filter behavior

`strategy_stats` is computed from `trading_rows`, which is already the result of the
existing filters (index, result, side, engine, window, search) — the pane inherits the
same filter semantics as the Signal Log; nothing new was invented.

- The pane header shows the active scope (`NIFTY · 30D` etc.); when any filter is active a
  `FILTERED` chip appears in the pane header (plus the existing global FILTERED note).
- Verified: `engine=SCALP` → only Scalp has non-zero data, others `0/—`, chip shown;
  `window=7&result=win` → Smart Money `4 wins / 100% / 52.9%`, Scalp `2 / 100% / 22.3%`,
  others `0/—`, subtitle `NIFTY · 7D`.

## 6. Daily Performance density fix

CSS-only (`.dayp-rows`, `.dayp-row`, `.dayp-row-h`) — grouping, W/L/E/O counts, win-rate
and day-P&L formulas, ordering, and stored values all untouched. Measured before/after:
trailing gap `9px → 0px`; per-signal row `35px → 31px`. `details` now ends flush at the
last row ("shrinks naturally to its content").

## 7. Demo / id=931 verification

- Still present and untouched: `Sat 12 Sep '26 · 07:46 · CE 18000 · 76 – 80 · 57 · 110 ·
  T1 Hit · +10% · DEMO` rendered verbatim in `DEMO / NON-TRADING DAY DATA`.
- Excluded from the Engines pane: engine signal counts sum to 26 = trading-day rows;
  id=931 is the only weekend row in 30d (verified in DB) so it contributes nowhere.
- Also excluded from Daily Performance (4 trading days only) and the Signal Log stats,
  exactly as before.

## 8. Dark / light / mobile QA

- **Dark + light** both pass. Engine cells: dark `g`=rgb(34,197,94), `r`=rgb(239,68,68);
  light `g`=rgb(21,128,61), `r`=rgb(220,38,38), zero `n`=rgb(100,116,139). All tokens are
  from the existing design system; the prior successful light-theme `!important`
  overrides for `eng-num.r/.g` were preserved and a matching `.eng-num.n` override added.
- **Widths** (requested → actual innerWidth: 375→416, 768→853, 1024→1137, 1440→1600,
  plus true mobile 340→377 and the exact 768 boundary at 690→766): no horizontal page
  overflow anywhere. At mobile the 8-column engine table scrolls horizontally **inside**
  its `.table-wrap` (page stays stable), the daily pane collapses by default with first-day
  collapsed, and desktop (≥769 CSS px) keeps first day open — boundary behavior verified
  at innerWidth 766 (mobile) vs 900 (desktop).
- **Signals pane** unchanged functionally: 26 signal rows + 4 day-group headers (grouped
  default), tab `aria-selected` states correct, toolbar counts intact.

## 9. Tests and exact results

Run after all changes:

| Command | Result |
|---|---|
| `pytest tests/test_signal_log_contract.py -q` | **40 passed** |
| `python manage.py check` | System check identified no issues (0 silenced) |
| `python manage.py makemigrations --check --dry-run` | No changes detected |
| `pytest -q` (full suite, background) | **1398 passed** (158 warnings, 2:04) |
| `npx tsc -b` (frontend TypeScript) | exit 0 |

## 10. Files changed

- `accounts/templates/accounts/signals.html` — engines pane markup (open-by-default,
  8-column table, eng-sub/filtered chip/eng-note, zero/dash cells, name tooltips);
  CSS for `.eng-sub`, `.eng-zero`, `.eng-note`, `.eng-num.n` (+light override); daily
  density (.dayp-rows/.dayp-row/.dayp-row-h); W/L/E/O desktop labels + tooltips.
- `accounts/views.py` — `strategy_stats` now scaffolds the **full** canonical engine list
  from `_STRAT_LABELS` (plus any present extras), overlaid with the existing per-engine
  computation; adds `decided` and `has_pnl` flags; stable canonical sort.
- No new models, no migrations, no trading-logic changes.

## 11. Git status

No Git operations performed (per instructions). Working tree contains only the two files
above plus this report.

## 12. Known limitations

- Zero-signal engines are always listed; under an `engine` or `result` filter their
  `0/—` rows remain visible by design (accurate for the filtered set) and the FILTERED
  chip signals the reduced scope.
- The 8-column engine table scrolls horizontally on small phones (width ≈ ≤~640 CSS px);
  content remains readable and the page itself does not overflow.
- Avg P&L shows the stored mean without a `+` prefix, matching the prior total-P&L
  presentation style.
- `W / L / E / O` remain the compact per-day notation on mobile; discoverability is via
  tooltips/`aria-label` (desktop header already uses full words).

## 13. Final verdict

**`SIGNAL_LOG_ENGINES_COMPLETE`** — the Engines pane is no longer blank, shows all six
existing engines with authoritative stored values (zero-signal engines included per spec),
respects every active filter with an explicit FILTERED chip, the Daily Performance pane is
dense (trailing gap 0px), W/L/E/O labels are discoverable, dark/light/mobile QA pass with
no overflow, and the 40 signal-log contract tests pass unchanged. id=931 remains isolated
and verbatim. Work stopped after this report as instructed.