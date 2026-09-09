# TRADEASSIST PRO — COMPLETE RESPONSIVE UI/UX AUDIT

> **Date:** 2026-09-08
> **Scope:** Full frontend (`frontend/src/`)
> **Visual browser verification:** UNAVAILABLE — server not running at audit time. All findings are code-level analysis.

---

## 1. EXECUTIVE SUMMARY

TradeAssist Pro's React frontend has a solid desktop foundation with consistent dark-theme design system, well-structured component hierarchy, and appropriate use of React Query + Zustand state management. However, the application has **significant mobile and tablet responsiveness gaps** that would make it partially unusable on phones and problematic on tablets.

### Key Scores

| Viewport | Score |
|---|---|
| **Desktop (1280+)** | **8/10** |
| **Tablet (768–1024)** | **6/10** |
| **Mobile (375–430)** | **3/10** |
| **Accessibility** | **3/10** |

### Critical Summary

- **12 of 13 widgets** have **zero responsive breakpoint classes**
- **9 grids** use fixed `grid-cols-3` or `grid-cols-4` without responsive variants — they render 3-4 columns on a 375px phone
- The **NightPlanPage** uses `w-[65%]/w-[35%]` fixed split with no responsive fallback
- The **OptionChainTable** (7 columns) relies solely on `overflow-x-auto` with no visual scroll hint
- **No table** in the app converts to a card/list layout on mobile
- **Zero accessibility attributes** — no ARIA labels, no keyboard navigation, no focus states, no screen reader support
- The **MasterDecisionStrip** has `min-w-[190px]` forcing a minimum width that can overflow on narrow screens

---

## 2. COMPLETE PAGE/ROUTE INVENTORY

| # | Route | Page | Purpose | Main Component | Responsive Status | UI Risk |
|---|---|---|---|---|---|---|
| 1 | `/` | LandingPage | Public marketing page | LandingPage | Good (CSS media queries) | Low |
| 2 | `/app/signals` | Signals | Live CE/PE signals | Signals → SignalCard | Partial (some grids fixed) | **HIGH** |
| 3 | `/app/option-chain` | OptionChainPage | Live option chain | OptionChainPage → OptionChainTable | Poor (7-col table) | **HIGH** |
| 4 | `/app/safety` | Safety | Option buyer safety | Safety → SafetyRing | Partial (loading grid) | Medium |
| 5 | `/app/daily-setup` | DailySetup | Market trade setup | DailySetup | Partial (fixed grids) | **HIGH** |
| 6 | `/app/decision` | TradeDecision | Entry/SL/T1/T2 | TradeDecision | Partial | Medium |
| 7 | `/app/sniper` | SniperPage | Precision entry | SniperPage | Acceptable | Low |
| 8 | `/app/reversals` | ReversalsPage | OI reversal detection | ReversalsPage | Partial | Medium |
| 9 | `/app/backtest` | BacktestPage | Backtesting | BacktestPage | Poor (11-col table) | **HIGH** |
| 10 | `/app/night-plan` | NightPlanPage | Night holding plan | NightPlanPage | **BROKEN** on mobile | **CRITICAL** |
| 11 | `/app/patterns` | PatternAIPage | Pattern detection | PatternAIPage | Poor (9-col table) | **HIGH** |
| 12 | `/app/cockpit` | TradingCockpit | Widget dashboard | TradingCockpit | Partial (widget grid) | **HIGH** |
| 13 | `/app/terminal` | TradeTerminal | Live positions | TradeTerminal | Acceptable (cards) | Medium |
| 14 | `/app/historical` | HistoricalDataPage | Historical records | HistoricalDataPage | Poor (13-col table) | **HIGH** |

---

## 3. RESPONSIVE BREAKPOINT AUDIT

### Tailwind Breakpoints Used

| Breakpoint | Width | Usage Count | Where Defined |
|---|---|---|---|
| `sm:` | 640px | **0** | Never used |
| `md:` | 768px | ~45 uses | Tailwind default |
| `lg:` | 1024px | ~5 uses | Tailwind default |
| `xl:` | 1280px | 1 use | GlobalTopBar only |
| `2xl:` | 1536px | **0** | Never used |

### CSS Media Queries

| File | Breakpoints | Purpose |
|---|---|---|
| `index.css` | 900px, 620px | Landing page only |
| `App.css` | 1024px (×6 rules) | Unused Vite boilerplate |

### Breakpoint Strategy Problems

1. **`sm:` breakpoint completely unused.** The 640px–768px range (large phones, small tablets) has zero responsive adjustments.
2. **Only `md:` is actively used.** This creates a binary: desktop or nothing. No intermediate tablet adaptations.
3. **Widgets are entirely non-responsive.** 12 of 13 widgets have zero responsive breakpoint classes.
4. **Inconsistent patterns.** Some pages use `p-3 md:p-4`, one page uses only `p-4`. Some grids have responsive variants, others don't.

### Recommended Breakpoint Strategy

```
sm: 640px   — Large phones: stack 2-col grids to 1-col
md: 768px   — Tablets: show sidebar, enable 2-col layouts
lg: 1024px  — Small desktop: enable 3-col, wider nav
xl: 1280px  — Full desktop: 4-col widget grids
```

---

## 4. GLOBAL LAYOUT AUDIT

### App Shell Structure

```
<div className="flex h-screen w-screen overflow-hidden bg-[var(--bg)]">
  <Sidebar />           ← hidden md:flex (w-[252px])
  <div className="flex flex-col flex-1 min-w-0 overflow-hidden">
    <GlobalTopBar />    ← h-[68px] fixed height
    <Ticker />          ← h-9 (36px) fixed height
    <main>              ← flex-1 overflow-y-auto
      <Outlet />
    </main>
    <MobileNav />       ← md:hidden (bottom tab bar)
  </div>
</div>
```

