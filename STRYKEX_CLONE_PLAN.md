# StrykeX Clone — Full Implementation Plan
**Reference screenshots**: `/home/venkat/clone/` (41 screenshots captured 2026-06-14)
**Resume command**: `"Resume STRYKEX_CLONE_PLAN.md — read the file and implement the next pending step"`

---

## Current State (before this session's work)
- All 10 original StrykeX plan steps COMPLETE (commit `eb99776`, polished at `b2c823b`)
- Working tree has uncommitted UI polish on `portfolio.html` + `strategy_detail.html`
- Server runs at `http://127.0.0.1:8002`
- Existing autotrade URLs: `/autotrade/`, `/autotrade/portfolio/`, `/autotrade/strategy/<id>/`, `/autotrade/portfolio/deploy/`

---

## What the StrykeX Reference Shows (41 screenshots)

### Pages Observed:
| Screenshot | Page |
|---|---|
| 07-33-19 | Dashboard — main overview with deployed algos panel |
| 07-39-53 | Portfolio — overview cards + My Positions list |
| 07-40-15 | Strategy Detail — open positions table (full page, not modal) |
| 07-41-41 | Active Position Detected modal (blocks Stop) |
| 07-42-54 | Strategy Detail — Live Performance Statistics + P&L chart |
| 07-43-36 | Strategy Detail — Analytics Insights + P&L Calendar |
| 07-43-42 | Strategy Detail — Transaction History table |
| 07-43-58 | Strategy Detail — Transaction History (scrolled) |
| 08-07-31 | My Algos — deployed strategies cards |
| 08-07-43 | Portfolio — Order History table |
| 08-07-50 | Trade Detail modal popup |
| 08-08-18 | Pre-Built Algos — Overview/Marketplace |
| 08-08-47 | Pre-Built Algos — Individual Algos (top section) |
| 08-09-20 | Pre-Built Algos — Recommended tabs |
| 08-09-44 | Pre-Built Algos — Individual/Bundled/AlgoFolio tabs |
| 08-09-48 | Pre-Built Algos — Individual Algos (detail section) |
| 08-09-52 | Pre-Built Algos — Individual Algos (more cards) |
| 08-10-57 | Deploy Modal — multiplier + Live/Virtual |
| 08-11-31 | Algo Detail page — header + open positions |
| 08-12-25 | Algo Detail — Backtest Performance Statistics |
| 08-12-36 | Algo Detail — Analytics Insights + P&L Calendar |
| 08-12-46 | Algo Detail — Transaction Details table |
| 08-12-51 | Algo Detail — Cumulative P&L bar chart |
| 08-13-16 | Algo Detail — Restart Trades confirmation modal |
| 08-14-05 | Pre-Built Bundled Algos — listing |
| 08-14-07 | Nifty Options Bundle detail (bundled algo) |
| 08-14-18 | Algo Wise Allocation tab — donut chart + weights table |
| 08-14-33 | Bundled algo sub-tabs + P&L calendar |
| 08-14-36 | Bundled algo Transaction Details |
| 08-18-59 | Option Sniper algo detail |
| 08-19-07 | Option Sniper — Backtest Performance |
| 08-19-11 | Option Sniper — Algo Wise Allocation |
| 08-19-31 | Option Sniper — Transaction Details |
| 08-20-07 | Quant Sphere — Algo Wise Allocation (multi-component) |
| 08-20-24 | Dashboard (cleaner view) |
| 08-20-27 | Strategy Builder landing page |
| 08-21-16 | My Account page |
| 08-21-19 | Contact Us page |
| 08-21-21 | FAQ page |
| 08-22-14 | Dashboard bottom — Featured Algos + Learnings & Guides |
| 08-22-23 | (duplicate/similar) |

---

## Full Feature Breakdown

### 1. Dashboard (`/autotrade/`) — REDESIGN
**Left panel:**
- "Good Morning, [User]" header
- Overall Profit/Loss card (Live/Virtual toggle, gross P&L, running P&L, capital deployed, active algos)
- Insights: Most Profitable Algo card, Highest Win Rate Algo card
- Cumulative P&L mini line chart
- Last 7 Trading Days bar chart

