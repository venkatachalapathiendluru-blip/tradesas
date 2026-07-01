# StrykeX — Complete Project Documentation

> **Indian F&O Option-Buyer Signal & Algo Trading SaaS Platform**
> Built for retail traders to trade NIFTY, SENSEX, and BANKNIFTY options with AI-driven signals and automated execution.

---

## Table of Contents

1. [Executive Summary](#1-executive-summary)
2. [Platform Overview](#2-platform-overview)
3. [System Architecture](#3-system-architecture)
4. [Tech Stack](#4-tech-stack)
5. [Django Apps — Responsibilities](#5-django-apps--responsibilities)
6. [Signal Engine — Deep Dive](#6-signal-engine--deep-dive)
7. [AutoTrade Execution Engine](#7-autotrade-execution-engine)
8. [Database Schema](#8-database-schema)
9. [API Endpoints](#9-api-endpoints)
10. [Celery Task Schedule](#10-celery-task-schedule)
11. [Frontend — React + Vite](#11-frontend--react--vite)
12. [Subscription Tiers & Pricing](#12-subscription-tiers--pricing)
13. [Deployment](#13-deployment)
14. [Environment Variables](#14-environment-variables)
15. [F&O Constants (India 2026)](#15-fo-constants-india-2026)
16. [Known Issues & Safeguards](#16-known-issues--safeguards)
17. [Codebase Statistics](#17-codebase-statistics)

---

## 1. Executive Summary

**StrykeX** is a full-stack SaaS platform for Indian retail option traders (F&O buyers). It combines:

- **AI Signal Engine** — scores NIFTY/SENSEX/BANKNIFTY every 5 minutes using 25+ market indicators (VIX, PCR, OI, EMA20, FII flow, GEX, CVD, global cues) and fires CE/PE trade signals with entry/SL/target levels
- **AutoTrade Engine** — executes signals automatically via Upstox API (paper or live) with risk controls, partial booking at T1, trailing SL, and EOD force-close
- **War Room** (daily-setup page) — the primary trading cockpit showing live signal state, conditions checklist, TradingView chart, signal history, smart money levels, and option buyer risk gauge
- **Option Chain** — live NIFTY/SENSEX/BANKNIFTY option chain with OI heatmap, max pain, PCR, and Greeks
- **Algo Marketplace** — 57 pre-built algorithmic strategies across 9 categories (momentum, mean-reversion, breakout, etc.) with a 5-step activation wizard
- **Backtest System** — NSE BHAV data + Black-Scholes fallback; walk-forward robustness reports
- **Multi-Broker Support** — Upstox (primary), Zerodha Kite, Dhan adapters

**Scale:** 30 registered users, 591 URL patterns, ~165,000 lines of code (Python + HTML + TypeScript), 91 git commits.

---

## 2. Platform Overview

### Core Features

| Feature | Description | Status |
|---|---|---|
| Signal Engine | 25+ indicator scoring, CE/PE signals every 5 min | ✅ Live |
| AutoTrade | Paper + live order execution, trailing SL | ✅ Live |
| War Room / Daily Setup | Primary trading cockpit with live updates | ✅ Live |
| Option Chain | Live OI, PCR, max pain, Greeks | ✅ Live |
| Signal History | 30-day performance tracking, win rate | ✅ Live |
| Backtest | NSE BHAV + Black-Scholes, walk-forward | ✅ Live |
| Algo Marketplace | 57 strategies, 5-step activation wizard | ✅ Live |
| Night Plan | Overnight swing signal at 3 PM | ✅ Live |
| Sniper Levels | Precision entry zones | ✅ Live |
| Safety Score | Option buyer VIX/PCR/trend safety (0-100) | ✅ Live |
| PRI Reversals | Price-Reversal-Indicator signals | ✅ Live |
| Smart Money / SMC | CVD, GEX, order blocks, trap signals | ✅ Live |
| Events Calendar | 85 upcoming events (RBI, FOMC, expiry) | ✅ Live |
| Market Events Feed | Economic calendar with impact scoring | ✅ Live |
| Telegram Alerts | Signal + trade alerts via bot | ✅ Live |
| Volume Profile | Real-time VPIE from Upstox WS ticks | ✅ Live |
| Market Structure | HH/HL/LH/LL, BOS, CHoCH, ORB | ✅ Live |
| Institutional Data | FII/client/pro OI scoring, NSE CSV | ✅ Live |
| Trade Readiness | 0-100 composite entry score | ✅ Live |
| Copy Trading | Follow verified traders | 🔧 Beta |
| Public API | REST API v1 for external integrations | ✅ Live |
| Webhooks | Outbound signal delivery to external systems | ✅ Live |

### Primary URL
- **Dev**: `http://127.0.0.1:8002`
- **Production**: `https://app.sivround.com`

---

## 3. System Architecture

```
┌─────────────────────────────────────────────────────────────────┐
│                        BROWSER / CLIENTS                        │
│           Django Templates (SSR)  +  React SPA (/app/*)         │
└─────────────────────────┬───────────────────────────────────────┘
                          │  HTTP / WebSocket
         ┌────────────────▼────────────────┐
         │      Daphne ASGI Server          │  Port 8002
         │      Django 4.2 + Channels 4.0   │
         └──┬──────────┬──────────┬─────────┘
            │          │          │
     ┌──────▼──┐ ┌─────▼────┐ ┌──▼──────────┐
     │ Django  │ │ Channels │ │  Django     │
     │ Views   │ │ WS       │ │  REST APIs  │
     │ (SSR)   │ │ Consumers│ │  + FastAPI  │
     └──┬──────┘ └─────┬────┘ └──┬──────────┘
        │               │        │
        └───────┬────────────────┘
                │
     ┌──────────▼──────────────────────────┐
     │              Django ORM              │
     └──┬──────────────────────────────────┘
        │
   ┌────▼────────────┐    ┌─────────────────┐
   │  SQLite (dev)   │    │  Redis (cache)   │
   │  PostgreSQL(prd)│    │  + Celery broker │
   └─────────────────┘    └──────┬──────────┘
                                 │
                    ┌────────────▼──────────────┐
                    │      Celery Workers        │
                    │  + Celery Beat Scheduler   │
                    └────────────┬──────────────┘
                                 │
              ┌──────────────────┼─────────────────────┐
              │                  │                     │
    ┌─────────▼────────┐  ┌─────▼──────┐  ┌──────────▼──────┐
    │  Signal Engine   │  │  AutoTrade │  │  Data Fetchers   │
    │  (every 5 min)   │  │  Monitor   │  │  NSE BHAV, VPIE  │
    └─────────┬────────┘  └────────────┘  └─────────────────┘
              │
   ┌──────────▼──────────────────────────┐
   │       External APIs                  │
   │  Upstox v2 (data + orders)           │
   │  Angel One SmartAPI (fallback)       │
   │  yfinance (historical)               │
   │  NSE BHAV (daily option chain)       │
   │  Telegram Bot API                    │
   │  Razorpay (payments)                 │
   │  Claude API / Gemini (AI narratives) │
   └─────────────────────────────────────┘
```

### Data Flow

```
9:15 AM ──► Upstox Auth ──► Token cached until midnight
             │
             ▼
         Every 5 min (market hours)
             │
    generate_trade_signals (Celery)
             │
             ▼
    master_signal_engine.generate_trade_signal_for_index(index)
             │
             ├──► Fetch: spot, VIX, PCR, OI, FII, global cues
             ├──► Score: bull_score + bear_score (25+ signals)
             ├──► Filter: EMA20, expiry gate, confidence ≥ 55%
             ├──► Build: entry/SL/T1/T2 levels
             └──► Save: TradeSignal → DB
                         │
                         ▼
             execute_auto_trade.delay(strike, sl, tgt, ...)
                         │
                         ▼
             For each enabled AutoTradeProfile:
               ├─ Risk checks (loss limit, max trades, dedup)
               ├─ Paper: fetch live LTP → create AutoTrade
               └─ Live: Upstox order API → place BUY + SL orders
                         │
                         ▼
             monitor_positions (every 60s)
               ├─ Fetch current LTP
               ├─ ltp ≤ SL → CLOSE (SL)
               ├─ ltp ≥ T1 → Book 50%, trail SL to cost+5%
               └─ ltp ≥ T2 → CLOSE (TARGET)
                         │
                         ▼
             3:28 PM — eod_close_all (force-close all OPEN)
             3:35 PM — resolve_signal_outcomes (W/L/Expired)
```

---

## 4. Tech Stack

| Layer | Technology | Version |
|---|---|---|
| Web Server | Daphne (ASGI) | 4.0 |
| Framework | Django | 4.2.11 |
| Database (dev) | SQLite | 3.x |
| Database (prod) | PostgreSQL | 15+ |
| Cache / Broker | Redis | 7.x |
| Task Queue | Celery | 5.3.4 |
| Task Scheduler | django-celery-beat | 2.5 |
| WebSockets | Django Channels | 4.0 |
| High-perf API | FastAPI | 0.115 |
| Frontend | React 19 + Vite + TypeScript | — |
| State Mgmt | Zustand | — |
| Charts (frontend) | lightweight-charts (TradingView) | 4.x |
| Charts (backend) | Chart.js, ApexCharts | — |
| Animations | Animate.css, NProgress, Toastify | — |
| Payments | Razorpay | — |
| Primary data | Upstox v2 API (OAuth2) | — |
| Fallback data | Angel One SmartAPI / yfinance | — |
| AI Narrative | Claude API (claude-sonnet-4-6) / Gemini | — |
| Telegram | python-telegram-bot | — |
| Error tracking | Sentry | — |
| Tunnel (dev) | ngrok | — |
| Fonts | Inter + JetBrains Mono | — |
| Static files | whitenoise (prod) | — |
| Deploy | Render.com | — |

---

## 5. Django Apps — Responsibilities

### `accounts/` — SaaS Core

**Purpose:** User management, subscriptions, signal generation, alerts, webhooks.

| Component | Description |
|---|---|
| `models.py` | `UserProfile`, `Subscription`, `TradeSignal`, `AlertRule`, `OutboundWebhook`, `MarketEvent`, `PricingPlan`, `StockSignal` (13 models) |
| `signal_engine.py` | Legacy signal engine (1,736 lines) — still used for backward compatibility |
| `views.py` | 55 views — login, Google OAuth, pricing, dashboard, signal history, webhooks |
| `tasks.py` | Celery tasks: `generate_trade_signals`, `morning_email_digest`, `resolve_signal_outcomes`, `eod_report`, `deliver_webhook` |
| `telegram_service.py` | Sends signal alerts and trade notifications via Telegram bot |
| `backtest.py` | Simple yfinance-based backtest (accounts-level, separate from marketdata engine) |
| `auth.py` | Google OAuth2 + PIN-based login |
| `sms_service.py` | SMS alerts via provider API |
| `api_views.py` | REST API for signals, market data, public endpoints |

**Key models:**

```python
class TradeSignal(Model):
    index          # NIFTY / SENSEX / BANKNIFTY
    direction      # CE / PE / WAIT
    confidence     # HIGH / MEDIUM / LOW
    confidence_score  # 0-100
    strike, entry_lo, entry_hi, stop_loss, target1, target2
    outcome        # PENDING / WIN_T1 / WIN_T2 / LOSS / EXPIRED
    pnl_pct, exit_price, resolved_at, resolution_note
    trap_type, failure_reason
```

---

### `autotrade/` — Automated Order Execution Engine

**Purpose:** Fan-out trade execution for all enabled users, position monitoring, trailing SL, EOD close.

| Component | Description |
|---|---|
| `models.py` | `AutoTradeProfile`, `AutoTrade`, `UpstoxInstrumentCache`, `PreBuiltAlgo`, `AlgoDeployment`, `TrailingSlLog` (16 models) |
| `tasks.py` | `execute_auto_trade`, `monitor_positions`, `eod_close_all`, `refresh_instruments` (1,179 lines) |
| `services/upstox_orders.py` | Upstox v2 order API: place, modify, cancel, bracket orders |
| `services/fast_orders.py` | Async aiohttp fan-out for parallel multi-user execution |
| `services/instrument_lookup.py` | Upstox instrument cache; uses `/v2/option/chain` API for F&O keys |
| `services/trailing_sl.py` | Continuous trailing SL logic (20% below HWM, ₹5 min step) |
| `services/ws_trigger.py` | WebSocket-based zone-touch entry arming |
| `services/execution_guard.py` | Data freshness check, circuit breaker (live only) |
| `analytics.py` | P&L analytics, drawdown, Sharpe computation |
| `rms.py` | Risk Management System helpers |

**Execution flow for a signal:**

```
execute_auto_trade(index, strike, option_type, entry, sl, tgt, confidence)
  │
  ├── Try fast async path (run_fast_execute via aiohttp)
  │   └── If in Celery sync context → returns [] → falls back to legacy
  │
  ├── _legacy_execute()
  │   └── For each AutoTradeProfile (enabled=True):
  │       ├── within_loss_limit() → skip if daily loss exceeded
  │       ├── index in profile.index_list() → skip if not in user's indices
  │       ├── confidence check → skip if below user's min_confidence
  │       ├── open_count < max_open_trades (with row-lock)
  │       ├── dedup check (same strike+side today)
  │       │
  │       ├── PAPER MODE:
  │       │   ├── _get_live_ltp() → live option price from chain
  │       │   ├── virtual_balance -= entry × qty
  │       │   └── AutoTrade.objects.create(status=OPEN, paper_trade=True)
  │       │
  │       └── LIVE MODE:
  │           ├── get_instrument_key() → NSE_FO|xxxxx key
  │           ├── UpstoxOrderService.place_order(BUY, MKT)
  │           ├── UpstoxOrderService.place_sl_order(SELL, SL-L)
  │           └── AutoTrade.objects.create(status=OPEN, paper_trade=False)
  │
  └── arm_trigger() → WebSocket zone-touch entry for live entry precision
```

**Monitor cycle (every 60s):**

```
monitor_positions()
  ├── _enforce_drawdown_limits() → kill switch if daily_pnl > loss_limit
  └── For each OPEN AutoTrade:
      ├── _ltp_for_trade() → option chain LTP
      ├── ltp ≤ SL → _close_trade(exit_reason=SL)
      ├── ltp ≥ T1 (not half_exited) → book 50%, trail SL = entry × 1.05
      ├── ltp ≥ T2 → _close_trade(exit_reason=TARGET)
      └── if trailing: update_trailing_sl(20% below HWM)
```

---

### `marketdata/` — Market Intelligence Hub

**Purpose:** Master signal engine, daily setup page, backtest, safety scores, patterns, night plan, market events, volume profile, market structure.

| Component | Description |
|---|---|
| `master_signal_engine.py` | **3,592 lines** — the full signal computation pipeline |
| `views.py` | **14,577 lines** — all Django-rendered market pages |
| `models.py` | `MarketRecord`, `BacktestRun`, `BacktestTrade`, `HistoricalOptionSnapshot`, `IndexConfig`, `MarketEvent`, `CandlestickPattern`, `AlertRule` (37 models) |
| `backtest_engine.py` | Tier 1 (NSE BHAV) + Tier 2 (yfinance + Black-Scholes) backtester |
| `safety_calculations.py` | Option buyer safety score 0-100 (VIX, PCR, trend alignment) |
| `pattern_detector.py` | 14 candlestick pattern scanner |
| `night_engine.py` | Overnight swing signal generated at 3 PM |
| `services/volume_profile_engine.py` | Real-time VPIE from Upstox WS tick stream (POC/VAH/VAL/HVN/LVN) |
| `services/market_structure.py` | HH/HL/LH/LL, BOS, CHoCH, ORB, 3 structural scores |
| `services/institutional_data.py` | FII/client/pro OI from NSE CSV; 4 API endpoints |
| `services/trade_readiness.py` | 0-100 composite entry score (VPIE+MSE+IDE+VIX+PCR+OI) |
| `tasks.py` | `download_nse_bhav`, `run_all_backtests`, signal generation workers |

**`IndexConfig` model** — single source of truth for lot sizes:

```python
class IndexConfig(Model):
    index        = "NIFTY" | "SENSEX" | "BANKNIFTY"
    lot_size     = 65 / 20 / 30
    strike_step  = 50 / 100 / 100
    expiry_day   = "Tuesday" | "Thursday"
```
Admin-editable at `/admin/marketdata/indexconfig/`. No restart needed.

---

### `optionchain/` — Live Option Chain

**Purpose:** Fetch, cache, and display live NIFTY/SENSEX/BANKNIFTY option chain.

| Component | Description |
|---|---|
| `upstox.py` | Upstox v2 option chain API; OAuth2 daily auth |
| `data_cache.py` | In-memory chain cache (separate from Django Redis cache) |
| `views.py` | Option chain page — OI heatmap, PCR, max pain, delta, ATM |
| `services.py` | `fetch_option_chain(index)` — unified data fetch |

**Auth flow:**
```
Admin navigates to /marketdata/upstox/auth/
  → Upstox login page
  → Callback to /marketdata/upstox/callback/
  → Token stored: cache.set("upstox_access_token", token, ttl=until_midnight)
```
Must re-auth every morning before 9:15 AM.

---

### `traps/` — Smart Money & Trap Detection

**Purpose:** CVD, GEX, order blocks, footprint, SMC levels for advanced option buyers.

| Component | Description |
|---|---|
| `models.py` | `OrderFlowSnapshot`, `TrapSignal`, `SmartMoneyLevel`, `GEXData` (4 models) |
| `tasks.py` | `capture_orderflow` — runs every 1 min from 9:15 AM |
| `views.py` | Trap detector page, buyer cockpit (5-condition scoring) |

**Smart Money Levels tracked:**
- Max Pain (from NSE OI data)
- Previous Day High/Low
- Weekly High/Low
- Equal Highs/Lows (liquidity clusters)
- GEX Flip Level (dealer positioning)

---

### `strategy/` — Strategy Builder & Webhooks

**Purpose:** Custom condition-based strategy deployment, outbound webhooks.

| Component | Description |
|---|---|
| `models.py` | `Strategy`, `StrategyCondition`, `AlgoDeployment`, `WebhookEndpoint`, `WebhookDelivery`, `StrategyBacktest`, `ConditionLog` (7 models) |
| `deployment_engine.py` | Evaluates entry/exit conditions every 5 min |
| `condition_engine.py` | `evaluate_all(conditions)` — Boolean logic on market data |
| `views.py` | Strategy builder UI, webhook management |

---

### `sniper/` — Precision Entry Calculator

**Purpose:** Calculates high-probability entry zones using support/resistance and momentum.

- Uses VIX, PCR, OI levels, previous day S/R, and intraday VWAP
- Output: entry zone, ideal strike, confidence score
- URL: `/sniper/dashboard/`

---

### `option_reversal/` — PRI Reversal Signals

**Purpose:** Price-Reversal-Indicator signals for mean-reversion entries.

- Scans NIFTY/SENSEX/BANKNIFTY for RSI extremes + PCR divergence + OI buildup
- Generates CE/PE reversal alerts with confidence grading
- URL: `/option-reversals/`

---

### `copytrade/` — Copy Trading

**Purpose:** Follow verified traders and auto-copy their signal entries.

| Model | Description |
|---|---|
| `CopyTradeMaster` | Verified trader with track record |
| `CopyTradeFollower` | User following a master |
| `CopyTrade` | Individual copied trade log |

---

### `publicapi/` — Public REST API v1

**Purpose:** External access to signals and market data.

- Auth: API token in request header
- Endpoints: `/api/signals/`, `/api/market/`, `/public/signals/`, `/public/market/`
- Rate-limited per token

---

## 6. Signal Engine — Deep Dive

### File: `marketdata/master_signal_engine.py` (3,592 lines)

The engine runs every 5 minutes during market hours and scores the market across 25+ signals.

### Signal Categories

| Category | Signals Used |
|---|---|
| **Volatility** | VIX level + state, IV Rank |
| **Put-Call Ratio** | PCR value, PCR trend |
| **Open Interest** | CE OI, PE OI, net OI change, max pain distance |
| **Price Action** | EMA20 trend alignment, intraday momentum |
| **Momentum** | 5-min velocity, multi-timeframe EMA bias (9/21 EMA) |
| **Global Cues** | Dow Jones, S&P 500, NASDAQ, SGX Nifty |
| **Institutional** | FII net flow (₹Cr), DII flow |
| **Smart Money** | GEX (Gamma Exposure), CVD (Cumulative Volume Delta) |
| **Volume Profile** | POC, VAH/VAL, FRVP zones |
| **Pivot Levels** | CPR (Central Pivot Range), Standard R1/R2/S1/S2 |
| **Trap Detection** | Buyer/seller traps, order blocks, equal highs/lows |
| **Market Structure** | BOS, CHoCH, displacement signals |
| **Order Flow** | Orderflow cockpit 5-condition score |
| **Backtest** | Historical 90-day win rate confirmation |
| **Reversal** | PRI reversal indicator |
| **AI Narrative** | Claude/Gemini market summary |

### Scoring Logic

```python
bull_score = sum(signal.score for signal if signal.direction == "BULLISH")
bear_score = sum(signal.score for signal if signal.direction == "BEARISH")

# Normalize to 0-100
conf_pct = (max(bull_score, bear_score) / total_weight) * 100

# Direction
if bull_score > bear_score: direction = "BULLISH"
elif bear_score > bull_score: direction = "BEARISH"
else: direction = "SIDEWAYS"
```

### Filters (gates that block signal from firing)

```
1. Market hours check — 9:15 AM to 3:25 PM IST, Mon-Fri
2. EMA20 trend filter — blocks CE if spot < EMA20 × 0.998 and conf < 72%
                        blocks PE if spot > EMA20 × 1.002 and conf < 72%
   - New diagnostic message: "PE blocked — spot 23,886 is 0.3% above EMA20 23,831.
     Need spot ≤ 23,878 or bear confidence ≥ 72%."
3. Strong momentum bypass — EMA20 filter skipped if |live_pct| ≥ 1.2%
4. Expiry gate — blocked if DTE ≤ 1 and conf < 68%
5. Dead zone — 9:15-9:20 AM (opening volatility)
6. Max pain penalty — weakens signal if spot > max_pain × 1.01
7. Straddle ratio guard — blocks PE if CE_prem > PE_prem × 2.0
8. Confidence minimum — requires conf_pct ≥ 55% to fire
```

### Quality Grades

| Grade | Confidence | Meaning |
|---|---|---|
| A+ | ≥ 80% | Highest conviction — all signals aligned |
| A | 72-79% | High quality — most signals aligned |
| B | 65-71% | Good quality — majority aligned |
| C | 58-64% | Moderate — mixed signals |
| D | 55-57% | Low conviction — minimum threshold met |

### Target Calculation

```python
# From signal engine — absolute option premium targets
prem = atm_option_premium  # live LTP or Black-Scholes estimate

entry_lo = prem × 0.92    # entry zone lower (grade < B)
entry_hi = prem × 1.03    # entry zone upper

stop_loss = prem × 0.75   # 25% SL
target1   = prem × 1.35   # 35% profit (T1)
target2   = prem × 1.65   # 65% profit (T2)
```

---

## 7. AutoTrade Execution Engine

### Risk Controls (per user)

| Control | Default | Description |
|---|---|---|
| Paper Mode | ON | No real orders until explicitly switched off |
| Daily Loss Limit | ₹3,000 | Disables autotrade for the day if hit |
| Max Drawdown | 15% of ₹1L | Kill switch — closes all and disables |
| Max Open Trades | 3 | Never holds more than N simultaneous positions |
| Virtual Balance | ₹1,00,000 | Starting paper capital |
| EOD Force-Close | 3:28 PM | All MIS F&O positions closed |

### Trailing SL System

**Phase 1 — T1 Partial Exit** (when LTP ≥ T1):
- Books 50% quantity at market
- Sets `trailing_sl_price = entry × 1.05` (cost + 5% buffer)
- Sets `half_exited = True`

**Phase 2 — Continuous Trail** (when LTP ≥ `entry × 1.5`):
- Activates trailing on remaining half
- `trail_high_water` = highest LTP seen since trailing started
- Trailing distance = 20% below HWM
- Min step = ₹5 to avoid broker API churn

### Live Trade Order Sequence

```
1. place_order(BUY, NRML, qty, instrument_key, price=MARKET)
   → buy_order_id saved
2. Wait for fill confirmation
3. place_sl_order(SELL, SL-L, qty, trigger=sl_price)
   → sl_order_id saved
4. Monitor every 60s:
   - If T1 hit → modify SL order to trail_sl
   - If T2 hit → cancel SL order + place SELL market
   - If SL order triggers → Upstox handles it
5. 3:28 PM EOD → cancel SL order + place SELL market
```

### Broker Adapters

| Broker | File | Status |
|---|---|---|
| Upstox | `autotrade/services/upstox_orders.py` | ✅ Primary |
| Zerodha Kite | `autotrade/services/kite_orders.py` | 🔧 Available |
| Dhan | `autotrade/services/dhan_orders.py` | 🔧 Available |

---

## 8. Database Schema

### Key Models — Quick Reference

#### `accounts.TradeSignal`
```
id, index, direction (CE/PE/WAIT), confidence (HIGH/MEDIUM/LOW),
confidence_score (0-100), spot, atm, strike,
entry_lo, entry_hi, target1, target2, stop_loss,
pcr, vix, dte, is_premium, valid_until, generated_at,
outcome (PENDING/WIN_T1/WIN_T2/LOSS/EXPIRED),
exit_price, pnl_pct, resolved_at, resolution_note,
trap_type, failure_reason, bull_score, bear_score
```

#### `autotrade.AutoTrade`
```
id, user (FK), index, strike, option_type (CE/PE),
instrument_token, lots, lot_size, quantity,
buy_order_id, sl_order_id,
entry_price, sl_price, target_price, exit_price,
t1_price, trailing_sl_price, trail_high_water,
half_exited (bool),
pnl, status (PENDING/OPEN/CLOSED/FAILED),
exit_reason (TARGET/SL/TRAIL_SL/EOD/MANUAL/DRAWDOWN_LIMIT),
paper_trade (bool), signal_ref, notes,
created_at, closed_at
```

#### `autotrade.AutoTradeProfile`
```
user (1:1), upstox_access_token, kite_access_token, dhan_access_token,
enabled (bool), paper_mode (bool),
lots_per_trade, max_open_trades,
daily_loss_limit, daily_pnl, pnl_reset_date,
virtual_balance, min_confidence,
indices (comma-separated), broker ("UPSTOX"|"KITE"|"DHAN")
```

#### `marketdata.BacktestRun`
```
index, period_days, run_date,
status (PENDING/RUNNING/DONE/FAILED),
total_trades, wins, losses, accuracy_pct, avg_rr,
total_pnl_pct, data_quality ("bhav+BS"|"yfinance+BS"),
error_msg, celery_task_id
```

#### `marketdata.IndexConfig`
```
index (NIFTY/SENSEX/BANKNIFTY),
lot_size, strike_step, expiry_day
```

#### `accounts.UserProfile`
```
user (1:1), telegram_chat_id, phone,
signal_alerts_enabled, telegram_alerts_enabled,
api_token, api_calls_count
```

#### `accounts.Subscription`
```
user (1:1), plan (FREE/PRO_MONTHLY/PRO_YEARLY/ALGO_BASIC/ALGO_PRO/ALGO_ELITE),
status (ACTIVE/EXPIRED/CANCELLED),
razorpay_subscription_id, started_at, expires_at
```

#### `accounts.PricingPlan` (admin-editable)
```
name, slug, price_monthly, price_yearly,
features (JSON), max_signals_per_day, max_algos,
is_active, display_order
```

#### `autotrade.PreBuiltAlgo`
```
name, description, category, risk_level,
index_preference, strategy_type,
entry_logic, exit_logic, sl_logic,
backtest_win_rate, backtest_avg_pnl,
is_active, display_order, image
```

---

## 9. API Endpoints

### Signal & Market Data

| Endpoint | Method | Description |
|---|---|---|
| `/marketdata/api/signal-state/` | GET | Current signal state (polls every 15s) |
| `/marketdata/api/live-quotes/` | GET | Live spot, VIX, PCR |
| `/marketdata/api/live-setup/` | GET | Full market snapshot per index |
| `/marketdata/api/night-plan/` | GET | Overnight swing plan JSON |
| `/marketdata/api/events/` | GET | Upcoming events calendar |
| `/marketdata/api/payoff/` | GET | Option payoff diagram data |
| `/marketdata/api/realtime/` | GET | Real-time market data |
| `/api/safety-dashboard/` | GET | Option buyer safety scores |
| `/api/pcr-history/` | GET | PCR chart history |

### AutoTrade

| Endpoint | Method | Description |
|---|---|---|
| `/autotrade/api/trades/` | GET | Open/closed trade list |
| `/autotrade/api/positions/` | GET | Current open positions |
| `/autotrade/api/mtm-chart/` | GET | Intraday MTM P&L chart |
| `/autotrade/api/stats/` | GET | P&L analytics |
| `/autotrade/upstox/connect/` | GET | OAuth2 flow for per-user auth |

### Public API

| Endpoint | Method | Description |
|---|---|---|
| `/public/signals/` | GET | Latest signals (no auth) |
| `/public/market/` | GET | Current market snapshot (no auth) |
| `/api/v1/signals/` | GET | Authenticated signal history |
| `/api/v1/positions/` | GET | Authenticated positions |

### Admin Actions

| Endpoint | Method | Description |
|---|---|---|
| `/marketdata/force-generate-signal/` | POST | Force signal recalculation |
| `/marketdata/war-room/` | POST | Fetch latest data (admin only) |
| `/autotrade/api/close-all/` | POST | Force-close all positions |

---

## 10. Celery Task Schedule

| Task | Schedule | Description |
|---|---|---|
| `accounts.generate_trade_signals` | Every 5 min, 9:15-15:25h, Mon-Fri | Signal generation + AutoTrade trigger |
| `accounts.morning_email_digest` | 9:00 AM Mon-Fri | Morning market briefing email |
| `accounts.resolve_signal_outcomes` | 3:35 PM Mon-Fri | Win/Loss/Expired resolution via Black-Scholes |
| `accounts.eod_report` | 3:45 PM Mon-Fri | End-of-day summary email/Telegram |
| `accounts.monitor_trade_alerts` | Every 2 min, 9-15h | Alert rule monitoring |
| `autotrade.monitor_positions` | Every 1 min, 9-15h | SL/target check + trailing SL update |
| `autotrade.eod_close_all` | 3:28 PM Mon-Fri | Force-close all F&O positions (MIS) |
| `autotrade.refresh_instruments` | 8:45 AM Mon-Fri | Upstox instrument key cache refresh |
| `marketdata.download_nse_bhav` | 4:30 PM Mon-Fri | NSE BHAV daily option chain download |
| `marketdata.run_all_backtests` | Sunday 6:00 AM | Weekly backtest refresh (3 indices) |
| `traps.capture_orderflow` | Every 1 min, 9:15-15:30h | CVD / footprint / GEX data capture |
| `strategy.check_deployments` | Every 5 min, 9-15h | Strategy condition evaluation |
| `accounts.deliver_webhook` | On-demand (Celery) | Outbound webhook delivery with retry |

### Signal Outcome Resolution Logic

Runs at 3:35 PM. For each PENDING signal, uses Black-Scholes with closing spot price:

```python
if close_val >= target2:  outcome = "WIN_T2"  (T2 hit)
elif close_val >= target1: outcome = "WIN_T1"  (T1 hit)
elif close_val <= stop_loss or close_val < entry_lo: outcome = "LOSS"
else: outcome = "EXPIRED"  # Between entry and SL at close
```

**EXPIRED ≠ LOSS**: Premium was still above SL at close but didn't reach T1.

---

## 11. Frontend — React + Vite

### Structure

```
frontend/src/
├── App.tsx                  ← Router — 12 /app/* routes
├── pages/
│   ├── Signals.tsx          ← Live CE/PE signals
│   ├── OptionChainPage.tsx  ← Interactive option chain
│   ├── Safety.tsx           ← Option buyer safety score
│   ├── DailySetup.tsx       ← Morning market setup
│   ├── SniperPage.tsx       ← Sniper entry levels
│   ├── NightPlanPage.tsx    ← Night holding plan
│   ├── BacktestPage.tsx     ← Backtest results
│   ├── ReversalsPage.tsx    ← PRI reversal signals
│   ├── PatternAIPage.tsx    ← Candlestick patterns
│   └── TradingCockpit.tsx   ← All-in-one view
├── components/
│   ├── layout/Layout.tsx    ← App shell + sidebar
│   ├── layout/Sidebar.tsx   ← Navigation
│   ├── layout/Ticker.tsx    ← Index ticker bar
│   └── trading/             ← OptionChainTable, SignalCard, ExpiryBadge
├── api/types.ts             ← TypeScript types
└── store/index.ts           ← Zustand global state
```

### Build Commands

```bash
cd frontend && npm run dev    # Dev server — port 5173
cd frontend && npm run build  # Production build → frontend/dist/
```

---

## 12. Subscription Tiers & Pricing

### Current Plans

| Plan | Monthly | Yearly | Max Signals | Max Algos | Features |
|---|---|---|---|---|---|
| **Free** | ₹0 | ₹0 | 3/day | 0 | Option chain, Pattern scanner |
| **Pro** | ₹999 | ₹9,999 | Unlimited | 3 | All signals, Telegram, Sniper, Safety, AutoTrade |
| **Algo Pro** | ₹2,999 | ₹29,999 | Unlimited | 10 | All Pro + Algo marketplace, Strategy builder |
| **Institutional** | ₹24,999 | ₹2,49,999 | Unlimited | Unlimited | All features + Copy trading + API access |

Plans are admin-editable via `/admin/accounts/pricingplan/` — no code change needed.

### Payment Integration

- Provider: **Razorpay**
- Mode: Subscription-based (recurring monthly/yearly)
- Webhook: Razorpay POSTs payment events → `/payments/razorpay-webhook/`
- `Subscription.is_pro` property — checks plan + status + expiry in one call

---

## 13. Deployment

### Production (Render.com)

```yaml
# render.yaml already configured
Web service: Daphne ASGI (port 8002)
Worker: Celery worker + Beat
Database: PostgreSQL (Render managed)
Redis: Redis (Render managed)
```

### Start Everything (Development)

```bash
bash start_trading.sh
# Starts: Redis → Daphne → Celery → ngrok
```

### Start Individual Components

```bash
# Daphne only (template changes)
fuser -k 8002/tcp 2>/dev/null; sleep 1
nohup .venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &

# Celery
nohup .venv/bin/celery -A trading_assistant worker -B --loglevel=warning --logfile=logs/celery.log &

# React frontend
cd frontend && npm run dev

# Stop everything
bash stop_trading.sh
```

### After Template Changes

```bash
# Always restart Daphne — Django uses cached template loader
fuser -k 8002/tcp 2>/dev/null; sleep 1
nohup .venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &
```

### After Model Changes

```bash
.venv/bin/python manage.py makemigrations
.venv/bin/python manage.py migrate
```

### Production Environment

- `DEBUG=False`
- `DATABASE_URL` → PostgreSQL connection string
- `ALLOWED_HOSTS` → `app.sivround.com`
- Static files served by **whitenoise**
- Auto-deploy from GitHub `swamy-lab-sys/trading_assistant` main branch

---

## 14. Environment Variables

```bash
# Django
SECRET_KEY=
DEBUG=True
SITE_URL=http://127.0.0.1:8002
DATABASE_URL=sqlite:///db.sqlite3
REDIS_URL=redis://localhost:6379/0
ALLOWED_HOSTS=127.0.0.1,localhost

# Upstox API — primary data feed + order execution
UPSTOX_API_KEY=
UPSTOX_API_SECRET=
UPSTOX_REDIRECT_URI=http://127.0.0.1:8002/marketdata/upstox/callback/

# Google OAuth
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=

# Telegram (instant alerts)
TELEGRAM_BOT_TOKEN=
TELEGRAM_OWNER_CHAT_ID=

# Razorpay (subscription payments)
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
RAZORPAY_PLAN_MONTHLY_ID=

# Email (SMTP)
SMTP_USER=
SMTP_PASSWORD=

# AI (optional — falls back to rule-based if missing)
ANTHROPIC_API_KEY=      # Claude API for market narratives
GEMINI_API_KEY=         # Gemini fallback

# Sentry (optional — error tracking)
SENTRY_DSN=

# Angel One (optional — fallback data)
ANGEL_CLIENT_ID=
ANGEL_PASSWORD=
ANGEL_TOTP_SECRET=
```

---

## 15. F&O Constants (India 2026)

| Index | Lot Size | Strike Step | Expiry Day | Weekly? |
|---|---|---|---|---|
| NIFTY 50 | **65** | 50 | Tuesday | ✅ Weekly (SEBI Oct 2024) |
| SENSEX | **20** | 100 | Thursday | ✅ Weekly (BSE keeps Thursday) |
| BANKNIFTY | **30** | 100 | Last Tuesday | ❌ Monthly only (SEBI Oct 2024) |

> **Note:** Lot sizes change periodically. NIFTY was 50 → 75 → 65 in 2026.
> Always update via `/admin/marketdata/indexconfig/` — no restart required.

### ATM Premium Estimation (off-hours)

```python
import math
atm_premium = (spot × vix/100 × sqrt(dte/365)) / 2.5
atm_premium = max(atm_premium, 30)  # floor at ₹30
```

### Market Hours (IST)

```python
# Trading session: 9:15 AM – 3:30 PM, Mon–Fri
is_open = (
    now.weekday() < 5 and
    ((now.hour == 9 and now.minute >= 15) or
     (10 <= now.hour <= 14) or
     (now.hour == 15 and now.minute <= 30))
)
```

---

## 16. Known Issues & Safeguards

### Active Safeguards

| Safeguard | Description |
|---|---|
| EMA20 trend filter | Blocks counter-trend trades (conf < 72%) |
| Expiry gate | Blocks 0DTE trades unless conf ≥ 68% |
| Straddle ratio guard | Blocks PE if CE/PE ratio > 2.0× |
| Dead zone | No signals 9:15–9:20 AM |
| Max pain penalty | Weakens signal near max pain |
| Duplicate guard | No two same strike+side trades per user per day |
| Row-level locking | `select_for_update()` prevents race condition on open count |
| Drawdown circuit breaker | Kills user autotrade if daily loss > limit |
| Execution guard (live) | Data freshness check before live orders |

### Common Debugging Commands

```bash
# Check Daphne logs
tail -f /tmp/daphne.log

# Check Celery
tail -f logs/celery.log

# Today's signals
.venv/bin/python manage.py shell -c "
from accounts.models import TradeSignal
from django.utils import timezone
qs = TradeSignal.objects.filter(generated_at__date=timezone.now().date()).order_by('-generated_at')[:5]
for s in qs: print(s.generated_at.strftime('%H:%M'), s.index, s.direction, s.outcome, s.pnl_pct)
"

# Upstox auth status
.venv/bin/python manage.py shell -c "
from optionchain.upstox import is_authenticated
print(is_authenticated())
"

# Open AutoTrades
.venv/bin/python manage.py shell -c "
from autotrade.models import AutoTrade
for t in AutoTrade.objects.filter(status='OPEN'):
    print(t.pk, t.user.username, t.index, t.strike, t.option_type, t.entry_price, t.sl_price)
"

# Reset stuck backtest
.venv/bin/python manage.py shell -c "
from marketdata.models import BacktestRun
BacktestRun.objects.filter(status='RUNNING').update(status='FAILED', error_msg='Manual reset')
"

# Refresh instruments (after morning Upstox auth)
.venv/bin/python manage.py shell -c "
from autotrade.services.instrument_lookup import refresh_instruments
result = refresh_instruments()
print('Cached:', result)
"
```

### Morning Startup Checklist (Live Trading)

```
1. bash start_trading.sh
2. Navigate to http://127.0.0.1:8002/marketdata/upstox/auth/
   → Log in to Upstox → authorize
3. Verify: from optionchain.upstox import is_authenticated; print(is_authenticated())
4. Run refresh_instruments() — caches F&O instrument keys
5. Check /autotrade/ — confirm paper_mode=True for users not going live
6. Monitor /marketdata/war-room/ from 9:15 AM
```

---

## 17. Codebase Statistics

| Metric | Value |
|---|---|
| Total git commits | 91 |
| Python lines of code | ~113,600 |
| HTML template lines | ~45,400 |
| TypeScript/TSX lines | ~5,900 |
| **Total LOC** | **~165,000** |
| Django apps | 15 |
| URL patterns | 591 |
| Database models | 89 (across all apps) |
| Celery tasks | 14 scheduled + on-demand |
| Registered users | 30 |
| AutoTrade profiles | 6 (3 enabled, all paper) |
| Total trade signals | 12 (live DB) |
| AutoTrades executed | 29 (all paper) |
| Pre-built algos | 57 strategies |
| Market events | 85 upcoming |
| MarketRecord rows | 49,448 (5-min OHLCV) |

### Largest Files

| File | Lines | Purpose |
|---|---|---|
| `marketdata/views.py` | 14,577 | All market pages + APIs |
| `marketdata/master_signal_engine.py` | 3,592 | Signal computation pipeline |
| `accounts/views.py` | 3,009 | SaaS auth + user views |
| `autotrade/views.py` | ~2,800 | Autotrade dashboard + APIs |
| `accounts/signal_engine.py` | 1,736 | Legacy signal engine |
| `autotrade/tasks.py` | 1,179 | Execution + monitoring tasks |

### Key Pages

| Page | URL | Template |
|---|---|---|
| War Room (Daily Setup) | `/marketdata/daily-setup/` | `unified_setup.html` (1,900+ lines) |
| Option Chain | `/option_chain/` | `option_chain.html` |
| AutoTrade Dashboard | `/autotrade/` | `dashboard.html` |
| Algo Marketplace | `/autotrade/prebuilt-algos/` | `prebuilt_algos_list.html` |
| Backtest | `/marketdata/backtest/` | `backtest.html` |
| Pricing | `/pricing/` | `pricing.html` |
| Admin | `/admin/` | Django admin |

---

*Document generated: 2026-06-30 | Version: 1.0 | Platform: StrykeX v1.0*
