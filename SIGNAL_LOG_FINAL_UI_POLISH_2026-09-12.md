# Signal Log — Final UI Polish Report

**Date:** 2026-09-12
**Page:** `/signal-log/` (template `accounts/templates/accounts/signals.html`)
**Server:** Daphne `127.0.0.1:8002` · test env verified as superuser `venkat`

---

## 1. Current UI assessment

The Signal Log page was functionally complete but visually degraded in **light mode** only. The dark theme (default) was already correct. In light mode the page inherited several aggressive global rules from `marketdata/static/marketdata/css/design-system.css` that made the page look noisy and washed-out:

- **Glass / tinted panels** — `.table-wrap` was translucent glass (`rgba(255,255,255,.8)` + `backdrop-filter:blur(12px)`), cards and rows carried indigo tints (`#E8EEFF`/`--bg-sub`).
- **Decorative purple–blue gradients** on every table header (`.sl-table`, `.engine-summary table th`, `.demo-tbl th`) with white 10px text — loud and hard to read on a light page.
- **Washed-out secondary text** — `--muted` / `--muted-2` were `#8896B3` (low contrast on white).
- **Forced cell styling** from design-system (12.5px `#1E2A4A` cells) conflicted with the page's intended compact mono terminal density.
- **Faint row separators / borders** (`rgba(99,102,241,0.07)`) — table rows blurred together.
- **Light-blue `#60A5FA` accent** used for the "Open" counter in both a stat strip and mobile pills (poor contrast on white).

Layout, data, filtering, tab switching, sorting, and all three views (SIGNALS / DAILY PERFORMANCE / ENGINES) were already correct and were **not** altered.

## 2. What was already correct

- **Dark mode** end-to-end: body `#060A12`, cards `#101827`, header row `#0C1220` with `#64748B` 9px mono labels, `#F8FAFC` data text — verified by computed styles before any change.
- Page structure: global header → breadcrumbs → signal-log header → market-status strip → summary cards → filter bar → tabs → tab content (all 3 views render their own content correctly).
- All table columns render with real server-resolved values (`TIME`, `SIGNAL`, `ENGINE`, `ENTRY`, `SL`, `T1`, `T2`, `R:R`, `CONF`, `VIX`, `PCR`, `RESULT`, `P&L`, `#`).
- Summary stats, daily performance fit, and per-day grouping headers were correct.
- The browser performs no client-side computation (every value is the stored server record).

## 3. Light-mode improvements

All fixes were delivered as a scoped `[data-theme="light"]` override block appended to the page's existing `<style>` (the `extra_css` block, which loads after the design-system stylesheet). No design-system.css was touched.

- `--muted` / `--muted-2` → `#64748B` (readable but clearly secondary on white).
- Panels `.table-wrap`, `.dpf-w`, `.perf-bar`, `.sl-ix-chip`, `.demo-block`, `.engine-summary`, `.mob-card` → solid `#FFFFFF`, border `#E2E8F0`, subtle shadow, `backdrop-filter:none`, radius normalised to 10px.
- Summary cards: same dimensions/positions, only panel surface + border contrast changed (no reflow).
- Filter bar: white fields, `#CBD5E1` borders, `#0F172A` text, `#94A3B8` placeholders, focus = `#2563EB` ring; layout untouched.
- Tabs: neutral pill track (`#EEF1F6`), inactive text `#475569`, active pill `#2563EB`/white — active state is immediately obvious.
- Market-status strip closed states (`POST_MARKET`, `CLOSING_AUCTION`, `WEEKEND`, `HOLIDAY`) → neutral `#F8FAFC`/`#E2E8F0`.
- Daily-performance panel (`details.dayp-item`) → white with `#E2E8F0` border (was indigo tint); open-day header keeps a subtle blue wash `rgba(37,99,235,0.08)` as a highlight.
- Ghost/pagination buttons, table footer, legend bar, engine note, "Demo" block, detail modal — all neutralised (white/`#F8FAFC` surfaces, `#E2E8F0` borders).

## 4. Gradient reduction

The purple→violet→cyan header gradients (and their white text / `text-shadow`) were **removed** from every table header on the page:

- `.sl-table th` (SIGNALS)
- `.engine-summary table th` (ENGINES summary)
- `.demo-tbl th` (DEMO block)
- `.day-hdr` rows (already flat in dark; now flat in light too)

Verified computed: `background-image:none` on all three header classes in light mode; headers are now flat `#F8FAFC` with `#64748B` uppercase mono labels. The dark theme headers were already flat and are unchanged.

## 5. Typography