**Right panel (Deployed Algos):**
- Filter tabs: All | Active | Paused | Stopped
- Per-algo row: name, LIVE/WAITING/PAUSED badge, strategy type, deploy date, multiplier, Today's P&L, Total P&L, Square Off button
- P&L Calendar (bottom right, daily/monthly/yearly tabs)

**Bottom:**
- Featured Algos row (3 cards)
- Learnings & Guides cards

### 2. Portfolio (`/autotrade/portfolio/`) — ADD ORDER HISTORY
Current portfolio is mostly done. Need to add:
- **Order History** table below My Positions
  - Columns: Tick (up/down arrow), Instrument, Strategy Name, Order Details (buy order ID, type, price), Segment, Status (Successful/Failed), Date, Time
  - Filter: All | Segments | Status
  - Download button
  - **Trade Detail modal** (click any row): shows full order detail including Order ID, type, product, contract, exchange, status, order details panel

### 3. Pre-Built Algos — Overview (`/autotrade/pre-built/`)
- Sub-nav breadcrumb: Pre-Built Algos > (page)
- **Featured Algos** section (3 highlighted cards):
  - Highest Win Rate: green badge, win rate %, "View Deployment" + "View Details" buttons
  - Most Deployed: blue badge, user count
  - Most Profitable: gold badge, net profit ₹
- **Top 3 Recommended Algos** (tabbed: Individual Algos | Bundled Algos | AlgoFolio)
  - Each card: name, provider, risk level chip, 1-2 tags, min investment, capital, 1Y Return, Max Drawdown, "Instant Deploy" + "View Details" buttons
- **Individual Algos** grid (filter chips at top)
- **Bundled Algos** section

### 4. Individual Algos (`/autotrade/pre-built/individual/`)
- Page banner (purple gradient): "Powerful Individual Algos — Optimise Your Trading with Multi-Strategy Precision"
- Filter tabs: All | Index Options Buying | Index Options Selling | Stock Options Buying | Stock Options Selling | Stock Futures | Index Futures | Equity Futures
- Filter chips row 2: All Segments | Capital | Direction | Clear All
- Algo cards grid (3-4 per row):
  - Name, provider, risk chip, direction tags
  - Win Rate %, R/R Ratio, 1Y Return, Max Drawdown
  - Min Investment, Net Profit (1Y)
  - "View Deployment" + "View Details" buttons

### 5. Bundled Algos (`/autotrade/pre-built/bundled/`)
- Same layout as Individual but shows bundled strategies
- Cards show: name, risk level, Min Investment, 1Y Return, Max Drawdown
- "Instant Deploy" + "View Details" buttons

### 6. Algo Detail (`/autotrade/pre-built/<slug>/`)
- **Header card**: name, tags (direction + category), provider, Minimum Investment, Risk badge
- **Stats row**: Win Rate, Profit Factor, R/R Ratio, DM Return, Max Drawdown
- **Period returns**: 6M Return, 1Y Return, 2Y Return, 3Y Return
- **Deployed User count**
- **Deploy Live** button (opens deploy modal) + **View Virtual Deployment** button
- **Market Conditions**: Market Type chip, Trade Frequency chip
- **Sub-tabs**: Algo Wise Allocation | Overview | [component names for bundles]
- **Algo Wise Allocation tab**: Donut chart (ApexCharts) + Constituent & Weights table
- **Overview tab** (selected by default):
  - **Backtest Performance Statistics** block:
    - Include Brokerage toggle
    - Period tabs: Today | This Week | This Month | Custom
    - Cumulative P&L area chart (ApexCharts, green/red)
    - Stats grid (2 cols): Net Return, Gross Return, Win Rate, Avg Monthly Return, No of Trades, Avg Win, Avg Loss, Biggest Win, Biggest Loss, R/R Ratio, Profit Factor
  - **Insights** block: Most Profitable Trade, Best Month, Cumulative P&L mini chart, Last 7 Trading Days bar chart
  - **P&L Calendar**: Monthly/Yearly tabs, calendar grid
  - **Transaction Details** table: Lot, Instrument, Entry, Exit, Profit, Cumulative Profit; "Download Report" + "Resort to Oldest" buttons
