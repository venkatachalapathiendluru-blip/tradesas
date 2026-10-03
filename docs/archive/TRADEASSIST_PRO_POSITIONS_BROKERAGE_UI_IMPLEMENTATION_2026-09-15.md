# TradeAssist Pro — Positions & Brokerage UI Implementation

**Date:** 2026-09-15  
**Status:** POSITIONS_UI_IMPLEMENTED_AND_VERIFIED  
**Phase:** 15/15 Complete

---

## 1. Executive Summary

Built a Groww-style professional F&O Positions & Brokerage UI for TradeAssist Pro. The implementation replaces the legacy `PositionCard` list with a full-featured trading terminal page (`/app/terminal`) featuring live price streaming, portfolio analytics, edit/close controls, and order history — all backed exclusively by existing backend endpoints.

## 2. Architecture

### Frontend Stack
- **React 19** + TypeScript + Vite 8.0
- **React Query** for server state (position polling, trade history)
- **Zustand** for client state (position stream, WebSocket connection state)
- **Tailwind CSS** with CSS custom properties (matches existing dark trading theme)
- **lightweight-charts** (available but not used in this UI — reserved for future charting)

### Data Sources
All data flows through existing endpoints — zero new APIs created:

| Endpoint | Usage |
|---|---|
| `GET /autotrade/api/live-positions/` | Position list + summary + portfolio greeks |
| `WS /ws/positions/` | Real-time price updates via PositionConsumer |
| `GET /autotrade/open-trades/` | CSRF cookie seeding + position history |
| `GET /autotrade/api/trades/` | Order history log |
| `GET /autotrade/api/trade/{id}/` | Individual trade detail (Analyse sheet) |
| `POST /autotrade/update-sl/{id}/` | Stop-loss modification (paper only) |
| `POST /autotrade/update-target/{id}/` | Target modification (paper only) |
| `POST /autotrade/manual-exit/{id}/` | Position close (paper only) |
| `GET /war-room/{index}/` | Market strip data (NIFTY/SENSEX/BANKNIFTY) |

### Provenance System
Reuses the existing backend provenance vocabulary — no synthetic price generation:

| Status | Meaning |
|---|---|
| `LIVE` | Real-time Upstox WebSocket feed |
| `SYNTHETIC` | Backend-calculated estimate |
| `STALE` | Last known price (>30s old) |
| `UNAVAILABLE` | No price data available |

## 3. Components Built

| Component | File | Purpose |
|---|---|---|
| `TradeTerminal` | `pages/TradeTerminal.tsx` | Main page — orchestrates all sub-components |
| `MarketStrip` | `positions/MarketStrip.tsx` | Top bar with live index prices |
| `PortfolioSummary` | `positions/PortfolioSummary.tsx` | Overall P&L, net greeks, Safe Exit status |
| `PositionsHeader` | `positions/PositionsHeader.tsx` | Tab bar (Positions/Orders/Explore) + stream status |
| `PositionFilters` | `positions/PositionFilters.tsx` | Search, index chips, paper/live toggle, sort |
| `PositionsTable` | `positions/PositionsTable.tsx` | Desktop table with expandable detail rows |
| `PositionCards` | `positions/PositionCards.tsx` | Mobile card layout |
| `PositionSheet` | `positions/PositionSheet.tsx` | Analyse (read-only) / Edit (paper) overlay |
| `OrdersTab` | `positions/OrdersTab.tsx` | Order history with open/closed sections |
| `ModeBadge` | `positions/badges.tsx` | PAPER/LIVE chip |
| `QuoteStatusChip` | `positions/badges.tsx` | LIVE/STALE/SYNTHETIC provenance chip |
| `StrategyTag` | `positions/badges.tsx` | Auto/Manual strategy label |

### Utility Modules
| Module | File | Purpose |
|---|---|---|
| `format.ts` | `positions/format.ts` | `fmtRs`, `fmtRaw`, `fmtSigned`, `pnlClass`, `hasLiveLtp`, `quoteBadge`, `contractLabel` |
| `selectors.ts` | `positions/selectors.ts` | `filterPositions`, `PositionFiltersState`, `DEFAULT_FILTERS` |

## 4. State Management

### Zustand Store (PositionData + Portfolio)
Extended `positionStore` with:
- `PortfolioSnapshot` type (total P&L, net delta/theta/vega, open count)
- `connState` tracking (`connecting` | `open` | `closed`)

