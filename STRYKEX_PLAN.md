# StrykeX Portfolio Module — Implementation Plan
**Project**: TradeAssist Pro → StrykeX-level portfolio/deployment UI
**Backup commit**: `f345e76` (restore point if needed)
**Resume point**: Read this file at the start of any new session.

---

## What We Observed in Screenshots

### Screenshot 1 & 3 — Dashboard Overview (07-33-19, 07-39-46)
- **Top index bar**: NIFTY, NIFTY MIDCAP 50, FIN NIFTY, INDIA VIX + AI market sentiment chip
- **Broker header (top-right)**: Logo, "Margin Available ₹14,31,606", "Token Exp", "Connected" green badge
- **Left card — Overall Profit/Loss**:
  - Gross P&L: ₹51,037.98 (17 transactions)
  - Running P&L (unrealized)
  - Capital Deployed: ₹97,36,000
  - Active Algos: 11
  - Live / Virtual toggle (bottom of card)
- **Right panel — Deployed Algos list**:
  - Strategy name + LIVE badge
  - Deploy date + multiplier
  - Status chip: "Live" / "Waiting for entry signal"
  - Filter chips: All | Active | Paused | Stopped
  - Per-row: Total P&L (till date) + Square Off (red) + Pause (yellow) + Stop (grey) buttons

### Screenshot 2 & 4 (07-38-04) — Dashboard Insights & Calendar
- **Insights** (bottom-left of dashboard):
  - Most Profitable Algo card: name + ₹P&L
  - Highest Win Rate algo card: name + win %
  - Cumulative P&L mini-chart (line)
  - Last 7 Trading Days bar chart (green/red)
- **P&L Calendar** (right side):
  - Daily / Monthly / Yearly tabs
  - Green cell = profit day, Red cell = loss day
  - Each cell shows ₹ amount
  - "Include Brokerage & Govt. Charges" toggle
  - Daily Portfolio Profit label

### Screenshot 4 (07-39-53) — Portfolio Page
- **Overview cards row**:
  - Overall Profit/Loss: ₹+51,037.98 | Live/Virtual toggle
  - Running P&L: ₹+51,037.98
  - Booked P&L/Loss: ₹0.00
  - Total Capital Deployed: ₹97,25,000.00
  - Active Strategies: 11
  - Open Positions: 17
  - Cumulative Profit/Loss: ₹+92,020.50 (since 14 Jan 2026, 50 Trades)
  - Top Performing Algo: name + ₹ + trade count
- **My Positions list** (below cards):
  - Master buttons: "Master Square Off" | "Pause All" | "Stop All" (top-right)
  - Filter tabs: Active | Paused | Stopped
  - Each strategy card:
    - Name | LIVE badge | Investment Multiplier: Nx
    - Today's P&L: +₹X,XXX.XX
    - Square Off | Pause | Stop buttons (per row)

### Screenshot 5 (07-40-15) — Strategy Detail Page
- **Breadcrumb**: Pre-Built Algos > Bull Block Burst Stock Futures
- **Header card**:
  - Strategy name + LIVE tag
  - Deployed Since: date | Investment Multiplier: 13x (editable)
  - Capital Deployed: ₹18,00,000.00
  - Profit & Loss: +₹18,717.47 (+6.04%)
  - After Brokerage: +₹80,829.81 (+9.86%)
  - Square Off | Pause | Stop buttons
- **Open Positions table**:
  - Columns: Lot | Instrument | Entry | Exit | LTP | Trade Status | Profit/Loss | Total P&L
  - Rows show: qty, symbol, entry price, exit (blank if open), live LTP, "Active" badge, unrealized P&L
  - Example rows: NYKAA 3125 @₹272.78, IOC 4875 @₹174.67, ADANIPORTS 475 @₹1,518.00
  - Per-row square-off icon button

### Screenshot 6 (07-41-41) — Active Position Detected Modal
- Modal title: "Active Position Detected"
- Warning: "This strategy cannot be stopped while a position is active. Please square off this position first."
- Shows Today's Position Details with strategy P&L
- Table of open positions inside modal
- Buttons: "Square Off Position" (red) | "Don't Stop" (grey)