- **Sub-algo tabs** (for bundles): same backtest layout but filtered to that component algo
- **Bottom sticky bar**: algo name + minimum investment + Deploy Live / Deploy Virtual buttons

**Deploy Modal** (when clicking Deploy Live/Virtual):
- Title: "Deploy [Algo Name]"
- Minimum investment label (read-only)
- Investment Multiplier: stepper (1 default, +/- buttons, text field)
- Total Capital calculated (min_investment × multiplier)
- Order Type: Live / Virtual radio buttons
- Available Margin shown
- "Deploy [Live/Virtual]" button
- Disclaimer text
- Agreement checkbox

### 7. My Algos (`/autotrade/my-algos/`)
- Page heading "My Algos"
- Strategy cards (vertical list):
  - Left: Algo name + LIVE/WAITING/PAUSED state chip, provider, index tags, direction tags, Win Rate, R/R Ratio
  - Middle: Avg Profit, Avg Loss, Last 5 Trades (mini dots)
  - Right: Capital Deployed, Net Profit/Loss (with %), Last Updated date
  - Action buttons: Square Off, Pause, Stop (+ Restart Trades for stopped)
- **Restart Trades** modal: confirmation dialog (cancel / confirm)

### 8. Strategy Builder (`/autotrade/strategy-builder/`)
- "Continue with Strategy Builder 1.0" top banner button
- "The Next Generation Strategy Builder" section
- 4 "Coming Soon" cards:
  - Indicator & Price Action Based Builder
  - Option Selling Time Based Builder
  - Trading View Pine Based Builder
  - AI Based No Code Builder

### 9. My Account (`/autotrade/account/`)
- **Basic Details** section: First Name, Last Name, Personal Info section (edit icon per field)
- Mobile Number, Username, Email, Password fields (all with edit icon)
- **Broker Connection** section (Upstox connect/disconnect)
- **Plan Validity** (shows plan type + Active badge)
- **Appearance** (theme selector — dark/light)
- **Notifications**: Whatsapp Notifications toggle, SMS Alerts toggle, IVR Calls toggle
- Right panel: **Platform Tutorial** button + Watch detailed tutorial link

### 10. Contact Us (`/autotrade/contact/`)
- "Need Help?" heading
- **Get In Touch** card: Raise a ticket | Call Us | Start WhatsApp Chat buttons
- **Contact Information**: Email, Phone, Chat on WhatsApp

### 11. FAQ (`/autotrade/faq/`)
- "Frequently Asked Questions"
- Search box
- **Category tabs** (horizontal scrollable):
  - Account Setup & Token Validation
  - Deployed Algos & Strategy Status
  - Virtual Trading (Paper Trading)
  - Trader Controls & Risk Management
  - Algo Strategies & Robots
  - Strategy Builder & Code
- Q&A accordion (expand/collapse per question)

---

## Database Changes Needed

