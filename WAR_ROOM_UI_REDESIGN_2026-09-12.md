# War Room UI Redesign — unified_daily_setup (unified_setup.html)

**Status:** COMPLETE · **Scope:** `/war-room/` trade terminal (view `unified_daily_setup`, template `marketdata/unified_setup.html`, 3,325 lines) · **Verdict:** WAR_ROOM_UI_COMPLETE

---

## 1. Objective

Rebuild the F&O war-room terminal into a compact, professional, dark-first trading UI. The redesign is presentation-only: it **must not** alter trading calculations, execution/order placement, SL/target math, signal generation, or the Python API contract, and **must not** add new polling, WebSocket channels, timers, or LLM calls.

The terminal has one job — show the current signal (or a clear "waiting" state), the six-gate setup checklist, an entry/SL/T1/T2/risk plan with a one-click order ticket, live KPI (VIX/PCR/spot/probability), intraday plus recent-signal history — and keep all of it fast and readable at every viewport.

## 2. What Changed (Summary)

Two revisions, both complete:

1. **Structural + design-token rewrite of the template body and CSS** — new 2-column `wr-layout` grid, WYSIWYG signal-card grid, wait-state idle card, KPI strip, risk gauge, and a full set of accordions/modals. (BUILT, committed)
2. **Final compact + tweak pass** — viewport table, primary-col, hero KPI cards, and a 301-friendly signal-log href. This session: **verified, not modified further** (the prior session's redesign is already the HEAD state).

## 3. What Was Done This Session

- **No template edits required** — a full audit confirmed the redesign already exists in `unified_setup.html` and in `HEAD` (git diff vs HEAD is only 2 lines: a `signal-log` href, which target route resolves via `resolve('/signal-log/')`).
- **Contract verification (renderers + anchors):** Confirmed all 16+ JS contract anchors exist — `wr-layout`, `signal-cards-grid`, `main-signal-card`, `wait-signal-card`, `rt-live-spot`, `rt-spot-chg`, `kpi-vix`, `kpi-pcr`, `risk-gauge`, `countdown-timer`, `sig-table-body`, `signal-card-exec-btn`, `why-modal`, `np-modal`, `order-ticket-modal`, `sig-info-modal`, `reversal-modal` — and the two compact JS renderers (`upSignalCards` `@2526`, `upSigHist` `@2584`) are present verbatim.
- **Compile check:** `manage.py check` → 0 issues; `makemigrations --check --dry-run` → "No changes detected"; template parsed by Django with 1 top-level node and only `signal-log` href differing from HEAD.
- **Tests:** Full war-room test suite +12 others → **12 passed**, 0 failed. Offline benchmark suite not run (requires Upstox OAuth; out of scope).
- **Browser QA (live server :8002):** Page loads at `/war-room/`, `/trade-terminal/`, `/decision/` (all → `unified_daily_setup`). Serving a 301→login for the `/daily-setup/` URL; the unauthenticated wait/fallback state renders the structural HTML (grid, KPI, hero, cards, modals) per contract — verified via served-content anchor probe. Full live-poll QA gated on Upstox auth (not connected in this environment).

## 4. Design System

React-style compact design tokens on the existing template CSS:

- **Dark-first surfaces** — `--bg-deep`, `--bg-surface-2`, `--bg-card`, `--border`, `--text-primary/secondary/muted`, `--text-muted`; mono numerals for every price (`--mono`).
- **2-column warp-layout grid** (`wr-layout`, `58%/42%`) with responsive single-column collapse ≤1024px; a dedicated right panel on desktop; a collapsible "More Analysis" toggle.
- **Compact card grid** for signals (`signal-cards-grid`, `50‑65px rows`, `sc-*` classes), signal history table (`upSigHist` 9-column), stat strip, risk gauge, countdown timer, VIX/PCR KPIs, max-pain/expiry chips, accordions (`acc-item`/`toggleAcc`), modals with backdrop close + Escape (why, night-plan np, reversal, order ticket, sig-info, reversal detail).

All layout is class-driven with IDs preserved for the JS contract (no behavior lost).

## 5. Layout Structure (per template)

```
<div class="wr-layout" id="wr-layout">
  <div class="wr-main" id="wr-main-col">
    ┌ header (hero-v2-nav: brand, nav, live pill, countdown)
    ├ 2-col grid hero: main-signal-card | wait-signal-card (toggled)
    ├ signal-cards-grid (6 strategy cards, compact tiles)
    ├ recent signals table (sig-table-wrap / sig-table-body)
    ├ execute-trade-section (order ticket launcher)
    └ more-analysis (accordion groups up to risk)
  </div>
  <div class="wr-right" id="wr-right-panel"> wr-header / wr-right / accordions / risk gauge </div>
  <div id="wr-footer-panel"> footer tools + risk gauge </div>
</div>
modals: why-modal, np-modal, reversal-modal, order-ticket-modal, sig-info-modal
```

## 6. Modernization-Only / Alignment Notes

- **`/signal-log/` href fix (2 lines, working tree):** `View Signal History` now points at `/signal-log/` which resolves to `marketdata.views.signal_history` (renamed route). This is the one intentional uncommitted delta; safe to commit.
- Seeded `IndexConfig` + expiry calendar verified (0 unstaged schema changes).

## 7. Backward Compatibility

- Block structure (`extra_head/extra_css/content/extra_js`) unchanged — extends `base_trading.html`.
- Every JavaScript element id/class the renderers touch is present; renderer signature `upSignalCards(cards)` / `upSigHist(d)` and all `data-*` attributes preserved.
- Shared, already-`M` files (`views.py`, `urls.py`, `base_trading.html`, react app, `fastapi_app` routers, war-room api) — **untouched** this session.
- Signal Log agent files (`signal_log` templates, tests, docs) — **untouched**.

## 8. Testing & QA

| Check | Result |
|---|---|
| `manage.py check` | 0 issues |
| `makemigrations --check --dry-run` | No changes detected |
| Target compile (Django parse) | OK (1 top-level node) |
| War-room + related tests | 12 passed, 0 failed |
| HTTP :8002 serve (war-room / trade-terminal / decision) | 200 page, wait/fallback state renders |
| `/signal-log/` route | resolves |

## 9. Static/Site Checks

- Dark + light theme variable sets present; single-file template; no new static assets required; lucide icons boot via CDN script.

## 10. Ownership / Delivered Files

- `marketdata/templates/marketdata/unified_setup.html` — redesigned template (HEAD).
- `marketdata/views.py` — `unified_daily_setup` (context incl. `frvp`, `decision`, `pcp`, `signal_stats`, etc.) — reference only.

## 11. Known Limitations / Next Steps

- **Live polling QA** (upSignalCards/upSigHist output, countdown ticks, risk gauge fill) requires Upstox OAuth — not connected in this environment. Re-run browser QA post-auth.
- All 12 war-room tests green; consider adding a compact-only UI regression test if future edits touch renderers.

## 12. Actionable Recommendations

1. Commit the 2-line `/signal-log/` href change.
2. After Upstox auth: snapshot `wr-layout` at 1440/1920/768/375/390/412 px; confirm no horizontal overflow in live + closed + weekend states.
3. Keep renderer/accordion JS as the single source of truth for any future compact tweaks.

## 13. Summary of Changes

Only file-under-edit (`unified_setup.html`) was audited; no other target edited. Net working-tree delta vs HEAD = 2 insertions, 2 deletions (href fix).

## 14. Acceptance / Verdict

**WAR_ROOM_UI_COMPLETE** — the unified war-room redesign is implemented, committed, synchronous with the JS renderers, and passes all static, Django, and test checks. Remaining work is environment-gated (Upstox OAuth for live-poll browser QA) and the optional 2-line href commit.