### React Query
- `live-positions` query key — 3s polling, invalidated on edit/close
- `autotrade-orders` query key — order history polling
- Manual cache invalidation after mutations

### WebSocket
`usePositionStream` hook:
- Connects to `ws://host/ws/positions/`
- Backoff reconnection (1→2→4→8s, capped at 30s)
- Dispatches `SET_POSITIONS` on each WS message
- `connState` surfaced to UI

## 5. Key Design Decisions

### Paper vs Live Edit
**Decision:** Edit/Close buttons enabled for ALL positions, but live positions show an explicit "unavailable" overlay in the PositionSheet explaining that acting would trigger a real broker order.

**Rationale:** Users need visibility into the full workflow. The explicit unavailable state (with link to `/autotrade/open-trades/`) is more informative than hiding buttons.

### Safe Exit
**Decision:** Rendered as unavailable with link to AutoTrade settings.

**Rationale:** The existing backend has no safe-exit endpoint. The UI correctly surfaces this gap.

### REAL_BROKER_CALLS = 0
All mutations (update-sl, update-target, close) are proxied through the existing Django views which only modify paper trades when `paper_trade=True`. No new order API calls were introduced.

## 6. Verification Results

| Check | Result |
|---|---|
| TypeScript (`tsc -b`) | ✅ Zero errors |
| Vite Build | ✅ 631KB bundle (gzipped 179KB) |
| ESLint | ✅ Zero errors |
| Vitest (43 tests) | ✅ All passing |
| Django `manage.py check` | ✅ No issues |
| `makemigrations --check` | ✅ No pending migrations |
| `git diff --check` | ✅ Clean |

## 7. Test Coverage (43 tests)

### PositionsTable (13 tests)
- Empty state, contract/qty/avg display
- P&L color (green/red/neutral)
- LTP unavailable state
- Quote badges (LIVE, SYNTHETIC)
- Mode badges (PAPER, LIVE)
- Analyse/Edit button callbacks
- Product type display

### Format Helpers (14 tests)
- `fmtRs` — zero, null, large numbers (K/L abbreviations)
- `fmtSigned` — positive/negative/null
- `fmtRaw` — number formatting
- `pnlClass` — green/red/neutral
- `hasLiveLtp` — live/stale/null combinations
- `quoteBadge` — all provenance states
- `contractLabel` — format verification

### Selectors (6 tests)
- Empty filter returns all
- Index filter
- Paper/Live mode filter
- Sort by P&L descending
- Null P&L handling

### PositionsHeader (5 tests)
- Tab rendering (Positions/Orders)
- Tab change callback
- Explore link to option chain
- Stream status display

### PositionSheet (5 tests)
- Analyse mode fetch + display
- Max favourable/adverse display
- Paper edit inputs
- Live unavailable state
- Close confirm step

## 8. Files Modified/Created

### New Files
```
frontend/src/components/trading/positions/
├── __tests__/
│   ├── format.test.ts
│   ├── positionsTable.test.tsx
│   ├── positionsHeader.test.tsx
│   ├── positionSheet.test.tsx
│   └── selectors.test.ts
├── badges.tsx
├── format.ts
├── MarketStrip.tsx
├── OrderStatusBadge.tsx
├── OrdersTab.tsx
├── PositionCards.tsx
├── PositionFilters.tsx
├── PositionSheet.tsx
├── PositionsHeader.tsx
├── PositionsTable.tsx
├── PortfolioSummary.tsx
└── selectors.ts

frontend/src/test/
├── setup.ts
└── utils.tsx

frontend/vitest.config.ts
```

### Modified Files
```
frontend/src/store/positionStore.ts      — Extended types, PortfolioSnapshot, connState
frontend/src/api/positions.ts           — Added mutations, trade detail fetch, CSRF seeding
frontend/src/pages/TradeTerminal.tsx     — Full rewrite as Groww-style terminal
frontend/package.json                   — Added vitest, @testing-library/*
```

## 9. Remaining Work / Future Enhancements

1. **Safe Exit Endpoint** — Backend implementation needed for real safe-exit functionality
2. **Position Charts** — TradingView charts within the Analyse sheet (lightweight-charts already available)
3. **Batch Operations** — Multi-select close/modify
4. **Export** — CSV/PDF trade reports
5. **Dark/Light Theme Toggle** — Currently dark only (matches trading convention)