### New Model: `PreBuiltAlgo` (add to `autotrade/models.py`)
```python
class PreBuiltAlgo(models.Model):
    RISK_CHOICES = [('LOW','Low Risk'),('MEDIUM','Medium Risk'),('HIGH','High Risk')]
    CATEGORY_CHOICES = [
        ('INDEX_OPTIONS_BUY', 'Index Options Buying'),
        ('INDEX_OPTIONS_SELL', 'Index Options Selling'),
        ('STOCK_OPTIONS_BUY', 'Stock Options Buying'),
        ('STOCK_OPTIONS_SELL', 'Stock Options Selling'),
        ('INDEX_FUTURES', 'Index Futures'),
        ('STOCK_FUTURES', 'Stock Futures'),
        ('EQUITY', 'Equity Futures'),
    ]
    TYPE_CHOICES = [
        ('INDIVIDUAL', 'Individual Algo'),
        ('BUNDLED', 'Bundled Algos'),
        ('ALGOFOLIO', 'AlgoFolio'),
    ]
    
    name             = CharField(max_length=120)
    slug             = SlugField(unique=True)
    description      = TextField()
    provider         = CharField(max_length=100, default='TradeAssist Pro LLP')
    algo_type        = CharField(max_length=12, choices=TYPE_CHOICES, default='INDIVIDUAL')
    category         = CharField(max_length=25, choices=CATEGORY_CHOICES)
    risk_level       = CharField(max_length=8, choices=RISK_CHOICES, default='HIGH')
    min_investment   = DecimalField(max_digits=12, decimal_places=2, default=150000)
    
    is_multi_directional = BooleanField(default=False)
    is_bullish       = BooleanField(default=False)
    is_bearish       = BooleanField(default=False)
    is_neutral       = BooleanField(default=False)
    
    market_type      = CharField(max_length=50, blank=True)   # 'Trending Market', 'Sideways'
    trade_frequency  = CharField(max_length=20, blank=True)   # 'Low', 'Medium', 'High'
    
    # Pre-computed backtest stats
    win_rate         = DecimalField(max_digits=5, decimal_places=2, default=0)
    profit_factor    = DecimalField(max_digits=5, decimal_places=2, default=0)
    rr_ratio         = DecimalField(max_digits=5, decimal_places=2, default=0)
    max_drawdown     = DecimalField(max_digits=6, decimal_places=2, default=0)
    return_6m        = DecimalField(max_digits=8, decimal_places=2, default=0)
    return_1y        = DecimalField(max_digits=8, decimal_places=2, default=0)
    return_2y        = DecimalField(max_digits=8, decimal_places=2, default=0)
    return_3y        = DecimalField(max_digits=8, decimal_places=2, default=0)
    dm_return        = DecimalField(max_digits=8, decimal_places=2, default=0)
    
    deployed_users   = IntegerField(default=0)
    
    is_featured             = BooleanField(default=False)
    is_highest_win_rate     = BooleanField(default=False)
    is_most_deployed        = BooleanField(default=False)
    is_most_profitable      = BooleanField(default=False)
    is_recommended          = BooleanField(default=False)
    
    is_active        = BooleanField(default=True)
    sort_order       = IntegerField(default=0)
    created_at       = DateTimeField(auto_now_add=True)
```

### New Model: `AlgoComponent` (sub-algos for bundles)
```python
class AlgoComponent(models.Model):
    algo       = ForeignKey(PreBuiltAlgo, on_delete=CASCADE, related_name='components')
    sub_algo   = ForeignKey(PreBuiltAlgo, on_delete=SET_NULL, null=True, blank=True, related_name='parent_bundles')
    name       = CharField(max_length=120)   # used when sub_algo is None
    weight     = IntegerField(default=33)    # % weight in bundle
    sort_order = IntegerField(default=0)
```

### Extend `StrategyDeployment`:
```python
# Add this field:
algo = ForeignKey('PreBuiltAlgo', null=True, blank=True, on_delete=SET_NULL, related_name='user_deployments')
```

### Migration: `0005_prebuiltalgo_algocomponent_deployment_algo_fk.py`

---

## New URL Routes (add to `autotrade/urls.py`)

```python
# Pre-Built Algos
path("pre-built/",              views.prebuilt_overview,   name="prebuilt_overview"),
path("pre-built/individual/",   views.prebuilt_individual, name="prebuilt_individual"),
path("pre-built/bundled/",      views.prebuilt_bundled,    name="prebuilt_bundled"),
path("pre-built/<slug:slug>/",  views.prebuilt_detail,     name="prebuilt_detail"),

# Deploy via modal (POST)
path("pre-built/<slug:slug>/deploy/", views.prebuilt_deploy, name="prebuilt_deploy"),

# My Algos
path("my-algos/",               views.my_algos,            name="my_algos"),

# Strategy Builder
path("strategy-builder/",       views.strategy_builder,    name="strategy_builder"),

# Account
path("account/",                views.my_account,          name="my_account"),
path("account/update/",         views.account_update,      name="account_update"),

# Contact + FAQ
path("contact/",                views.contact_us,          name="contact_us"),
path("faq/",                    views.faq,                 name="faq"),

# Order History API
path("api/order-history/",      api_views.order_history,   name="api_order_history"),
path("api/trade-detail/<int:trade_id>/", api_views.trade_detail, name="api_trade_detail"),

# Restart Trades
path("api/deployments/<int:dep_id>/restart/", api_views.deployment_restart, name="api_dep_restart"),
```