### Screenshot 7 (07-42-26) — Live Performance Statistics
- **Section header**: "Live Performance Statistics" | "Include Brokerage & Govt. Charges" toggle
- **Date range tabs**: This Week | This Month | Custom (date picker)
- **Buttons**: View Backtest Results | Download Report
- **Stats grid**:
  - Gross P&L: +₹70,133.75
  - Gross Return: +4.38%
  - Win Rate: +41.03%
  - Avg. Mon. Return: +4.38%
  - No. Of Trades: 43
  - Average Winner: ₹X,XXX
  - Average Loser: ₹X,XXX
  - Biggest Win: +₹60,409.00
  - Biggest Loss: -₹28,531.25
  - Reward/Risk Ratio: 2.31x
  - Profit Factor: 1.47x
- **Cumulative P&L line chart** (green/red area chart)

### Screenshot 8 & 9 (07-42-54, 07-43-36) — Analytics Insights + Calendar + Transaction History
- **Analytics Insights**:
  - Most Profitable Trade: instrument name + ₹amount
  - Best Month: month name + Win Rate %
  - Cumulative P&L: mini chart
  - Last 7 Trading Days: bar chart
- **P&L Calendar** (right):
  - Monthly view: JAN-DEC grid
  - Each month cell = green/red with ₹ total
  - Daily drill-down possible
- **Transaction History table**:
  - Columns: Lot | Instrument | Entry (price+date) | Exit (price+date) | LTP | Trade Status | Profit/Loss | Cumulative Profit
  - "Include Brokerage & Govt Charges" toggle
  - Download Report + Refresh buttons
  - Pagination: "1-15 of 63 transactions"

### Screenshot 10 (07-43-42) — Position Details Modal (click strategy from dashboard)
- Small popup (not full page) shows when clicking strategy name
- Shows: Open tab | Closed tab
- Open tab: trade rows with LTP, unrealized P&L, ROI, date/time
- "Square Off Position" red button

### Screenshot 11 (07-43-58) — Broker Connection Header
- Top-right header bar:
  - Broker logo icon
  - Token Exp: "1st Mar 2026 | 6:30 AM"
  - Connected (green dot)
  - Margin Available: ₹14,31,606 (click to refresh)

### Screenshot 12 (07-44-19) — Portfolio My Positions (clearer)
- Same as screenshot 4 but shows Master Square Off | Pause All | Stop All buttons clearly
- Each strategy card has pill-style Square Off (red) | Pause (yellow) | Stop (grey) buttons
- Strategy cards show multiplier (3x, 5x, etc.)

---

## What TradeAssist Pro Already Has (DO NOT DUPLICATE)

| Existing Model | Location | Use for |
|---|---|---|
| `AutoTrade` | `autotrade/models.py` | Trade log (buy/sell orders) |
| `AutoTradeProfile` | `autotrade/models.py` | Per-user settings, paper_mode, enabled |
| `TradeSignal` | `accounts/models.py` | Signal source (CE/PE) |
| Upstox OAuth | `autotrade/views.py` | Broker connect |
| `execute_auto_trade` | `autotrade/tasks.py` | Order placement |
| `monitor_positions` | `autotrade/tasks.py` | SL/target monitoring |
| `eod_close_all` | `autotrade/tasks.py` | Force square-off 3:28 PM |

---

## New Models Needed

### 1. `StrategyDeployment` (autotrade/models.py — ADD)
```python
class StrategyDeployment(models.Model):
    STATE_CHOICES = [
        ('WAITING', 'Waiting for Entry Signal'),
        ('RUNNING', 'Live — Position Open'),
        ('PAUSED', 'Paused for Today'),
        ('STOPPED', 'Stopped'),
    ]
    user            = models.ForeignKey(User, on_delete=models.CASCADE)
    name            = models.CharField(max_length=100)          # "Bull Block Burst Stock Futures"
    strategy_type   = models.CharField(max_length=50)           # "CE_BUY", "PE_BUY", "STRADDLE", etc.
    index           = models.CharField(max_length=20)           # NIFTY / BANKNIFTY / SENSEX
    multiplier      = models.PositiveIntegerField(default=1)    # Investment multiplier (1x, 3x, 13x)
    capital_per_lot = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    state           = models.CharField(max_length=20, choices=STATE_CHOICES, default='WAITING')
    paper_mode      = models.BooleanField(default=True)         # Live vs Virtual
    deployed_at     = models.DateTimeField(auto_now_add=True)
    paused_at       = models.DateTimeField(null=True, blank=True)
    paused_until    = models.DateField(null=True, blank=True)   # auto-resume next trading day
    stopped_at      = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-deployed_at']
```