### Layout Findings

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| L-1 | GlobalTopBar | Contains 7+ segments (brand, switcher, state, action, grade, risk, session) that don't wrap on narrow tablets | 768–1024 | **P1** |
| L-2 | GlobalTopBar | `h-[68px]` is tall for mobile — consumes ~7% of 932px viewport | Mobile | P2 |
| L-3 | Ticker | Fixed `h-9` with NIFTY/SENSEX buttons and VIX — no wrapping | 768 | P2 |
| L-4 | MobileNav | `grid-cols-6` with 6 links — only 6 of 14 pages accessible from mobile nav | Mobile | **P1** |
| L-5 | MobileNav | Links: OS, Terminal, Setup, Chain, Signals, Safety — missing Sniper, Reversals, Backtest, Night Plan, Patterns, Historical, Decision | Mobile | **P1** |
| L-6 | Sidebar | Hidden below `md:` — no drawer/overlay variant for tablets | Tablet | P1 |
| L-7 | main content | `overflow-y-auto` with `workspace-canvas` class — correct for scroll | All | OK |
| L-8 | Layout | `w-screen overflow-hidden` prevents body horizontal overflow at layout level | All | OK (but doesn't fix inner overflow) |

---

## 5. PAGE-BY-PAGE FINDINGS

### 5.1 Landing Page (`/`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| LP-1 | `.landing-hero` | `grid-template-columns: minmax(0, 1fr) minmax(480px, .95fr)` — hero visual has 480px min-width, will overflow on phones | <620px | P1 |
| LP-2 | `.landing-nav-links` | Hidden at 900px — good | All | OK |
| LP-3 | `.landing-feature-grid` | `repeat(3, 1fr)` at desktop, `repeat(2, 1fr)` at 900px, `1fr` at 620px — correct cascade | All | OK |
| LP-4 | `.landing-pricing` | `flex justify-between` with price card — correct | All | OK |
| LP-5 | Hero visual | Contains floating positioned elements (`.landing-float`) that may overlap at small widths | Tablet | P3 |

**Desktop: 9/10 | Tablet: 7/10 | Mobile: 6/10** (CSS media queries are present but hero min-width causes issues)

### 5.2 Signals Page (`/app/signals`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| SG-1 | `grid-cols-3` (line 33) | VIX/PCR/ATM metrics — 3 columns on all screens including 375px | Mobile | **P1** |
| SG-2 | `grid-cols-3` (line 94) | OI Walls / Max Pain — 2 cards in grid-cols-3 leaves empty cell | Mobile | P2 |
| SG-3 | `grid-cols-2` (line 102) | Grid not responsive — 2-col on 375px = ~170px per cell | Mobile | P2 |
| SG-4 | ProDeskRail | `grid-cols-2 md:grid-cols-4` — correct responsive | All | OK |
| SG-5 | Sticky CTA | `sticky bottom-3 md:hidden` — mobile-only live status badge, good | Mobile | OK |

**Desktop: 8/10 | Tablet: 7/10 | Mobile: 5/10**

### 5.3 Option Chain Page (`/app/option-chain`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| OC-1 | OptionChainTable | 7-column table (CE Price, CE OI, CE IV, STRIKE, PE IV, PE OI, PE Price) with `overflow-x-auto` but no visual scroll hint | Mobile | **P1** |
| OC-2 | OptionChainTable | No frozen/sticky STRIKE column — user loses context when scrolling | Mobile | **P1** |
| OC-3 | OptionChainTable | No card/list mobile alternative | Mobile | **P1** |
| OC-4 | Meta info | `flex gap-3 flex-wrap` for Spot/VIX/PCR/Expiry — wraps correctly | Mobile | OK |
| OC-5 | SignalCard | `lg:grid-cols-[1.1fr_.9fr]` — single column below lg, good | Tablet | OK |

**Desktop: 8/10 | Tablet: 7/10 | Mobile: 4/10**

### 5.4 Safety Page (`/app/safety`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| SF-1 | Loading grid | `grid-cols-3` (line 18) — 3 skeleton cards on 375px | Mobile | P2 |
| SF-2 | Main grid | `grid-cols-1 md:grid-cols-3` (line 22) — correct responsive | All | OK |
| SF-3 | Rules grid | `grid-cols-1 md:grid-cols-2` (line 42) — correct responsive | All | OK |
| SF-4 | Padding | Only `p-4` without `md:` variant | All | P3 |

**Desktop: 8/10 | Tablet: 8/10 | Mobile: 6/10**

### 5.5 Daily Setup Page (`/app/daily-setup`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| DS-1 | `grid-cols-3` (line 393) | RecentSignalsTable — 7 columns (Time, Side, Strike, Entry, SL, T1, Outcome) in fixed 3-col layout wrapping to very narrow cells | Mobile | **P1** |
| DS-2 | `grid-cols-2 md:grid-cols-4` (line 126) | DecisionHero entry/SL/T1/T2 — correct responsive | All | OK |
| DS-3 | `grid-cols-1 md:grid-cols-3` (line 47) | Market health cards — correct responsive | All | OK |
| DS-4 | `grid-cols-1 lg:grid-cols-3` (line 53) | Safety/Position/Recommendations — correct responsive | All | OK |
| DS-5 | SignalBreakdown | Divided list — works on all sizes | All | OK |

**Desktop: 9/10 | Tablet: 8/10 | Mobile: 6/10**

### 5.6 Trade Decision Page (`/app/decision`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| TD-1 | Entry grid | `grid-cols-2 md:grid-cols-4` — correct responsive | All | OK |
| TD-2 | Trade matrix | `grid-cols-2 md:grid-cols-3` — correct responsive | All | OK |
| TD-3 | Risk/Reward table | Full-width list — works on all sizes | All | OK |

**Desktop: 8/10 | Tablet: 8/10 | Mobile: 7/10**

### 5.7 Sniper Page (`/app/sniper`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| SP-1 | Entry grid | `grid-cols-1 md:grid-cols-2` — correct | All | OK |
| SP-2 | Placeholder card | Static, no issues | All | OK |

**Desktop: 7/10 | Tablet: 7/10 | Mobile: 7/10**

### 5.8 Reversals Page (`/app/reversals`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| RV-1 | CE/PE wall cards | `grid-cols-1 md:grid-cols-2` — correct | All | OK |
| RV-2 | Reference levels | `grid-cols-2 md:grid-cols-4` — correct | All | OK |
| RV-3 | Performance stats | `grid-cols-2 md:grid-cols-4` — correct | All | OK |
| RV-4 | Call vs Put panel | `grid-cols-1 md:grid-cols-2` — correct | All | OK |

**Desktop: 8/10 | Tablet: 8/10 | Mobile: 7/10**

### 5.9 Backtest Page (`/app/backtest`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| BT-1 | Trade table | 11 columns (Date, Dir, Conf, Entry, Exit, Spot Δ%, P&L%, VIX, PCR, Result, Src) with `overflow-x-auto` but no scroll hint or sticky column | Mobile | **P1** |
| BT-2 | Controls | Days selector + Run button in flex-wrap — adequate | Mobile | P2 |
| BT-3 | Stats grid | `grid-cols-2 md:grid-cols-4` — correct | All | OK |
| BT-4 | Equity bar chart | Fixed `h-14` — too small on mobile to be meaningful | Mobile | P3 |

**Desktop: 8/10 | Tablet: 7/10 | Mobile: 4/10**

### 5.10 Night Plan Page (`/app/night-plan`) ⚠️ CRITICAL

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| NP-1 | `fixed inset-0` | Entire page is a fixed full-screen overlay — overrides Layout entirely | All | **P0** |
| NP-2 | `w-[65%]` / `w-[35%]` | Signal card takes 65%, market snapshot takes 35% — fixed percentage, no responsive fallback | All | **P0** |
| NP-3 | `overflow-hidden` on main container | Prevents scrolling if content exceeds viewport | Mobile | **P0** |
| NP-4 | No mobile layout | On 375px phone: signal card = 244px wide, right panel = 131px — both unusable | Mobile | **P0** |
| NP-5 | `h-full flex flex-col` children | Signal card expects parent to provide full height | Mobile | P1 |

**Desktop: 7/10 | Tablet: 4/10 | Mobile: 1/10**

### 5.11 Pattern AI Page (`/app/patterns`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| PA-1 | Summary grid | `grid-cols-3 gap-3` (line 124) — 3 summary cards on all screens | Mobile | **P1** |
| PA-2 | Records table | 9 columns (Date, O, H, L, C, Pts, Trend, Patterns, Bias) with `overflow-x-auto` | Mobile | **P1** |
| PA-3 | Expanded row | `grid-cols-1 md:grid-cols-2` inside expanded — correct | All | OK |
| PA-4 | Controls | Interval + Limit + Scan + Refresh buttons — flex-wrap, adequate | Mobile | P2 |

**Desktop: 8/10 | Tablet: 7/10 | Mobile: 4/10**

### 5.12 Trading Cockpit (`/app/cockpit`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| CK-1 | Widget grid | `grid-cols-1 md:grid-cols-4` — correct at page level | All | OK |
| CK-2 | WidgetShell | Each widget uses `h-full flex flex-col` — inherits from grid | All | OK |
| CK-3 | PrimaryExecutionCard | Inside the grid — depends on widget grid columns | Tablet | P2 |
| CK-4 | Add Widget dropdown | `absolute right-0 top-full` — could clip on small viewports | Mobile | P2 |
| CK-5 | AutoAssistant (floating) | `w-80` (320px) chat panel on mobile — covers 85%+ of 375px viewport | Mobile | **P1** |

**Desktop: 8/10 | Tablet: 6/10 | Mobile: 5/10**

### 5.13 Trade Terminal (`/app/terminal`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| TT-1 | Position grid | `grid-cols-1 md:grid-cols-2` — correct | All | OK |
| TT-2 | PnLSummary | Full-width strip — works | All | OK |
| TT-3 | Header | Not sticky — scrolls away | Mobile | P2 |
| TT-4 | PositionCard | 4-col stat grid (`grid-cols-4 gap-px`) — tight on mobile | Mobile | P1 |

**Desktop: 8/10 | Tablet: 8/10 | Mobile: 6/10**

### 5.14 Historical Data Page (`/app/historical`)

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| HD-1 | Data table | **13 columns** (Date, Day, Open, High, Low, Close, Points, %, VIX, PCR, FII, DII, Trend) — `overflow-x-auto` but no scroll hint | Mobile | **P1** |
| HD-2 | No sticky header | Column headers scroll away — user loses context | Mobile | **P1** |
| HD-3 | No card layout alternative | Table-only representation | Mobile | P1 |
| HD-4 | Controls | 3 button groups (Index, Period, Trend) — flex-wrap, wraps on narrow screens | Mobile | P2 |
| HD-5 | Sortable headers | `onClick` on `<th>` — no keyboard support | All | P2 |

**Desktop: 8/10 | Tablet: 6/10 | Mobile: 3/10**

---

## 6. TRADING UI FINDINGS

### Critical Trading Data Visibility

| # | ID | Component | Problem | Screen | Risk |
|---|---|---|---|---|---|
| T-1 | GlobalTopBar | Action/Grade/Risk/Session segments | 5+ info segments in a flex row — on tablets 768px, segments compress/clip | Tablet | **P1** |
| T-2 | SignalCard | Entry/SL/T1/T2 grid | `grid-cols-3` hero metrics inside card — cramped on mobile | Mobile | **P1** |
| T-3 | PrimaryExecutionCard | 4-col execution levels (Entry, SL, T1, T2) | `grid-cols-4 gap-3` — each cell ~80px on 375px = unreadable | Mobile | **P0** |
| T-4 | PositionCard | Stats grid | `grid-cols-4 gap-px` — 4 stat boxes crammed | Mobile | P1 |
| T-5 | PnLSummary | Total P&L display | Large font, works fine | All | OK |
| T-6 | DataQualityBadge | LIVE/ESTIMATED/STALE indicator | Small badge — fine on all sizes | All | OK |
| T-7 | ThetaWarnBanner | Expiry warning | Full-width red banner — good on all sizes | All | OK |
| T-8 | MasterDecisionStrip | Sticky AI strip | `min-w-[190px]` — on phones <360px, this plus other items overflows | Mobile | **P1** |

### Trade Lifecycle Visibility

The `LifecycleTimeline` component in `SignalCard.tsx` renders 7 states (WATCHING → EXIT) in a `grid-cols-7` grid. On 375px phones, each cell is ~45px wide — the abbreviated state labels fit but are very tight. **Risk: P2.**

---

## 7. OPTION CHAIN FINDINGS

### OptionChainTable Structure

```
CE Price | CE OI | CE IV | STRIKE | PE IV | PE OI | PE Price
  col-1    col-2   col-3   col-4    col-5   col-6    col-7
```

| # | ID | Problem | Screen | Risk |
|---|---|---|---|---|
| OC-1 | Table layout | 7 columns with `overflow-x-auto` but no scroll indicator | Mobile | **P1** |
| OC-2 | STRIKE column | Not sticky — user loses center reference when scrolling left/right | Mobile | **P1** |
| OC-3 | OI values | Can be "2,34,567" (7+ chars) — tight in narrow columns | Mobile | P2 |
| OC-4 | ATM row | `bg-[#8B5CF6]/8` highlight — visible but no visual centering | Mobile | P3 |
| OC-5 | Wall markers | "ATM", "CE", "PE" labels at `text-[9px]` — readable | All | OK |
| OC-6 | Mobile alternative | No card/list view — must scroll horizontally | Mobile | **P1** |
| OC-7 | IV display | `row.ce_iv.toFixed(1) + '%'` — 5-6 chars, fits | All | OK |
| OC-8 | Greeks | CE/PE Theta available in data but NOT displayed in table | All | P3 |

### Option Chain Mobile Recommendation

On screens <768px, the option chain should either:
1. Show only STRIKE + CE Price + PE Price (3 columns) with OI/IV/Theta expandable on tap
2. Convert to a vertical card list per strike

---

## 8. TABLE FINDINGS

### Complete Table Inventory

| # | Page | Table | Columns | Scroll? | Mobile Strategy | Risk |
|---|---|---|---|---|---|---|
| 1 | OptionChainPage | OptionChainTable | 7 | `overflow-x-auto` | Horizontal scroll only | **P1** |
| 2 | BacktestPage | Trade log | 11 | `overflow-x-auto` | Horizontal scroll only | **P1** |
| 3 | PatternAIPage | Pattern records | 9 | `overflow-x-auto` | Horizontal scroll only | **P1** |
| 4 | HistoricalDataPage | Historical data | 13 | `overflow-x-auto` | Horizontal scroll only | **P1** |
| 5 | DailySetup | Recent signals | 7 | `overflow-x-auto` | Horizontal scroll only | **P1** |

### Table Analysis

**All 5 tables** in the application follow the same pattern:
- Wrapped in `<div className="overflow-x-auto">`
- No sticky header
- No sticky first column
- No scroll indicator (fade, arrow, or hint)
- No mobile card/list alternative
- No column hiding on narrow screens
- No column prioritization

**Total columns across all tables:** 47 unique column positions

### Recommended Table Strategy

| Table | Desktop | Tablet (<1024px) | Mobile (<768px) |
|---|---|---|---|
| OptionChainTable | Full 7-col | Freeze STRIKE column | 3-col: Strike + CE + PE, expandable |
| BacktestTrade | Full 11-col | Hide VIX/PCR/Source | Card per trade |
| PatternRecords | Full 9-col | Hide O/H/L/C | Card per record |
| HistoricalData | Full 13-col | Hide Day/VIX/PCR/FII/DII | Card per day |
| RecentSignals | Full 7-col | Hide Entry range | Compact list |

---

## 9. CHART FINDINGS

| # | Component | Type | Responsive? | Issue | Risk |
|---|---|---|---|---|---|
| 1 | SafetyRing | SVG circle | Yes (w-32 centered) | None | OK |
| 2 | AICmdCenter ring | SVG circle | Yes (w-20 centered) | None | OK |
| 3 | SmartMoneyFlow gauge | CSS gradient bar | Yes (flex-1) | None | OK |
| 4 | OptionFlowWidget heatmap | CSS flex bars | Yes (flex-1) | Labels at `w-12` | P3 |
| 5 | SmartMoneyFlow heatmap | CSS flex cells | Yes (flex-1) | 20 cells, very small on mobile | P3 |
| 6 | BacktestPage equity bar | CSS div bars | Partial | `h-14` too small on mobile | P3 |
| 7 | ReversalsPage wall position bar | CSS bar with indicator | Yes | Percentage-positioned | OK |
| 8 | NightPlanPage scenario bar | CSS flex segments | Yes | None | OK |
| 9 | HistoricalData bias bar | CSS flex segments | Yes | None | OK |

**No chart library charts** (lightweight-charts is installed but not used in any page component).

---

## 10. FORM FINDINGS

| # | Page/Component | Input Type | Touch Target | Issue | Risk |
|---|---|---|---|---|---|
| 1 | BacktestPage | Button group (days) | ~28px height | Adequate | P3 |
| 2 | PatternAIPage | Button groups (interval/limit) | ~28px height | Adequate | P3 |
| 3 | HistoricalDataPage | Button groups (index/period/filter) | ~28px height | Wraps on mobile, ml-auto misalignment | P3 |
| 4 | ReplayEngine | `<input type="range">` | Native touch | Works on all devices | OK |
| 5 | AutoAssistant | Text input | Standard | Panel width constrains input | P3 |
| 6 | GlobalTopBar | MarketSwitcher buttons | ~28px | Adequate | P3 |
| 7 | TradingCockpit | Add Widget dropdown | Hover-based, no touch | **Hidden on touch devices** | **P1** |

### Form Issues

1. **No actual forms** (login, signup, settings) exist in the React frontend — these are served by Django templates.
2. **Button touch targets** are generally 28-36px height — acceptable but below the 44px recommended minimum.
3. **Cockpit "Add Widget" dropdown** uses hover (`group-hover:opacity-100`) — invisible and unreachable on touch devices.

---

## 11. MODAL/DRAWER FINDINGS

| # | Component | Type | Desktop Width | Mobile Width | Issue | Risk |
|---|---|---|---|---|---|---|
| 1 | AutoAssistant panel | Fixed panel | `w-96` (384px) | `w-80` (320px) | Covers 85% of 375px screen | **P1** |
| 2 | NightPlanPage | Full-screen overlay | `fixed inset-0` | `fixed inset-0` | No close mechanism, overrides layout | **P0** |
| 3 | SignalCard details | `<details>` expandable | N/A | N/A | Native element, works on all | OK |
| 4 | PatternAIPage expanded row | Table row expand | N/A | N/A | `colSpan=9` — works | OK |

### AutoAssistant Issues

- FAB at `fixed bottom-20 right-4` — positioned above mobile nav (good intent)
- Panel at `fixed bottom-4 right-4` — with `max-h-[70vh]`, adapts to viewport
- `w-80` (320px) on mobile leaves only ~55px for content underneath — **nearly covers the screen**
- No swipe-to-close or backdrop tap-to-close

---

## 12. MOBILE FINDINGS

### Top 10 Mobile Issues

| # | Priority | Component | Problem |
|---|---|---|---|
| 1 | **P0** | NightPlanPage | Fixed 65/35 split layout, no responsive fallback |
| 2 | **P0** | PrimaryExecutionCard | `grid-cols-4` execution levels unreadable on 375px |
| 3 | **P1** | All tables (×5) | No mobile card alternative, no scroll hints, no sticky columns |
| 4 | **P1** | Signals page | `grid-cols-3` VIX/PCR/ATM on mobile |
| 5 | **P1** | MasterDecisionStrip | `min-w-[190px]` forces minimum width |
| 6 | **P1** | MobileNav | Only 6 of 14 pages accessible |
| 7 | **P1** | GlobalTopBar | 5+ info segments compress on tablet |
| 8 | **P1** | AutoAssistant | Chat panel covers 85% of mobile viewport |
| 9 | **P1** | Cockpit "Add Widget" | Hover-only dropdown, unreachable on touch |
| 10 | **P2** | Fonts | `text-[9px]` and `text-[10px]` throughout — below readable minimum |

### Mobile Navigation Gaps

Available via MobileNav (bottom bar):
- `/app/cockpit` — OS
- `/app/terminal` — Terminal
- `/app/daily-setup` — Setup
- `/app/option-chain` — Chain
- `/app/signals` — Signals
- `/app/safety` — Safety

**NOT accessible from mobile nav:**
- `/app/decision` — Trade Decision
- `/app/sniper` — Sniper Levels
- `/app/reversals` — Reversals
- `/app/patterns` — Pattern AI
- `/app/night-plan` — Night Plan
- `/app/historical` — Historical Data
- `/app/backtest` — Backtest

Users must type the URL manually to access 7 of 14 pages on mobile.

---

## 13. TABLET FINDINGS

### Tablet (768px–1024px) Issues

| # | Priority | Component | Problem |
|---|---|---|---|
| 1 | **P1** | GlobalTopBar | 7+ segments at 768px — cramped, possible overflow |
| 2 | **P1** | Sidebar | Hidden below `md:` (768px) — no drawer fallback |
| 3 | **P1** | NightPlanPage | 65/35 split = 488/272 on 768px — barely functional |
| 4 | **P1** | AutoAssistant | `w-80` panel on 768px tablet in portrait = 42% of screen |
| 5 | **P2** | Widget grid | `md:grid-cols-4` works but individual widgets stack poorly |
| 6 | **P2** | SignalCard | `lg:grid-cols` split only at lg (1024px) — single column at 768px |
| 7 | **P2** | Tables | 7-13 column tables at 768px — partially usable with horizontal scroll |

---

## 14. ACCESSIBILITY FINDINGS

| # | Priority | Category | Finding |
|---|---|---|---|
| A-1 | **P1** | Keyboard nav | Zero `tabIndex` attributes on interactive elements (buttons are OK, but table headers are not) |
| A-2 | **P1** | ARIA labels | Zero `aria-label`, `aria-labelledby`, or `aria-describedby` attributes in the entire codebase |
| A-3 | **P1** | Screen reader | No skip-to-content link, no landmark roles beyond semantic HTML |
| A-4 | **P1** | Focus management | No focus trap in AutoAssistant panel, no focus return on close |
| A-5 | **P1** | Color-only meaning | Direction indicators use only color (green/red) — no text or icon alternative in some places |
| A-6 | **P2** | Table sorting | Sortable `<th>` elements have no `role="button"`, `tabIndex`, or keyboard handlers |
| A-7 | **P2** | Form inputs | No `<label>` elements associated with any inputs |
| A-8 | **P2** | Live regions | Real-time data updates (LTP, P&L) have no `aria-live` announcements |
| A-9 | **P2** | Focus visibility | No custom focus styles — relies on browser defaults which may be invisible on dark backgrounds |
| A-10 | **P3** | Contrast | Some `text-[9px]` labels in `text-slate-500`/`text-slate-600` on dark backgrounds may fail WCAG AA |
| A-11 | **P3** | Motion | Animations (`live-pulse`, `ai-pulse`, `shimmer`) have no `prefers-reduced-motion` media query |

---

## 15. PERFORMANCE FINDINGS

| # | Priority | Component | Problem |
|---|---|---|---|
| P-1 | **P1** | useRealtime polling | 2-second polling on every page that uses `useRealtime()` — creates redundant HTTP requests when multiple components call it |
| P-2 | **P1** | WebSocket + polling | Both WebSocket push AND 2s polling run simultaneously — double the network requests |
| P-3 | **P1** | OptionChainTable | Renders all 21 strikes (ATM±10) as DOM rows — no virtualization, ~147 cells |
| P-4 | **P2** | HistoricalData table | 13-column table with potentially 100+ rows — no virtualization |
| P-5 | **P2** | PatternAI table | 9-column table with expandable rows — expanded state renders extra DOM |
| P-6 | **P2** | Widget rendering | 10+ widgets in TradingCockpit all render simultaneously, even off-screen |
| P-7 | **P2** | framer-motion | NightPlanPage uses `motion.div` — adds animation library overhead for a single page |
| P-8 | **P3** | React Query cache | Multiple pages query the same `['realtime', index]` key — this is correct (shared cache) |
| P-9 | **P3** | Zustand persist | Widget store and app store use `persist` middleware — localStorage reads on every load |

---

## 16. VISUAL CONSISTENCY FINDINGS

### Consistent Patterns (Good)

| Pattern | Implementation | Verdict |
|---|---|---|
| Card styling | `.card` and `.card-sm` classes with CSS variables | Consistent |
| Color system | CSS custom properties for all colors | Consistent |
| Typography | `text-label`, `text-metric`, `text-page-title` classes | Consistent |
| Button style | `rounded-lg bg-[#8B5CF6] text-white text-[11px] font-bold` | Consistent |
| Badge style | `px-2.5 py-1 rounded-full text-[11px] font-bold border` | Consistent |
| Page padding | `p-3 md:p-4 max-w-*xl mx-auto` | Consistent (except Safety) |
| Border radius | `rounded-lg` / `rounded-xl` / `rounded-2xl` | Consistent hierarchy |
| Dark theme | CSS variables with light theme support | Good |

### Inconsistencies

| # | Category | Issue |
|---|---|---|
| V-1 | Page container width | 4 different max-widths used: `max-w-4xl`, `max-w-5xl`, `max-w-6xl`, `max-w-7xl` — no apparent logic for which page gets which |
| V-2 | Card backgrounds | Some use `card` class, some use `bg-[var(--bg-panel)]`, some use inline styles |
| V-3 | Border opacity | Some use `border-white/5`, some `border-white/[0.07]`, some `border-white/10`, some `border-white/[0.06]` |
| V-4 | Font sizes | `text-[9px]` through `text-[12px]` used interchangeably for labels |
| V-5 | Status colors | Green is both `#00C896` and `#22C55E` and `#22c55e` across files |
| V-6 | Safety page | Only page without `md:` padding variant |
| V-7 | NightPlanPage | Uses different styling system (`bg-[#0F172A]`, `border-[#1E293B]`) than the rest of the app |

---

## 17. HORIZONTAL OVERFLOW RISKS

| # | Component | Cause | Likelihood | Risk |
|---|---|---|---|---|
| 1 | MasterDecisionStrip | `min-w-[190px]` + 6 StripMetric items | High on phones <360px | **P1** |
| 2 | GlobalTopBar | 7 segments in flex row | High on tablets 768px | **P1** |
| 3 | NightPlanPage | `w-[65%]` + `w-[35%]` in fixed split | Certain on mobile | **P0** |
| 4 | AutoAssistant | `w-80` (320px) fixed panel | Medium on phones <360px | P2 |
| 5 | ChartSyncWidget | 7+ chips in a flex row with no wrap/scroll | High on narrow widgets | P2 |
| 6 | OptionChainTable | 7-column table | All mobile/tablet | P1 (but has overflow-x-auto) |
| 7 | All wide tables | 9-13 columns | All mobile/tablet | P1 (but have overflow-x-auto) |

**Layout-level protection:** The outer Layout component uses `w-screen overflow-hidden`, which prevents body-level horizontal scrollbar. However, individual scrollable containers within `<main>` can still cause overflow within their scroll context.

---

## 18. LOADING/ERROR/EMPTY STATE FINDINGS

| # | Page | Loading | Empty | Error | Stale | Rating |
|---|---|---|---|---|---|---|
| 1 | Signals | ✅ Skeleton | ❌ No empty state | ✅ "Failed to load" | ⚠️ Shows "Cache warming" | 7/10 |
| 2 | OptionChain | ✅ "Loading chain…" | ⚠️ "Cache warming" | ✅ "Failed to load chain" | ⚠️ Same as empty | 6/10 |
| 3 | Safety | ✅ Skeleton grid | ✅ "Cache warming" | ✅ "Failed to load" | ⚠️ Same as empty | 7/10 |
| 4 | DailySetup | ✅ Skeleton | ✅ "Cache warming" | ❌ No explicit error | ⚠️ Same as empty | 6/10 |
| 5 | TradeDecision | ✅ "Cache warming…" | ✅ "Cache warming…" | ❌ No error state | ⚠️ Same as empty | 5/10 |
| 6 | Sniper | ✅ "Awaiting data" | ✅ "Awaiting data" | ❌ No error state | N/A | 4/10 |
| 7 | Reversals | ✅ Text loading | ✅ Empty state card | ⚠️ Error not explicit | ✅ Separate perf section | 6/10 |
| 8 | Backtest | ✅ Spinner + text | ✅ Empty state card | ⚠️ Error card (manual) | ✅ Shows results | 7/10 |
| 9 | NightPlan | ✅ Full skeleton | ✅ "No Active Signal" | ✅ Shows error text | N/A | 7/10 |
| 10 | Patterns | ✅ Text loading | ✅ Empty state | ⚠️ Scan failure text | N/A | 6/10 |
| 11 | Cockpit | ✅ Skeleton fallback | ⚠️ No empty state | ✅ WidgetShell error | N/A | 5/10 |
| 12 | Terminal | ✅ Spinner | ✅ "No Open Positions" | ✅ Error with icon | ✅ Stale indicator | 8/10 |
| 13 | Historical | ✅ Text loading | ⚠️ No empty state | ✅ Error message | N/A | 5/10 |

### Key Gaps

1. **No visual distinction between "CACHE WARMING" and "ERROR"** — both show similar text in similar styling
2. **No stale data indicator** on most pages — only `DataQualityBadge` on Signals page
3. **No auto-retry messaging** — when React Query retries, user sees nothing
4. **No "market closed" differentiation** — weekend/holiday shows same UI as "cache warming"

---

## 19. PRIORITIZED FIX LIST

### P0 — Blocks Usability / Trading Risk

| # | ID | Component | Problem | Fix |
|---|---|---|---|---|
| 1 | NP-1/2/3/4 | NightPlanPage | Fixed 65/35 split, `fixed inset-0`, no mobile layout | Rewrite to use responsive grid (`grid-cols-1 md:grid-cols-[65%_35%]`) and remove fixed positioning |
| 2 | T-3 | PrimaryExecutionCard | `grid-cols-4` execution levels | Change to `grid-cols-2 md:grid-cols-4` |

### P1 — Major Responsive/UI Defect

| # | ID | Component | Problem | Fix |
|---|---|---|---|---|
| 3 | SG-1 | Signals page | `grid-cols-3` VIX/PCR/ATM | Add `md:` → `grid-cols-3` |
| 4 | T-1 | GlobalTopBar | 7+ segments overflow on tablet | Wrap in `overflow-x-auto` or collapse to fewer segments at `lg:` |
| 5 | L-4/5 | MobileNav | Only 6 of 14 pages accessible | Add a "More" overflow menu or expand to 7-8 icons |
| 6 | OC-1/2/3 | OptionChainTable | 7-col table, no scroll hint, no sticky column | Add scroll indicator gradient, sticky STRIKE column |
| 7 | BT-1 | Backtest trade table | 11-col table, no scroll hint | Add scroll indicator, sticky Date+Dir columns |
| 8 | PA-1/2 | PatternAIPage | `grid-cols-3` summary + 9-col table | Add `md:` to summary grid, scroll hint to table |
| 9 | HD-1/2 | HistoricalData table | 13-col table, no sticky header | Add sticky `<thead>`, scroll hint, consider column hiding |
| 10 | CK-4 | Cockpit Add Widget | Hover-only dropdown | Add click/tap toggle for touch devices |
| 11 | A-1..A-4 | All components | Zero ARIA, zero keyboard nav | Add `aria-label` to buttons, `tabIndex` to sortable headers, focus management |
| 12 | P-3 | OptionChainTable | 147 DOM cells, no virtualization | Consider virtual scrolling for >20 strikes |
| 13 | DS-1 | DailySetup RecentSignals | 7-col table inside page | Add responsive column hiding or card view |
| 14 | TT-4 | PositionCard stats | `grid-cols-4 gap-px` | Change to `grid-cols-2 md:grid-cols-4` |
| 15 | T-8 | MasterDecisionStrip | `min-w-[190px]` | Remove min-width, use responsive collapse at `md:` |
| 16 | L-6 | Sidebar | No drawer/overlay for tablet | Add overlay sidebar at `md:768px` or below |
| 17 | AI-11 | All animations | No `prefers-reduced-motion` | Add media query to disable animations |

### P2 — Moderate Defect

| # | ID | Component | Problem | Fix |
|---|---|---|---|---|
| 18 | SG-2/3 | Signals page | Other non-responsive grids | Audit and add `md:` variants |
| 19 | SF-1 | Safety loading | `grid-cols-3` skeleton | Add `md:grid-cols-3` |
| 20 | PA-1 | PatternAI summary | `grid-cols-3` | Add `md:grid-cols-3` |
| 21 | SG-5 | Signals sticky CTA | `sticky bottom-3` only on mobile | Verify z-index layering |
| 22 | TT-3 | TradeTerminal header | Not sticky | Add `sticky top-0 z-10` |
| 23 | V-1..V-7 | Visual consistency | Inconsistent widths, borders, colors | Standardize |
| 24 | P-1/2 | Performance | Double data fetching (WS + polling) | Disable polling when WS connected |
| 25 | HD-5 | HistoricalData | Sort headers not keyboard accessible | Add `role="button"`, `tabIndex="0"`, `onKeyDown` |
| 26 | A-5 | Color-only meaning | Some indicators use only color | Add text labels or icons |
| 27 | A-8 | Live regions | Real-time updates not announced | Add `aria-live="polite"` to key metrics |

### P3 — Polish/Improvement

| # | ID | Component | Problem | Fix |
|---|---|---|---|---|
| 28 | A-10 | Low contrast text | `text-[9px] text-slate-600` | Increase to `text-slate-500` or larger size |
| 29 | L-2 | GlobalTopBar height | `h-[68px]` tall on mobile | Reduce to `h-12 md:h-[68px]` |
| 30 | V-2..V-5 | Style inconsistencies | Border opacity, color values vary | Create style guide constants |
| 31 | BT-4 | Backtest equity bar | `h-14` too small | Increase height or add alternative |
| 32 | OC-8 | OptionChain Greeks | Theta available but not shown | Add expandable row or detail view |

---

## 20. RECOMMENDED IMPLEMENTATION ORDER

### PHASE 1 — Critical Trading Usability (Week 1)

**Goal:** Fix P0 issues that block trading on mobile.

| File | Change |
|---|---|
| `pages/NightPlanPage.tsx` | Replace `fixed inset-0` + `w-[65%]/w-[35%]` with responsive grid layout. Remove full-screen overlay on mobile. |
| `components/trading/PrimaryExecutionCard.tsx:62` | Change `grid-cols-4` to `grid-cols-2 md:grid-cols-4` |
| `pages/Signals.tsx:33,94` | Change `grid-cols-3` to `grid-cols-1 sm:grid-cols-3` |
| `components/trading/MasterDecisionStrip.tsx:28` | Remove `min-w-[190px]`, add responsive collapse |

### PHASE 2 — Mobile/Tablet Structural Fixes (Week 2)

**Goal:** Fix P1 layout issues.

| File | Change |
|---|---|
| `components/layout/MobileNav.tsx` | Expand to 7 items or add "More" overflow |
| `components/layout/GlobalTopBar.tsx` | Add responsive segment collapse at `md:` |
| `components/layout/Sidebar.tsx` | Add overlay/drawer variant for tablet |
| `components/trading/PositionCard.tsx:132` | Change `grid-cols-4` to `grid-cols-2 md:grid-cols-4` |
| `pages/DailySetup.tsx:393` | RecentSignals — add responsive column hiding |
| `components/widgets/AutoAssistant.tsx` | Add backdrop tap-to-close, reduce panel width on mobile |

### PHASE 3 — Tables/Option Chain (Week 3)

**Goal:** Make data-dense tables usable on mobile.

| File | Change |
|---|---|
| `components/trading/OptionChainTable.tsx` | Add sticky STRIKE column, scroll indicator gradient, mobile 3-col view |
| `pages/BacktestPage.tsx` | Add scroll indicator, sticky first 2 columns |
| `pages/PatternAIPage.tsx` | Add scroll indicator, mobile card view option |
| `pages/HistoricalDataPage.tsx` | Add sticky `<thead>`, scroll indicator, column hiding at `md:` |
| All tables | Add `<div className="relative"><div className="absolute right-0 top-0 bottom-0 w-8 bg-gradient-to-l from-[var(--bg)] to-transparent pointer-events-none" />` scroll fade |

### PHASE 4 — Forms/Modals (Week 4)

**Goal:** Fix interactive element issues.

| File | Change |
|---|---|
| `components/widgets/index.ts` (Cockpit) | Add click toggle for Add Widget dropdown |
| `components/widgets/ChartSyncWidget.tsx` | Add `flex-wrap` or `overflow-x-auto` |
| All widget grids | Add `md:` responsive variants to `grid-cols-2` |

### PHASE 5 — Accessibility (Week 5)

**Goal:** Reach basic WCAG 2.1 AA compliance.

| File | Change |
|---|---|
| All pages | Add `aria-label` to interactive elements |
| `HistoricalDataPage.tsx`, all sortable tables | Add `role="button"`, `tabIndex`, keyboard handlers to `<th>` |
| `components/layout/Layout.tsx` | Add skip-to-content link |
| `index.css` | Add `@media (prefers-reduced-motion: reduce)` to disable animations |
| All real-time components | Add `aria-live="polite"` to key metrics |

### PHASE 6 — Performance (Week 6)

**Goal:** Reduce unnecessary re-renders and network requests.

| File | Change |
|---|---|
| `api/realtime.ts` | Disable 2s polling when WebSocket is connected |
| `components/trading/OptionChainTable.tsx` | Add React.memo to row component |
| `pages/HistoricalDataPage.tsx` | Consider virtualization for >50 rows |
| `pages/TradingCockpit.tsx` | Lazy-load off-screen widgets |

### PHASE 7 — Visual Polish (Week 7)

**Goal:** Standardize visual inconsistencies.

| File | Change |
|---|---|
| `index.css` | Define standardized border opacity tokens |
| All pages | Standardize max-width container sizes |
| `pages/NightPlanPage.tsx` | Migrate from inline styles to CSS variables |
| All `text-[9px] text-slate-600` | Increase to minimum `text-[10px] text-slate-500` |

---

## 21. RESPONSIVE SCORECARD

| Page | Desktop /10 | Tablet /10 | Mobile /10 | Accessibility /10 | Overall /10 |
|---|---|---|---|---|---|
| LandingPage | 9 | 7 | 6 | 5 | 6.75 |
| Signals | 8 | 7 | 5 | 3 | 5.75 |
| OptionChainPage | 8 | 7 | 4 | 3 | 5.50 |
| Safety | 8 | 8 | 6 | 3 | 6.25 |
| DailySetup | 9 | 8 | 6 | 3 | 6.50 |
| TradeDecision | 8 | 8 | 7 | 3 | 6.50 |
| SniperPage | 7 | 7 | 7 | 3 | 6.00 |
| ReversalsPage | 8 | 8 | 7 | 3 | 6.50 |
| BacktestPage | 8 | 7 | 4 | 3 | 5.50 |
| **NightPlanPage** | **7** | **4** | **1** | **2** | **3.50** |
| PatternAIPage | 8 | 7 | 4 | 3 | 5.50 |
| TradingCockpit | 8 | 6 | 5 | 3 | 5.50 |
| TradeTerminal | 8 | 8 | 6 | 3 | 6.25 |
| HistoricalDataPage | 8 | 6 | 3 | 3 | 5.00 |

### Averages

| Viewport | Average Score |
|---|---|
| **Desktop** | **8.1/10** |
| **Tablet** | **6.9/10** |
| **Mobile** | **5.0/10** |
| **Accessibility** | **3.1/10** |
| **Overall** | **5.8/10** |

---

## 22. FILE REFERENCE INDEX

| File | Line(s) | Key Findings |
|---|---|---|
| `src/App.tsx` | — | Clean routing, no issues |
| `src/index.css` | 1-277 | CSS variables, landing page media queries, no app-level responsive CSS |
| `src/components/layout/Layout.tsx` | 1-16 | Correct flex layout, `overflow-hidden` on root |
| `src/components/layout/Sidebar.tsx` | 76 | `hidden md:flex w-[252px]` — no drawer fallback |
| `src/components/layout/MobileNav.tsx` | 15 | `md:hidden grid-cols-6` — only 6 of 14 pages |
| `src/components/layout/GlobalTopBar.tsx` | 56-140 | 7+ segments, `min-w-0`, no responsive collapse |
| `src/components/layout/Ticker.tsx` | 1-55 | `h-9` fixed, no overflow handling |
| `src/pages/Signals.tsx` | 33,94 | `grid-cols-3` without responsive |
| `src/pages/OptionChainPage.tsx` | 15 | Proper page wrapper |
| `src/pages/Safety.tsx` | 18 | Loading `grid-cols-3` without responsive |
| `src/pages/DailySetup.tsx` | 393,126 | Recent signals grid + entry grid |
| `src/pages/NightPlanPage.tsx` | 74,79,381-414 | **CRITICAL**: `fixed inset-0`, `w-[65%]/[35%]` |
| `src/pages/BacktestPage.tsx` | 173-190 | 11-col table |
| `src/pages/PatternAIPage.tsx` | 124,152 | 3-col summary + 9-col table |
| `src/pages/HistoricalDataPage.tsx` | 118,268 | 13-col table |
| `src/pages/TradingCockpit.tsx` | 64-83 | Widget grid + dropdown |
| `src/pages/TradeTerminal.tsx` | 38,63 | Clean responsive grid |
| `src/components/trading/SignalCard.tsx` | 62,108 | `grid-cols-3` inside card |
| `src/components/trading/OptionChainTable.tsx` | 15 | 7-col table, `overflow-x-auto` |
| `src/components/trading/PrimaryExecutionCard.tsx` | 62 | `grid-cols-4` execution levels |
| `src/components/trading/PositionCard.tsx` | 132 | `grid-cols-4` stats |
| `src/components/trading/MasterDecisionStrip.tsx` | 28,43,59 | `min-w-[190px]`, responsive strips |
| `src/components/trading/ProDeskRail.tsx` | 12 | `grid-cols-2 md:grid-cols-4` — correct |
| `src/components/widgets/WidgetGrid.tsx` | 15 | `grid-cols-1 md:grid-cols-4` — correct |
| `src/components/widgets/WidgetShell.tsx` | — | No responsive issues |
| `src/components/widgets/ChartSyncWidget.tsx` | — | Flex row overflow risk |
| `src/components/widgets/AutoAssistant.tsx` | 69,77 | `fixed` FAB + `w-80` panel |
| All other widgets | — | Zero responsive breakpoints |

---

*End of audit report.*