---

## New Template Files to Create

```
autotrade/templates/autotrade/
├── base_autotrade.html          ← (optional) sub-base with trading mode card in sidebar
├── dashboard.html               ← REDESIGN (major)
├── portfolio.html               ← ADD order history section
├── strategy_detail.html         ← Already done
├── prebuilt_overview.html       ← NEW
├── prebuilt_individual.html     ← NEW
├── prebuilt_bundled.html        ← NEW (can share template with individual via flag)
├── prebuilt_detail.html         ← NEW (big template)
├── my_algos.html                ← NEW
├── strategy_builder.html        ← NEW
├── my_account.html              ← NEW
├── contact_us.html              ← NEW
└── faq.html                     ← NEW
```

---

## Sidebar Updates (in `base_trading.html`)

Add under the existing `AUTOMATE` section:
```html
<!-- After existing /autotrade/ link: -->

<!-- Portfolio link -->
<a href="/autotrade/portfolio/" class="nav-link {% if active_nav == 'portfolio' %}act{% endif %}">
  <div class="nico ni-blue"><i class="bi bi-pie-chart-fill"></i></div>
  <span>Portfolio</span>
</a>

<!-- Pre-Built Algos expandable -->
<div class="sb-section-hdr" style="cursor:pointer" onclick="togglePrebuilt()">
  <div class="sb-section-line purple"></div>
  <span>Pre-Built Algos</span>
  <i class="bi bi-chevron-down" id="prebuilt-chevron" style="margin-left:auto;font-size:9px"></i>
</div>
<div id="prebuilt-nav" style="display:none">
  <a href="/autotrade/pre-built/" class="nav-link {% if active_nav == 'prebuilt_overview' %}act{% endif %}" style="padding-left:22px">Overview</a>
  <a href="/autotrade/pre-built/individual/" class="nav-link {% if active_nav == 'prebuilt_individual' %}act{% endif %}" style="padding-left:22px">Individual Algos</a>
  <a href="/autotrade/pre-built/bundled/" class="nav-link {% if active_nav == 'prebuilt_bundled' %}act{% endif %}" style="padding-left:22px">Bundled Algos</a>
</div>

<!-- My Algos -->
<a href="/autotrade/my-algos/" class="nav-link {% if active_nav == 'my_algos' %}act{% endif %}">
  <div class="nico ni-green"><i class="bi bi-grid-1x2-fill"></i></div>
  <span>My Algos</span>
</a>

<!-- Strategy Builder -->
<a href="/autotrade/strategy-builder/" class="nav-link {% if active_nav == 'strategy_builder' %}act{% endif %}">
  <div class="nico ni-teal"><i class="bi bi-tools"></i></div>
  <span>Strategy Builder</span>
  <span class="nav-tag" style="background:rgba(6,182,212,.12);color:#22d3ee;border-color:rgba(6,182,212,.25)">SOON</span>
</a>

<!-- My Account, Contact, FAQ in bottom links -->
<a href="/autotrade/account/" class="nav-link {% if active_nav == 'my_account' %}act{% endif %}">
  <div class="nico ni-violet"><i class="bi bi-person-fill"></i></div>
  <span>My Account</span>
</a>
<a href="/autotrade/contact/" class="nav-link {% if active_nav == 'contact_us' %}act{% endif %}">
  <div class="nico ni-blue"><i class="bi bi-headset"></i></div>
  <span>Contact Us</span>
</a>
<a href="/autotrade/faq/" class="nav-link {% if active_nav == 'faq' %}act{% endif %}">
  <div class="nico ni-teal"><i class="bi bi-question-circle-fill"></i></div>
  <span>FAQ</span>
</a>
```