### 2. `DailyPnLSnapshot` (autotrade/models.py — ADD)
```python
class DailyPnLSnapshot(models.Model):
    """One row per user per date — stores pre-computed P&L for calendar/charts."""
    user            = models.ForeignKey(User, on_delete=models.CASCADE)
    date            = models.DateField()
    gross_pnl       = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    net_pnl         = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    brokerage       = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    taxes           = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    trades_count    = models.IntegerField(default=0)
    wins            = models.IntegerField(default=0)
    losses          = models.IntegerField(default=0)
    paper_mode      = models.BooleanField(default=False)

    class Meta:
        unique_together = [['user', 'date', 'paper_mode']]
        ordering = ['-date']
```

### Extend `AutoTrade` model — ADD fields:
```python
# Add to existing AutoTrade model:
deployment      = models.ForeignKey('StrategyDeployment', null=True, blank=True, on_delete=models.SET_NULL)
brokerage       = models.DecimalField(max_digits=10, decimal_places=2, default=20)  # ₹20 per order
taxes           = models.DecimalField(max_digits=10, decimal_places=2, default=0)
net_pnl         = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
```

### Extend `AutoTradeProfile` — ADD fields:
```python
# Add to existing AutoTradeProfile:
upstox_token_expiry = models.DateTimeField(null=True, blank=True)
margin_available    = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
margin_refreshed_at = models.DateTimeField(null=True, blank=True)
```

---

## New URL Endpoints

### Django URLs (autotrade/urls.py)
```
GET  /autotrade/portfolio/                    → portfolio_page (HTML)
GET  /autotrade/api/portfolio-summary/        → portfolio summary JSON
GET  /autotrade/api/deployments/              → list deployments JSON
POST /autotrade/api/deployments/<id>/pause/   → pause deployment
POST /autotrade/api/deployments/<id>/resume/  → resume deployment
POST /autotrade/api/deployments/<id>/stop/    → stop deployment
POST /autotrade/api/deployments/<id>/squareoff/ → square off strategy
POST /autotrade/api/squareoff-all/            → master square off
POST /autotrade/api/pause-all/               → pause all active
POST /autotrade/api/stop-all/                → stop all
GET  /autotrade/api/positions/<id>/           → position popup data
GET  /autotrade/api/strategy/<id>/analytics/ → performance stats
GET  /autotrade/api/strategy/<id>/transactions/ → transaction history
GET  /autotrade/api/pnl-calendar/            → P&L calendar data
GET  /autotrade/api/broker-status/           → margin + token status
POST /autotrade/api/broker-refresh-margin/   → refresh margin from Upstox
POST /autotrade/api/mode/                    → switch Live/Virtual
```

---

## Implementation Steps (in order)

### STEP 1 — Database: New Models + Migrations
**File**: `autotrade/models.py`
- Add `StrategyDeployment` model
- Add `DailyPnLSnapshot` model
- Add fields to `AutoTrade`: deployment FK, brokerage, taxes, net_pnl
- Add fields to `AutoTradeProfile`: token_expiry, margin_available, margin_refreshed_at
- Run: `python manage.py makemigrations autotrade && python manage.py migrate`

### STEP 2 — Strategy State Machine
**File**: `autotrade/tasks.py`, `autotrade/services/`
- Respect `StrategyDeployment.state` in `execute_auto_trade` — skip if PAUSED or STOPPED
- Auto-resume PAUSED deployments at midnight (add Celery beat task)
- Block Stop if open positions exist → return error with positions list
- When squaring off: call Upstox sell API for all open `AutoTrade` rows for that deployment

### STEP 3 — Portfolio Page (Django template)
**File**: `autotrade/templates/autotrade/portfolio.html`
- Overview cards: Overall P&L, Running P&L, Booked P&L, Capital Deployed, Active Strategies, Open Positions, Cumulative P&L, Top Algo
- Live/Virtual toggle (updates all cards via AJAX)
- Master Square Off / Pause All / Stop All buttons
- My Positions list: Active | Paused | Stopped tabs
- Each strategy card: name, multiplier, today's P&L, Square Off + Pause + Stop buttons