- Fonts unchanged: Inter (body) + JetBrains Mono (numbers/labels) — no new fonts, no `@import`.
- Tabular numerals preserved; numeric columns remain right-aligned (`R:R`, `CONF`, `VIX`, `PCR`, `P&L`, levels).
- Body/header/engine/demo cell sizes kept at the page's intended density: data cells 12px, engine/demo rows 10.5px, sno/index 10px, engine table headers 8.5px, signal table headers 9px. The design-system's forced 12.5px override was neutralised back to the page's values (the page previously lost this because the global `td` rule won).
- No row heights changed; no text re-sized to microscopic — smallest label remains 8.5px (unchanged from the original design, still legible as an uppercase mono micro-label, identical to dark mode).

## 6. Contrast

- Body `#F1F3F9` background (design-system light) with white panels gives clear figure/ground separation.
- Primary text `#0F172A` on white; secondary `#64748B`; all borders `#E2E8F0`/`#CBD5E1` (WCAG-clean structural contrast).
- Semantic colors strengthened on white: CE `#15803D`, PE `#B91C1C`, result "T2 Hit/T1 Hit" `#15803D`, "SL Hit" `#B91C1C`, expired/neutral slate.
- `#60A5FA` "Open" counter (stat strip + mobile pill) → readable `#2563EB`.
- Hover row wash `rgba(37,99,235,0.05)` and day-group separators `#EEF1F6` keep rows readable without color-only info (day pills, badges, and result text all remain text-labelled).

## 7. Signal table

- Columns and order unchanged (sno, time, signal CE/PE + strike, engine, entry range, SL, T1, T2, R:R, conf, VIX, PCR, result, P&L, details).
- Header: flat `#64748B` mono 9px labels, padding `8px 10px`, `#E2E8F0` bottom border.
- Rows: 12px body, `#EEF1F6` separators, hover wash, day-group header `#F8FAFC`.
- En dash/percent signs for unresolved values (`—`) preserved verbatim. Result badges (`SL Hit`, `T1 Hit`, `T2 Hit`, `Expired`) and `+%`/`-%` P&L colors verified.
- Legend bar and footer note text unchanged, now on `#F8FAFC`.

## 8. Daily Performance

- View structure, per-day `<details>` fit, tabular day-header rows, and draw-bar/wins column unchanged.
- Panels white with `#E2E8F0` borders; `.dp-bar`/`.wr-bar`/`.conf-pill` bars rendered on `#E8ECF1` tracks; `WIN RATE` / `Σ P&L` figures `#0F172A` with `.g`/`.r` semantic colors.
- Expand/collapse toggle buttons neutral grey with blue hover; "Open" (`dp-num.dp-o`) `#2563EB`.
- Verified 4 `dayp-item` blocks render with white surfaces and correct borders in light mode.

## 9. Engine Performance

- ENGINES view intact: engine chips (Scalp, Smart Money, Trend, Night Plan, Vol Profile, Harmonics), compact summary table, and demo block all render.
- Both `engine-summary` and `demo` headers: gradient removed, flat `#F8FAFC`, `#64748B` 8.5px labels, original compact padding (`4px 9px` / `5px 9px`).
- Engine rows 10.5px `#1E2A4A`; chips white/`#E2E8F0`/`#475569`.

## 10. Dark-mode verification

All `[data-theme="light"]` overrides are scoped — dark is unaffected (verified by computed-style audit after the changes):

- body `#060A12`, `.table-wrap`/`.perf-bar` `#101827`, `.sl-table th` `#0C1220`, `#64748B` 9px headers, `#F8FAFC` cells, active tab `#3B82F6`/white, wins `#22C55E`, losses `#EF4444`, day-header bg `#0C1220`, search text `#F8FAFC`.
- No dark-mode regression; no dark-mode CSS modified.

## 11. Light-mode verification

Computed-style audit at 1440×900 confirmed every target override:

- Panels white; glass/blur removed; header gradients `none`; muted `#64748B`.
- Cells 12px (data) / 10.5px (engine/demo) / 10px (sno) with `#1E2A4A`.
- Tabs active `#2563EB`/white, inactive `#475569`; filters white with `#CBD5E1` borders; day-group `#F8FAFC`.
- `.dayp-item` white (fix applied and verified after a Daphne template-cache restart, per CLAUDE.md).

## 12. Responsive verification

Playwright-driven audit across 1920, 1600, 1440, 1366, 1280, 1024, 768, 390, 375 CSS widths, in **both** dark and light themes:

- **No horizontal page overflow** (`scrollWidth === clientWidth`) at every width after layout settles.
- Filter bar, tab group, and content panels stay clamped within the viewport (fixed/off-canvas sidebar and decorative background canvas are `position:fixed` and do not create horizontal scroll).
- Signal table cells hold 12px; smallest label stays 8.5px in all tested widths (unchanged from the design).
- Mobile (390/375): 26 `.mob-card` rows render, white/`#E2E8F0` borders, fully clamped, overflow 0.

## 13. Functional preservation