Also add **Trading Mode card** (bottom of sidebar):
```html
<div style="margin:10px;padding:12px;background:linear-gradient(135deg,rgba(59,130,246,.15),rgba(168,85,247,.1));border:1px solid rgba(59,130,246,.2);border-radius:10px">
  <div style="font-size:11px;font-weight:700;color:#e2e8f0;margin-bottom:4px">Trading Mode</div>
  <div style="font-size:9px;color:#6b7280;margin-bottom:8px">Practice risk-free or trade live</div>
  <div style="display:flex;gap:6px">
    <button onclick="setMode('LIVE')" style="flex:1;padding:4px 8px;border-radius:5px;font-size:10px;font-weight:700;border:none;cursor:pointer;background:rgba(239,68,68,.15);color:#f87171">↗ Live</button>
    <button onclick="setMode('VIRTUAL')" style="flex:1;padding:4px 8px;border-radius:5px;font-size:10px;font-weight:700;border:none;cursor:pointer;background:rgba(59,130,246,.15);color:#60a5fa">□ Virtual</button>
  </div>
</div>
```

---

## Seed Data (Sample PreBuiltAlgos to create)

### Individual Algos:
1. **Nifty Options Combo** — INDEX_OPTIONS_BUY, Multi Directional, HIGH risk, 100% win rate (demo), ₹1,50,000
2. **Nifty Bullish Options** — INDEX_OPTIONS_BUY, Bullish, HIGH risk, ₹1,50,000
3. **Nifty Bearish Options** — INDEX_OPTIONS_BUY, Bearish, MEDIUM risk, ₹1,50,000
4. **Bank Nifty Options Combo** — INDEX_OPTIONS_BUY, Multi Directional, HIGH risk, ₹2,00,000
5. **Call Credit Spread Bank Nifty** — INDEX_OPTIONS_SELL, MEDIUM risk, ₹1,50,000
6. **Bank Nifty Short Straddle 2.0** — INDEX_OPTIONS_SELL, Neutral, HIGH risk, ₹2,00,000
7. **Nifty Short Strangle** — INDEX_OPTIONS_SELL, Neutral, HIGH risk, ₹3,50,000
8. **Bull Block Burst Stock Futures** — STOCK_FUTURES, Bullish, HIGH risk, ₹5,00,000 ← IS MOST PROFITABLE
9. **Midcap Nifty Options Combo** — INDEX_OPTIONS_BUY, Multi Directional, HIGH risk, ₹1,50,000
10. **Bank Nifty Bullish Options** — INDEX_OPTIONS_BUY, Bullish, MEDIUM risk, ₹2,00,000
11. **Option Sniper** — INDEX_OPTIONS_BUY, Multi Directional, HIGH risk, ₹3,00,000

### Bundled Algos:
12. **Nifty Options Bundle** — BUNDLED, INDEX_OPTIONS_BUY, ₹1,50,000 ← IS HIGHEST WIN RATE (100%)
13. **Bank Nifty Short Straddle Bundle** — BUNDLED, INDEX_OPTIONS_SELL, ₹3,00,000
14. **Midcap Nifty Options Bundle** — BUNDLED, INDEX_OPTIONS_BUY, ₹1,50,000
15. **Bank Nifty Futures Bundle** — BUNDLED, INDEX_FUTURES, ₹5,00,000 ← IS MOST DEPLOYED (10 users)
16. **Short Straddle Bundle** — BUNDLED, INDEX_OPTIONS_SELL, ₹4,00,000
17. **Short Strangle Bundle** — BUNDLED, INDEX_OPTIONS_SELL, ₹7,00,000
18. **Quant Sphere** — ALGOFOLIO, Multi, ₹10,00,000
19. **Bank Nifty Batman** — BUNDLED, INDEX_OPTIONS_BUY, ₹4,00,000

---

## Implementation Order

### ✅ COMPLETED (in original StrykeX plan):
- Models: AutoTrade, AutoTradeProfile, StrategyDeployment, DailyPnLSnapshot
- Portfolio page (UI polished)
- Strategy detail page (UI polished)
- All 16 API endpoints
- Analytics engine

### ⬜ STEP A — New Models + Migration
**Files**: `autotrade/models.py`, `autotrade/migrations/0005_*.py`
- Add `PreBuiltAlgo` model
- Add `AlgoComponent` model
- Add `algo` FK to `StrategyDeployment`
- Run `makemigrations && migrate`

### ⬜ STEP B — Seed Data
**File**: `autotrade/management/commands/seed_algos.py`
- Create all 19 sample algos
- Create components for bundled algos
- Run: `.venv/bin/python manage.py seed_algos`