### STEP 4 — Position Popup Modal
- Click any strategy → AJAX fetch `/autotrade/api/positions/<id>/`
- Modal: Open tab (LTP, unrealized P&L, ROI) + Closed tab (today's closed)
- Square Off Position button inside modal
- Active Position Detected modal (blocks Stop if positions open)

### STEP 5 — Strategy Detail Page
**File**: `autotrade/templates/autotrade/strategy_detail.html`
- Header: name, deploy date, multiplier, capital deployed, gross P&L, net P&L, brokerage, %
- Square Off + Pause + Stop buttons (always visible)
- Open Positions table: Lot, Instrument, Entry, LTP, Trade Status, P&L, Total P&L
- Live Performance Statistics section (This Week / This Month / Custom)
- Stats grid: Gross Return, Win Rate, Avg Monthly Return, No. Trades, Avg Winner, Avg Loser, Biggest Win, Biggest Loss, RR Ratio, Profit Factor
- Cumulative P&L line chart (Chart.js or ApexCharts — already in project)
- Analytics Insights: Most Profitable Trade, Best Month
- Last 7 Trading Days bar chart
- P&L Calendar (monthly view)
- Transaction History table with pagination + download

### STEP 6 — P&L Calendar API
**File**: `autotrade/api_views.py`
- Aggregate `AutoTrade` closed rows by date
- Return: `{date: "2026-02-03", gross_pnl: -60600, net_pnl: -61200, trades: 3}`
- Frontend renders daily/monthly/yearly grids

### STEP 7 — Performance Analytics Engine
**File**: `autotrade/analytics.py` (new)
- `compute_strategy_analytics(deployment_id, from_date, to_date, include_brokerage)`
- Returns dict: win_rate, profit_factor, avg_winner, avg_loser, biggest_win, biggest_loss, rr_ratio, gross_return, avg_monthly_return
- Cache result for 5 min (Redis) — do NOT recompute on every request

### STEP 8 — Broker Status Panel
**File**: `autotrade/api_views.py`
- `/autotrade/api/broker-status/` → returns token_expiry, connected, margin_available
- `/autotrade/api/broker-refresh-margin/` → calls Upstox funds API, updates `AutoTradeProfile.margin_available`
- Embed broker header into `base_autotrade.html`

### STEP 9 — Live/Virtual Mode Toggle
- Session flag `request.session['trading_mode'] = 'LIVE' | 'VIRTUAL'`
- All portfolio APIs filter by `paper_mode` matching current session mode
- Global banner when in VIRTUAL mode: "Virtual trading mode enabled — no real money"
- Toggle switch in portfolio header + dashboard

### STEP 10 — Dashboard Integration
- Add portfolio summary widget to existing `/autotrade/` dashboard
- Add P&L calendar widget
- Add "Deployed Algos" list with state chips

---

## UI Design Reference (from screenshots)

### Color Palette (match StrykeX dark theme → adapt to existing TradeAssist theme)
```css
--positive: #00c853;       /* green P&L */
--negative: #ef5350;       /* red P&L */
--live-badge: #4caf50;     /* LIVE green pill */
--waiting-badge: #ff9800;  /* WAITING orange pill */
--paused-badge: #ffc107;   /* PAUSED yellow */
--stopped-badge: #9e9e9e;  /* STOPPED grey */
--squareoff-btn: #ef5350;  /* red */
--pause-btn: #ffc107;      /* yellow/amber */
--stop-btn: #757575;       /* grey */
```

### Strategy Card Layout (portfolio list)
```
┌─────────────────────────────────────────────────────┐
│ [●LIVE] Bull Block Burst Stock Futures    Today's P&L │
│ Investment Multiplier: 3x                +₹24,717.47 │
│ Deployed: 24 Jan 2026 09:35              [SqOff][Pause][Stop] │
└─────────────────────────────────────────────────────┘
```

### Position Popup (click strategy row in dashboard)
```
┌─ Position Details ──────────────────── [×] ─┐
│ Bull Block Burst Stock Futures  +₹24,717.47  │
│ ┌─ Open ──────────┬─── Closed ─────────────┐ │
│ │ NYKAA 3125@272  │ LTP 271.60  -₹3,062    │ │
│ │ IOC   4875@174  │ LTP 175.75  +₹5,265    │ │
│ │ ADANI  475@1518 │ LTP 1585.40 +₹22,515   │ │
│ └────────────────────────────────────────────┘ │
│               [Square Off Position]            │
└────────────────────────────────────────────────┘
```

### Active Position Detected Modal (blocks Stop/Pause)
```
┌─ Active Position Detected ──────────────── [×] ─┐
│ ⚠ This strategy currently has open positions.    │
│ Square off all positions before stopping.        │
│ ┌─ Today's Position Details ───────────────────┐ │
│ │ [strategy name]         +₹24,717.47          │ │
│ │ [positions table]                             │ │
│ └───────────────────────────────────────────────┘ │
│  [Square Off Position]          [Don't Stop]      │
└───────────────────────────────────────────────────┘
```

---

## Brokerage Calculation

```python
# Per trade (standard Zerodha/Upstox rates)
BROKERAGE_PER_ORDER = 20          # ₹20 per order (both legs)
STT_RATE = 0.001                  # 0.1% on sell side (F&O)
EXCHANGE_TXN_CHARGE = 0.00053     # NSE rate
GST_ON_BROKERAGE = 0.18           # 18% on brokerage

def compute_brokerage(entry_price, qty, exit_price=None):
    brok = BROKERAGE_PER_ORDER * 2   # buy + sell
    turnover = entry_price * qty
    if exit_price:
        turnover += exit_price * qty
    stt = exit_price * qty * STT_RATE if exit_price else 0
    exchange = turnover * EXCHANGE_TXN_CHARGE
    gst = brok * GST_ON_BROKERAGE
    return round(brok + stt + exchange + gst, 2)
```

---

## Files to Create / Modify

| File | Action |
|---|---|
| `autotrade/models.py` | ADD StrategyDeployment, DailyPnLSnapshot; EXTEND AutoTrade, AutoTradeProfile |
| `autotrade/migrations/XXXX_portfolio.py` | NEW (auto-generated) |
| `autotrade/analytics.py` | NEW — performance calculations |
| `autotrade/api_views.py` | NEW — all JSON APIs |
| `autotrade/views.py` | ADD portfolio_page, strategy_detail views |
| `autotrade/urls.py` | ADD all new URL patterns |
| `autotrade/tasks.py` | MODIFY — respect deployment state; ADD auto-resume task, snapshot task |
| `autotrade/templates/autotrade/portfolio.html` | NEW |
| `autotrade/templates/autotrade/strategy_detail.html` | NEW |
| `autotrade/templates/autotrade/base_autotrade.html` | NEW (broker header + mode banner) |
| `trading_assistant/settings.py` | ADD new Celery beat tasks |

---

## Celery Beat Tasks to Add

```python
"portfolio-daily-snapshot": {
    "task": "autotrade.compute_daily_snapshot",
    "schedule": crontab(hour=15, minute=45, day_of_week="1-5"),
},
"auto-resume-paused-deployments": {
    "task": "autotrade.auto_resume_paused",
    "schedule": crontab(hour=9, minute=10, day_of_week="1-5"),
},
"refresh-broker-margin": {
    "task": "autotrade.refresh_margin",
    "schedule": crontab(minute="*/5", hour="9,10,11,12,13,14,15", day_of_week="1-5"),
},
```

---

## Session Resume Instructions

If this session ends, start a new session with:

> "Resume STRYKEX_PLAN.md implementation. Read /home/venkat/trade/trading_assistant/STRYKEX_PLAN.md and continue from the last completed step."

### Progress Tracker (update as steps complete)
- [x] STEP 1 — Models + Migrations (`StrategyDeployment`, `DailyPnLSnapshot`, brokerage/taxes on `AutoTrade`)
- [x] STEP 2 — Strategy State Machine (state gate in `execute_auto_trade`, `deployment_allows_trade` helper)
- [x] STEP 3 — Portfolio Page (HTML) — `autotrade/templates/autotrade/portfolio.html`
- [x] STEP 4 — Position Popup Modal / API Views — `autotrade/api_views.py` (16 endpoints)
- [x] STEP 5 — Strategy Detail Page — `autotrade/templates/autotrade/strategy_detail.html` + views
- [x] STEP 6 — P&L Calendar API — `analytics.get_pnl_calendar` + `/api/pnl-calendar/` endpoint
- [x] STEP 7 — Performance Analytics Engine — `autotrade/analytics.py` (win rate, P&L chart, profit factor)
- [x] STEP 8 — Broker Status / Celery tasks — `auto_resume_paused`, `daily_pnl_snapshot`, `refresh_live_margins`
- [x] STEP 9 — Live/Virtual Mode Toggle — session-based, `api/mode/` endpoint, portfolio page mode pill
- [x] STEP 10 — Dashboard Integration — Portfolio button in autotrade dashboard header

**ALL STEPS COMPLETE — commit eb99776**

---

## Key Existing URLs (do not break these)

| URL | Keep Working |
|---|---|
| `/autotrade/` | Existing autotrade dashboard |
| `/autotrade/settings/` | AutoTrade config |
| `/autotrade/upstox/connect/` | Upstox OAuth |
| `/marketdata/daily-setup/` | Main signal page |
| `/option_chain/` | Live option chain |

---
*Last updated: 2026-06-14 — Pre-implementation. Backup commit: f345e76*