- No backend/views/APIs/models/filters/pagination/sorting/calculations changed. `signals.html` is strictly a template file; the only edits are CSS declarations inside its existing `<style>` block.
- No new dependencies, fonts, icon libraries, polling, or client-side math introduced.
- No markup element moved, removed, or renamed; no `id`/`class` altered; wiring for tab switches, row-click modals, and day-group accordions untouched.

## 14. Tests

- `.venv/bin/python manage.py check` → **no issues (0 silenced)**.
- `.venv/bin/python manage.py makemigrations --check --dry-run` → **No changes detected** (no model/migration drift; none expected — template-only change).
- `.venv/bin/python pytest -q` → **1398 passed** in 223s (158 pre-existing warnings: naive-datetime + `signal_engine_v2` deprecation; unrelated to this change).

## 15. Files changed

| File | Change |
|---|---|
| `accounts/templates/accounts/signals.html` | Appended a scoped `[data-theme="light"]` CSS override block inside the existing `extra_css` `<style>` (light-mode polish + gradient removal). This is the **only** source file touched. |
| `SIGNAL_LOG_FINAL_UI_POLISH_2026-09-12.md` | This report. |

Support artifacts (not source changes): screenshots `sl-dark-1440-top.png`, `sl-dark-1440-signals-post.png`, `sl-light-1440-signals.png`, `sl-light-1440-daily.png`, `sl-light-1440-engines.png`, `sl-dark-1440-header-vis.png`, `sl-light-1440-header-vis.png` (repo root); Playwright snapshots under `.playwright-mcp/`.

## 16. Known limitations

- The site-wide header controls `.hdr-icon-btn` / `.mob-menu-btn` (in `base_trading.html`, styled in `design-system.css`) keep their indigo accent in light mode — this is shared chrome across the whole app and, per the file-ownership rule, was intentionally left out of scope.
- Pagination controls are not rendered on the current NIFTY 30-day view (single page), so the neutral `.pg-btn`/`.pg-btn.on` light styling was written but not visually re-measured — it mirrors the verified ghost-button treatment and is inert.
- The open-day summary highlight in Daily Performance (`rgba(37,99,235,.08)` from `--blue-bg`) is a deliberate, subtle blue accent, not a wash.
- Daphne template caching required a restart to serve the final `.dayp-item` fix (documented project behaviour — `fuser -k 8002/tcp` + relaunch).

## 17. Header visibility enhancement (same session, after verdict)

User asked to make the page header area more visible: breadcrumb, title row, market-status strip, and the summary card row (perf bar). Implemented as **base-rule** edits (CSS-var driven → consistent in both themes; no layout/density change) plus one light-mode accent preservation.

- **Breadcrumb** `.sl-crumbs`: 11px → **12px**, step links `font-weight:700`, current page (`strong`) now uses accent `--info` (#2563EB light / #3B82F6 dark) instead of plain text — the `NIFTY` trail end is visibly the current location.
- **Title row**: `.sl-title` 20px/800 → **22px/900**; `.sl-sub` (mono meta line `30D · 26 SIGNALS · SERVER RESOLVED`) 10px → **10.5px** and color `--muted-2`→`--muted` (stronger case); `.sl-idx` chip heavier (`font-weight:800`, padding 3px 10px).
- **Market-status strip** `.mkt-strip` (e.g. `MARKET CLOSED / Markets closed on weekends`): added a **4px left accent bar** per state — green `--success` for OPEN, blue `--info` for PRE_MARKET/OPENING_AUCTION, slate `--muted` for closed states; padding 7px 13px 7px 11px (net width unchanged); `.ms-status` 10→**11px** (and state-tinted: green/blue for live phases); `.ms-reason` 11→**12px**. Light-mode closed states keep the accent via `border-left-color:#94A3B8 !important` alongside the existing `#F8FAFC`/`#E2E8F0` panel.
- **Summary cards** `.perf-bar`: gap 16→**18px**, padding 9px 14px→**10px 16px**, `.pf-lbl` 8.5→**9.5px** and `--muted-2`→`--muted`, `.pf-val` 16→**17px**, win-rate bar/number 15→**16px**, bar height 5→**6px**. The 8 stat groups (Signals/Resolved/Wins/SL Hits/Expired/Open/Win rate/Σ P&L) keep their fit — two stats still share the Win-rate cell as before.

No markup changed — only CSS rule values. Verified by computed styles in both themes at 1440×900 and responsive sweep (requested widths 1440/1024/768/390/375): **0px horizontal overflow** in 10/10 runs, breadcrumb/title/strip/perf-bar all clamped inside the content column in both themes. Daphne restarted to clear template cache after edit. `manage.py check` clean, `makemigrations --check` no drift (section 14 re-verified). Full pytest (1398) not re-run — change is pure CSS, no Python touched.

---

## Final verdict

**SIGNAL_LOG_UI_POLISH_COMPLETE**