### ⬜ STEP C — New Views
**File**: `autotrade/views.py` (add to existing)
- `prebuilt_overview(request)` 
- `prebuilt_individual(request)`
- `prebuilt_bundled(request)`
- `prebuilt_detail(request, slug)`
- `prebuilt_deploy(request, slug)` — POST, returns JSON
- `my_algos(request)`
- `strategy_builder(request)`
- `my_account(request)`, `account_update(request)`
- `contact_us(request)`
- `faq(request)`

### ⬜ STEP D — New API endpoints
**File**: `autotrade/api_views.py` (add to existing)
- `order_history(request)` — paginated AutoTrade history
- `trade_detail(request, trade_id)` — single trade detail JSON
- `deployment_restart(request, dep_id)` — restart a stopped deployment

### ⬜ STEP E — New Templates (11 files)
Create in `autotrade/templates/autotrade/`:
1. `prebuilt_overview.html`
2. `prebuilt_algos_list.html` (shared for individual + bundled, passed `algo_type` flag)
3. `prebuilt_detail.html` (largest, ~500 lines)
4. `my_algos.html`
5. `strategy_builder.html`
6. `my_account.html`
7. `contact_us.html`
8. `faq.html`
9. `dashboard.html` — REDESIGN

### ⬜ STEP F — Update portfolio.html (Order History)
Add Order History section to existing `portfolio.html` with:
- Table header + filter chips
- AJAX load via `/autotrade/api/order-history/`
- Trade Detail modal popup

### ⬜ STEP G — Register New URLs
Update `autotrade/urls.py` with all new paths

### ⬜ STEP H — Update Sidebar
Update `marketdata/templates/marketdata/base_trading.html`:
- Add Portfolio, Pre-Built Algos (expandable), My Algos, Strategy Builder, My Account, Contact, FAQ
- Add Trading Mode card at bottom of sidebar

### ⬜ STEP I — Restart Daphne + Smoke Test
- Restart server
- Test all new pages
- Commit everything

---

## Key Design Details

### Color Palette (dark theme, consistent with existing):
```css
--positive: #22c55e;       /* green P&L */
--negative: #ef4444;       /* red P&L */
--live-badge: #4ade80;     /* LIVE green */
--waiting-badge: #60a5fa;  /* WAITING blue */
--paused-badge: #fbbf24;   /* PAUSED yellow */
--stopped-badge: #9ca3af;  /* STOPPED grey */
--squareoff: #f97316;      /* orange */
--pause-btn: #f59e0b;      /* amber */
--stop-btn: #ef4444;       /* red */
--bg-card: #111827;
--bg-deep: #0f172a;
--border: rgba(255,255,255,.07)
```

### Featured Algo Card Badges:
- `is_highest_win_rate` → green chip "Highest Win Rate"
- `is_most_deployed` → blue chip "Most Deployed"
- `is_most_profitable` → gold chip "Most Profitable"

### Algo Card Stat Display:
```
Win Rate: 45.6%   |  R/R Ratio: 1.8x
1Y Return: +128%  |  Max Drawdown: -32%
Min Investment: ₹1,50,000
Net Profit (1Y): +₹2,40,000
```

### Deploy Modal Fields:
- Minimum Investment (read-only, from algo)
- Investment Multiplier: `[−] [1] [+]` stepper
- Total Capital: `min_investment × multiplier` (auto-computed)
- Order Type: ◎ Live  ◉ Virtual
- Available Margin: ₹[from profile]
- [Deploy Live] / [Deploy Virtual] button
- Disclaimer + checkbox

### Algo Detail Breadcrumb:
`Pre-Built Algos > [Algo Name]` with back navigation

---

## Files NOT to Touch
- `accounts/` app — leave as-is
- `marketdata/` views — leave as-is
- `optionchain/` — leave as-is
- `db.sqlite3` — only via Django shell/admin
- Any existing signal generation / task logic

---

## Session Resume Instructions
Start next session with:
> "Resume STRYKEX_CLONE_PLAN.md — read the file at /home/venkat/trade/trading_assistant/STRYKEX_CLONE_PLAN.md and implement starting from STEP A (new models). Work through all steps A→I in order."

*Last updated: 2026-06-14 (pre-implementation)*
