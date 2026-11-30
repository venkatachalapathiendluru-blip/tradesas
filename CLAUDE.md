# TradeAssist Pro — Claude CLI Project Guide

> **Indian F&O option-buyer signal platform** with live data, automated trading, and multi-user SaaS.
> Server: `http://127.0.0.1:8002` · Stack: Django 4.2 + Daphne ASGI · Python 3.10

---

## Quick Start

```bash
# Start everything (Redis → Daphne → Celery → ngrok)
bash start_trading.sh

# Stop everything
bash stop_trading.sh

# Start only Daphne (template changes)
fuser -k 8002/tcp 2>/dev/null; sleep 1
nohup venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &

# Run migrations after model changes
venv/bin/python manage.py makemigrations && venv/bin/python manage.py migrate

# Django shell
venv/bin/python manage.py shell

# Celery (signals, alerts, autotrade monitoring) — main worker+beat (queue celery)
# and the dedicated exits worker (queue exits: SL/target/EOD). Starts only missing
# roles, reaps orphans, refuses duplicates. Status: bash scripts/celery_ctl.sh status
CELERY_DEDICATED_EXIT_QUEUE=1 bash scripts/celery_ctl.sh start

# Health snapshot (web, DB, Redis, workers per queue, backlog, heartbeats, exit drops)
venv/bin/python manage.py service_health --no-web
# Paper-validation preflight / daily evidence (docs/PAPER_VALIDATION_CHECKLIST.md)
venv/bin/python manage.py paper_validation preflight

# Frontend React (Vite dev server, port 5173)
cd frontend && npm run dev

# Build frontend for production
cd frontend && npm run build
```

---

## Critical: Template Caching

Django 4.2 uses `cached.Loader` — **always restart Daphne after editing any `.html` template**:
```bash
fuser -k 8002/tcp 2>/dev/null; sleep 1
nohup venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &
```

Use `fuser -k 8002/tcp` not `pkill` — pkill can silently fail if process already exited.

---

## Project Architecture

Full map: **`docs/ARCHITECTURE.md`** (process topology, signal flow, per-app responsibilities).

```
accounts/       SaaS auth, billing, TradeSignal + signal engine
autotrade/      Order execution (paper/live), broker adapters, SL/trailing, EOD close
marketdata/     Market data hub, indicators, backtest, AI chat, daily-setup view
optionchain/    Live option chain (Upstox/AngelOne), WS ticks, cache
option_reversal/ sniper/ traps/   Reversal, sniper entry, SMC/CVD/GEX signal modules
strategy/  copytrade/  portfolio/  publicapi/   Strategy builder, copy trading, P&L, public REST API
mbie/  knowledge/  cai/           Market intelligence engine, RAG, continuous-AI loop (advisory)
dashboard/      Dashboard + Trade Now views
fastapi_app/    FastAPI service (port 8003)
frontend/       React + Vite + TS (port 5173 dev)
backtesting/ analytics/           Shared backtest metrics / orderflow validation helpers
trading_assistant/                Django settings, URLs, ASGI, Celery config
tests/          Central pytest suite     docs/  Architecture + living reference docs
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| Web server | Daphne 4.0 (ASGI) on port 8002 |
| Framework | Django 4.2.11 |
| Database | SQLite (dev) / PostgreSQL (prod) |
| Cache | Redis (port 6379) |
| Task queue | Celery 5.3.4 + django-celery-beat |
| WebSockets | Django Channels 4.0 |
| High-perf API | FastAPI 0.115 on port 8003 |
| Frontend | React 19 + Vite + TypeScript |
| State | Zustand |
| Charts | lightweight-charts (TradingView) |
| Payments | Razorpay |
| Primary data | Upstox v2 API (OAuth2 daily auth) |
| Fallback data | Angel One SmartAPI / yfinance |
| Telegram | python-telegram-bot |
| Error tracking | Sentry |
| Tunnel | ngrok |
| Fonts | Inter + JetBrains Mono (trading UI) |

---

## Django Apps — Responsibilities

### `accounts/` — SaaS Core
- **Models**: `UserProfile`, `Subscription`, `TradeSignal`, `AlertRule`
- **signal_engine_v2.py** — Master signal generator (called every 5 min by Celery)
  - Scores NIFTY/SENSEX/BANKNIFTY using OI, PCR, RSI, EMA, sniper differential
  - Returns `bull_score` and `bear_score` on 0–100 scale (displayed as /10 in UI)
  - Saves `TradeSignal` with confidence grade A+/A/B/C/D
  - Triggers `autotrade.execute_auto_trade` for all enabled users
- **tasks.py** — Celery tasks: `generate_trade_signals`, `morning_email_digest`, `resolve_signal_outcomes`, `eod_report`, `run_single_backtest`
- **backtest.py** — Simple yfinance-based backtest (accounts module, uses LOT/STEP/YF_SYM dicts)
- **telegram_service.py** — Sends signal alerts to subscribed users
- **views.py** — Pricing, login, Google OAuth, API token auth

### `autotrade/` — Automated Order Execution
- **Models**: `AutoTradeProfile` (per-user settings), `AutoTrade` (trade log), `UpstoxInstrumentCache`
- **services/upstox_orders.py** — Upstox v2 order API: place/cancel/SL/target orders
- **services/instrument_lookup.py** — Downloads Upstox F&O instrument master daily
- **tasks.py**: `execute_auto_trade`, `monitor_positions`, `eod_close_all`, `refresh_instruments`
- **Flow**: Signal fires → risk checks → Paper/Live order → SL order placed
- **Safety**: Paper mode default, daily loss limit, max open trades, margin check, EOD force-close

### `marketdata/` — Market Intelligence
- **models.py** — `MarketRecord`, `BacktestRun`, `BacktestTrade`, `CandlestickPattern`, `AlertRule`, `MarketSnapshot`, `HistoricalOptionSnapshot`
- **models_indicators.py** — `VIXIndicator`, `RSIIndicator`, `EMAIndicator`, `SupportResistance`
- **safety_calculations.py** — Safety score (0-100) for option buyers: VIX, PCR, trend alignment
- **pattern_detector.py** — Scans 14 candlestick patterns on NIFTY/SENSEX
- **backtest_engine.py** — Full backtest engine (BHAV Tier 1 + yfinance+BS Tier 2)
  - `_nse_expiries()` — generates expiry calendar with holiday rollback (fixed double-holiday bug)
  - `run_backtest(index, days)` — produces trades list + equity curve
  - `save_backtest_result(result)` — persists to `BacktestRun` + `BacktestTrade`
- **night_engine.py** — Generates overnight holding plan at 3 PM
- **views.py** — All Django-rendered pages; key view: `unified_daily_setup`

### `marketdata/views.py` — `unified_daily_setup` view
The main daily-setup page at `/marketdata/daily-setup/`. Builds:

```python
# Key context variables passed to unified_setup.html:
decision = {
    "direction": "BULLISH" | "BEARISH" | "SIDEWAYS",
    "action_code": "BUY_CE" | "BUY_PE" | "WAIT",
    "conf_pct": 52,           # 0-100
    "quality_grade": "D",     # A+/A/B/C/D
    "short_term_trade": {     # None if WAIT or conflict
        "side": "PE",
        "strike": 23350,
        "prem": 105.7,
        "entry_lo": 97.24,    # 92% of prem for grade < B, 97% for B+
        "entry_hi": 108.87,
        "sl": 79.28,          # 75% of prem (25% SL)
        "t1": 142.7,          # prem * 1.35
        "t2": 174.41,         # prem * 1.65
        "sl_pct": 25,
        "t1_pct": 35,
        "t2_pct": 65,
        "rr": 1.4,
        "capital_lot": 6870,  # prem * lot_size
        "breakeven": 23244.3,
        "conditions": [       # Live conditions checklist (6 gates)
            {"label": "VIX < 18", "met": True,  "value": "15.8", "detail": "..."},
            {"label": "PCR aligned", "met": True,  "value": "0.70", "detail": "..."},
            {"label": "Global cue",  "met": True,  "value": "BEARISH", "detail": "..."},
            {"label": "DTE > 1",     "met": True,  "value": "3D", "detail": "..."},
            {"label": "Grade >= C",  "met": False, "value": "D", "detail": "..."},
            {"label": "FII flow",    "met": True,  "value": "▼4447Cr", "detail": "..."},
        ],
        "conditions_met": 5,
        "conditions_total": 6,
        "setup_gate": True,   # True if conditions_met >= 4
    },
    "bull_score": 2.2,        # 0-10 (from 0-100 engine score / 10)
    "bear_score": 3.6,        # 0-10
}

expert_plan = {
    "lot_size": 65,           # NIFTY lot size
    "lot_risk": 1718,         # prem * 25% * 65
    "lot_t1": 2405,           # prem * 35% * 65
    "lot_t2": 4466,           # prem * 65% * 65
    "capital_needed": 6870,   # prem * 65
    "sl_pct": 25,
    "rr": 1.4,
    "exit_time": "2:30 PM",
    "exit_rule": "Sell ½ at T1 · Trail SL to cost · Exit ALL by 2:30 PM",
}

signal_stats = {              # 30-day prediction tracking
    "total": 12,
    "wins": 0, "t2_wins": 0,
    "losses": 3, "expired": 9,
    "win_rate": 0,
    "avg_pnl": 8.6,
    "avg_win": 23.9, "avg_loss": -6.8,
    "streak": 3, "streak_type": "L",
    "period": "30d",
}

recent_signals = [            # Last 10 TradeSignal rows for this index
    {
        "date": "05 Jun 13:22",    # pre-formatted IST string
        "direction": "CE",
        "strike": 23400,
        "entry_lo": 151.9, "entry_hi": 171.3,
        "stop_loss": 105.1,
        "target1": 218.2, "target2": 263.5,
        "outcome": "LOSS",         # WIN_T1 | WIN_T2 | LOSS | EXPIRED | PENDING
        "outcome_css": "loss",     # win2 | win1 | loss | neut | active
        "outcome_label": "Loss",   # T2 Hit | T1 Hit | Loss | Expired | Open
        "pnl_pct": -9.9,
        "is_win": False, "is_loss": True,
    },
    ...
]
```

**Template variable binding gotcha:**
```html
<!-- WRONG — Django {% with %} evaluates all expressions against original context simultaneously -->
<!-- d.short_term_trade here means outer context's `d`, which doesn't exist -->
{% with d=decision ep=expert_plan st=d.short_term_trade %}

<!-- RIGHT — reference the outer context variable directly -->
{% with d=decision ep=expert_plan st=decision.short_term_trade %}
```

### `optionchain/` — Live Option Chain
- **upstox.py** — Upstox v2 API integration: `fetch_market_quotes()`, `fetch_option_chain()`
  - Auth: OAuth2 daily via `/marketdata/upstox/auth/` → `/marketdata/upstox/callback/`
  - Token stored in Django cache key `upstox_access_token` until midnight IST
  - `is_authenticated()` — checks cache; use this for UI auth status, not direct cache check
- **data_cache.py** — In-memory option chain cache: `optionchain.data_cache.get(index)`
- **views.py** — Option chain page with OI heatmap, PCR, Max Pain, Greeks
- **URL**: `/option_chain/`

### `traps/` — SMC / Smart Money / Trap Detector
- CVD (Cumulative Volume Delta), GEX (Gamma Exposure), Order Blocks, Footprint
- Capture orderflow every 1 min from 9:15 AM via `traps.capture_orderflow` Celery task
- Smart Money Levels: Max Pain, Prev High/Low, Weekly High/Low, Liquidity zones (equal highs/lows)
- Option Buyer Cockpit: 5-condition scoring for CE/PE entry (VWAP, CVD, OI, Footprint, POC)
- GEX flip level determines dealer positioning (positive = market stabiliser, negative = accelerator)

---

## Daily-Setup Page (`/marketdata/daily-setup/`) — Full Feature List

The most complex page. Shows all of this in one scrollable view:

1. **Header**: Index selector (NIFTY/SENSEX/BANKNIFTY), session phase (LIVE/CLOSED/WEEKEND), spot price, Upstox auth badge, countdown timer, Admin panel (data fetch button)

2. **KPI grid**: Spot + change%, VIX (with state/advice), PCR (signal + label), Max Pain, ATM strike, ATM Straddle (CE + PE), BankNifty spot, Crude Oil

3. **Hero trade card**:
   - Direction badge: BUY CALL / BUY PUT / WAIT
   - Strike + live premium
   - R:R, confidence %, grade
   - Grade risk meter (A+ green → D red)
   - **Entry Zone / Stop Loss / Target 1 / (Target 2 if not Grade D)** boxes with ₹ amounts
   - **Live Conditions Checklist** (6 gates: VIX, PCR, Global, DTE, Grade, FII)
     - Shows `N/6 SAFE TO ENTER` (green) or `N/6 WAIT — NOT READY` (red)
     - Setup gate requires ≥ 4/6 conditions met
   - **P&L strip**: Max Loss / T1 Profit / T2 Profit (all per-lot in ₹)
   - **Exit plan strip**: Capital/lot · R:R · Hard Exit 2:30 PM · exit rule text
   - AI Verdict text (bull/bear score narrative)

4. **Market Structure**: S2/S1/R1/R2 levels, expected range, bias

5. **AI Market Intelligence**: Bull/Bear score bars, VIX/PCR/DTE indicators, intraday NIFTY snapshot, Key Levels table

6. **Global Context**: Dow/S&P500/NASDAQ/Gift Nifty, FII+DII net flow, global bias takeaway

7. **Signal History**: 
   - **Prediction Tracking Stats Bar** (30-day): Total signals, Win Rate%, W/L/Exp counts, Avg P&L, Streak, Avg Win/Loss, T2 hits
   - Signal table: Date (IST formatted) | Signal | Entry range | SL | T1 | T2 | Result badge | P&L%

8. **Post-Market Analysis** (when market closed):
   - TODAY'S SIGNAL RESULT: outcome badge (MARKET FLAT/WEEKEND, DIRECTION CORRECT/WRONG)
   - Option Premium Journey: entry zone → SL → T1 → closed-at premium
   - Today's Market Story bullets

9. **Trap Detector & Smart Money** (SMC section):
   - Option Buyer Cockpit (5-condition scoring, live from 9:15 AM)
   - CVD section (Cumulative Volume Delta, auto-captures from 9:15 AM)
   - GEX panel (Gamma Exposure, flip level, dealer position, expiry magnets)
   - Active Trap Signals, Big Move Setups
   - Smart Money Levels (Max Pain, Prev High/Low, Weekly H/L, Liquidity clusters)

---

## Backtest System (`/marketdata/backtest/`)

### Data Tiers
- **Tier 1 (BHAV)**: Real NSE F&O daily option chain → real PCR, OI walls, max pain
  - Downloaded 4:30 PM weekdays by `marketdata.tasks.download_nse_bhav`
  - Stored in `HistoricalOptionSnapshot` model
- **Tier 2 (yfinance + BS)**: yfinance spot OHLCV + India VIX → Black-Scholes ATM pricing
  - Fallback when BHAV absent (current default — BHAV download not yet populated)

### Index Constants (backtest_engine.py)
```python
STEP_MAP   = {"NIFTY": 50, "SENSEX": 100, "BANKNIFTY": 100}
LOT_MAP    = {"NIFTY": 65, "SENSEX": 10,  "BANKNIFTY": 15}
TICKER_MAP = {"NIFTY": "^NSEI", "SENSEX": "^BSESN", "BANKNIFTY": "^NSEBANK"}
```

### Current Backtest Results (90-day, yfinance+BS, as of 2026-06-06)
| Index | Trades | Win Rate | Avg P&L |
|---|---|---|---|
| NIFTY | 65 | 55.4% | +5.3% |
| SENSEX | 75 | 45.3% | -14.7% |
| BANKNIFTY | 65 | 50.8% | +12.3% |

### Running a Backtest
```python
# Trigger via Celery (saves to DB)
from accounts.tasks import run_single_backtest
run_single_backtest.delay("NIFTY", 90)

# Run directly (returns dict, does not save)
from marketdata.backtest_engine import run_backtest
result = run_backtest("NIFTY", days=90)

# Reset stuck runs
from marketdata.models import BacktestRun
BacktestRun.objects.filter(status="RUNNING").update(status="FAILED", error_msg="Reset")
```

### Expiry Calendar Bug (fixed 2026-06-06)
`_nse_expiries()` had an infinite loop when consecutive holidays (e.g. Eid al-Adha May 27-28) caused rollback to an already-found date. Fixed with rollback limit (max 6 days) and week-skip escape when duplicate found. Holiday lookups are cached in `_HOLIDAY_CACHE` dict.

---

## Signal Outcome Resolution

`accounts.resolve_signal_outcomes` runs at 3:35 PM IST daily. For each PENDING signal:
- Uses Black-Scholes to compute closing option premium
- `close_val >= target2` → `WIN_T2`
- `close_val >= target1` → `WIN_T1`
- `close_val <= stop_loss` OR `close_val < entry_lo` → `LOSS`
- Otherwise → `EXPIRED` (premium between entry and SL at close)

**EXPIRED ≠ LOSS**: The signal didn't hit SL, but also didn't reach T1. The P&L on EXPIRED signals reflects the actual premium change.

### TradeSignal Outcome Mapping (for templates)
```python
OUTCOME_CSS = {
    "WIN_T2": "win2", "WIN_T1": "win1",
    "LOSS": "loss", "PENDING": "active", "EXPIRED": "neut",
}
OUTCOME_LABEL = {
    "WIN_T2": "T2 Hit", "WIN_T1": "T1 Hit",
    "LOSS": "Loss", "PENDING": "Open", "EXPIRED": "Expired",
}
```

---

## F&O Constants (India 2026)

| Index | Lot Size | Strike Step | Expiry Day |
|---|---|---|---|
| NIFTY 50 | **65** | 50 | Weekly **Tuesday** (SEBI Oct 2024) |
| BANKNIFTY | **30** | 100 | **Monthly** last Tuesday (SEBI discontinued weekly Oct 2024) |
| SENSEX | **20** | 100 | Weekly **Thursday** (SEBI Oct 2024) |

**Note**: NIFTY lot size was 50 → 75 → now **65** (NSE changed again in 2026). Always confirm at nseindia.com.
**Expiry note (SEBI Oct 2024 circular)**: NSE chose NIFTY 50 as the single weekly index (Tuesday). BANKNIFTY is now monthly only. BSE kept SENSEX weekly (Thursday). Verified from Upstox live API June 2026.

### Central IndexConfig (single source of truth)
All lot sizes now live in **`marketdata.IndexConfig`** DB model.
- Admin-editable: `/admin/marketdata/indexconfig/` — change lot size once, it applies everywhere immediately.
- Code access: `from marketdata.models import get_index_config; cfg = get_index_config("NIFTY")` → `{"lot_size": 65, "strike_step": 50, ...}`
- Re-seed after fresh deploy: `venv/bin/python manage.py seed_index_config`
- Fallback: if DB row missing, hardcoded defaults in `get_index_config()` keep the system running.

**ATM Premium Estimation (off-market-hours)**:
```python
import math
atm_premium = (strike * vix / 100 * math.sqrt(days / 365)) / 2.5
return max(atm_premium, 30)
```

**When NSE changes lot sizes:**
1. Update `marketdata.IndexConfig` via `/admin/marketdata/indexconfig/` — immediate, no restart needed.
2. Also run `venv/bin/python manage.py seed_index_config` to refresh the DB rows.
3. The `get_index_config()` in-memory cache auto-clears on admin save.
4. Engines that still use hardcoded `LOT_MAP` dicts (legacy) also need manual update — but new code should use `get_index_config()` instead.

---

## Key URL Map

| URL | View | Description |
|---|---|---|
| `/` | accounts/views.py | Landing/login page |
| `/login/` | accounts/views.py | Login page |
| `/dashboard/` | dashboard/views.py | Main dashboard |
| `/marketdata/daily-setup/` | marketdata/views.py `unified_daily_setup` | Daily trade setup (LIVE) |
| `/marketdata/safety/` | marketdata/views.py | Safety score for option buyers |
| `/marketdata/backtest/` | marketdata/views.py | NSE BHAV / yfinance backtest |
| `/marketdata/patterns/` | marketdata/views.py | Candlestick pattern AI |
| `/marketdata/monitor/` | marketdata/views.py | Market monitor (3 indices) |
| `/marketdata/night-plan/` | marketdata/views.py | Night holding plan (3PM) |
| `/marketdata/insights/` | marketdata/views.py | Market insights |
| `/marketdata/signal-history/` | marketdata/views.py | Full signal history + stats |
| `/option_chain/` | optionchain/views.py | Live option chain |
| `/sniper/dashboard/` | sniper/views.py | Sniper entry levels |
| `/option-reversals/` | option_reversal/views.py | PRI reversal signals |
| `/market-intelligence/trade-plans/` | trade_plans/views.py | AI trade plans |
| `/autotrade/` | autotrade/views.py | AutoTrade dashboard |
| `/autotrade/settings/` | autotrade/views.py | AutoTrade configuration |
| `/autotrade/upstox/connect/` | autotrade/views.py | Per-user Upstox OAuth |
| `/marketdata/upstox/auth/` | marketdata/views.py | Platform Upstox auth (data feed) |
| `/admin/` | Django admin | Admin panel |

---

## Environment Variables (`.env`)

```bash
SECRET_KEY=                     # Django secret key
DEBUG=True
SITE_URL=http://127.0.0.1:8002
DATABASE_URL=sqlite:///db.sqlite3
REDIS_URL=redis://localhost:6379/0

# Upstox API (primary data + autotrade orders)
UPSTOX_API_KEY=
UPSTOX_API_SECRET=
UPSTOX_REDIRECT_URI=http://127.0.0.1:8002/marketdata/upstox/callback/
# API ORDERS must come from a registered static IP (SEBI retail-algo rules).
# Proxy on a static-IP server (free: Oracle Always Free VM) — order calls only.
# Setup: docs/UPSTOX_STATIC_IP.md · check: manage.py upstox_ip_check
UPSTOX_ORDER_PROXY=

# Google OAuth
GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=

# Telegram (instant alerts)
TELEGRAM_BOT_TOKEN=
TELEGRAM_OWNER_CHAT_ID=

# Razorpay (subscriptions ₹99/mo)
RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
RAZORPAY_PLAN_MONTHLY_ID=

# Email
SMTP_USER=
SMTP_PASSWORD=

# Option-buyer focus (default true): hides the Fund Manager menu and drops the
# copy-trade beat job (settings.NON_BUYER_BEAT_TASKS). Futures TRADING code was
# deleted outright on 20 Oct 2026 (see "Option buyers only" below).
BUYER_FOCUS=true

# Public track record + success-ratio baseline (trial data erased 20 Oct 2026)
TRACKING_START=2026-10-20

# Business details, SEBI RA number, legal review and PLAN PRICES are NOT env
# vars: edit them in Django Admin → Site settings (accounts.SiteSettings,
# one row). Bracketed values are dummies; legal pages show them as "to be
# filled". Razorpay charges and every pricing page read the same prices.
```

---

## Database Models — Key Fields

### `accounts.TradeSignal`
```python
index, direction (CE/PE/WAIT), confidence (HIGH/MEDIUM/LOW),
confidence_score, spot, atm, strike, entry_lo, entry_hi,
target1, target2, stop_loss, pcr, vix, is_premium, valid_until,
# Resolution fields (filled by resolve_signal_outcomes at 3:35 PM):
outcome (PENDING/WIN_T1/WIN_T2/LOSS/EXPIRED),
exit_price, pnl_pct, resolved_at, resolution_note,
trap_type, failure_reason
```

### `marketdata.BacktestRun`
```python
index, period_days, run_date, status (PENDING/RUNNING/DONE/FAILED),
total_trades, wins, losses, accuracy_pct, avg_rr,
total_pnl_pct, data_quality ("bhav+BS" | "yfinance+BS"),
error_msg, celery_task_id
```

### `marketdata.BacktestTrade`
```python
run (FK), trade_date, signal_dir (CE/PE), confidence,
spot_entry, spot_exit, spot_chg_pct,
option_entry, option_exit, pnl_pct,
outcome (WIN/LOSS), signals_used (JSON),
vix, pcr, data_source ("bhav" | "yfinance")
```

### `marketdata.HistoricalOptionSnapshot`
```python
date, index, expiry, strike, option_type (CE/PE),
close_price, open_int, chg_in_oi
```
Populated by `download_nse_bhav` task. Currently empty — backtest uses yfinance fallback.

### `autotrade.AutoTradeProfile`
```python
user (1:1), upstox_access_token, enabled, paper_mode,
lots_per_trade, max_open_trades, daily_loss_limit,
min_confidence, indices ("NIFTY,SENSEX"), daily_pnl, pnl_reset_date
```

### `autotrade.AutoTrade`
```python
user, index, strike, option_type, instrument_token,
lots, lot_size, quantity, buy_order_id, sl_order_id,
entry_price, sl_price, target_price, exit_price,
pnl, status (PENDING/OPEN/CLOSED/FAILED), exit_reason (TARGET/SL/MANUAL/EOD),
paper_trade, signal_ref, created_at, closed_at
```

---

## Celery Beat Schedule

| Task | Schedule | Description |
|---|---|---|
| `accounts.generate_trade_signals` | every 5 min, 9:20-15:25h, Mon-Fri | Signal generation + autotrade trigger (9:20 start — pre-open premiums are stale) |
| `accounts.morning_email_digest` | 9:00 AM Mon-Fri | Morning briefing email |
| `accounts.resolve_signal_outcomes` | 3:35 PM Mon-Fri | Win/loss/expired resolution |
| `accounts.eod_report` | 3:45 PM Mon-Fri | End-of-day summary |
| `accounts.monitor_trade_alerts` | every 2 min, 9-15h | Alert monitoring |
| `autotrade.monitor_positions` | every min, 9-15h | SL/target monitoring |
| `autotrade.eod_close_all` | 3:28 PM Mon-Fri | Force-close all positions |
| `autotrade.refresh_instruments` | 8:45 AM Mon-Fri | Upstox instrument cache |
| `marketdata.tasks.download_nse_bhav` | 4:30 PM Mon-Fri | NSE BHAV download |
| `marketdata.tasks.run_all_backtests` | Sunday 6 AM | Weekly backtest refresh (all 3 indices) |
| `traps.capture_orderflow` | every 1 min, 9:15-15:30h | CVD / footprint data capture |

---

## Upstox Integration

### Platform Data Feed (shared, for option chain display)
- Auth URL: `/marketdata/upstox/auth/`
- Callback: `/marketdata/upstox/callback/`
- Token stored: `cache.set("upstox_access_token", token, ttl=until_midnight)`
- **Must re-auth every morning before 9:15 AM**
- Check auth: `from optionchain.upstox import is_authenticated; print(is_authenticated())`

### Per-User AutoTrade Orders
- Connect URL: `/autotrade/upstox/connect/`
- Callback: `/autotrade/upstox/callback/`
- Token stored: `AutoTradeProfile.upstox_access_token` (DB, per user)

### Instrument Key Format
```
NSE_FO|46341   ← NIFTY options
BSE_FO|12345   ← SENSEX options
```
Downloaded daily from `https://assets.upstox.com/market-assets/instruments/v1/NSE.json.gz`

---

## Frontend (React + Vite)

```
frontend/src/
├── App.tsx                 ← Router setup, 12 /app/* routes
├── pages/
│   ├── Signals.tsx         ← Live CE/PE signals
│   ├── OptionChainPage.tsx ← Interactive option chain
│   ├── Safety.tsx          ← Option buyer safety score
│   ├── DailySetup.tsx      ← Morning market setup
│   ├── SniperPage.tsx      ← Sniper entry levels
│   ├── NightPlanPage.tsx   ← Night holding plan
│   ├── BacktestPage.tsx    ← Backtest results
│   ├── ReversalsPage.tsx   ← PRI reversal signals
│   ├── PatternAIPage.tsx   ← Candlestick patterns
│   └── TradingCockpit.tsx  ← All-in-one view
├── components/
│   ├── layout/Layout.tsx   ← App shell + sidebar
│   ├── layout/Sidebar.tsx  ← Navigation
│   ├── layout/Ticker.tsx   ← Index ticker bar
│   └── trading/            ← OptionChainTable, SignalCard, ExpiryBadge
├── api/types.ts            ← TypeScript types
└── store/index.ts          ← Zustand store (index data, signals)
```

React app proxied through FastAPI at port 8003. Django templates handle the main `/` routes.

---

## Design System

### Django Templates (Server-rendered pages)
- **Color palette**: `--bg:#0A0E1A`, `--s1:#101624`, `--blue:#3B82F6`, `--green:#22C55E`, `--red:#EF4444`, `--amber-txt` for warnings
- **Fonts**: Inter (body), JetBrains Mono (numbers/code)
- **Pattern**: Subtle dot-grid background via `radial-gradient(rgba(59,130,246,.025) 1px, transparent 1px)`
- **Base template**: `marketdata/templates/marketdata/base_trading.html` (sidebar + nav + Upstox banner)
- **Main setup template**: `marketdata/templates/marketdata/unified_setup.html`
- **Login template**: `accounts/templates/accounts/login.html`

### React Frontend (`/app/*` routes)
- Tailwind CSS + custom CSS variables matching Django color palette
- lightweight-charts for TradingView-style charts
- Lucide React icons

---

## Sidebar Structure (base_trading.html)

```
TRADE (always visible)
  ├── Daily Setup     /marketdata/daily-setup/     [LIVE]
  ├── Option Chain    /option_chain/               [LIVE]
  ├── Safety Score    /marketdata/safety/          [LIVE]
  ├── Trade Plans     /market-intelligence/trade-plans/
  ├── Night Plan      /marketdata/night-plan/      [3PM]
  └── AutoTrade       /autotrade/                  [AUTO]

RESEARCH (collapsed by default)
  ├── Market Insights /marketdata/insights/
  ├── Backtest        /marketdata/backtest/
  └── Reversals       /option-reversals/
```

---

## Trailing SL System

The trailing stop-loss has two phases:

**Phase 1 — T1 Partial Exit** (in `autotrade/tasks.py:_check_trade`):
- When LTP >= T1 (first target), books 50% quantity at market
- Sets `trailing_sl_price` to `entry × 1.05` (cost + 5% buffer for remaining half)
- Sets `half_exited = True`

**Phase 2 — Continuous Trail** (in `autotrade/services/trailing_sl.py:update_trailing_sl`):
- **Exit v2 (paper always; live only with `EXIT_V2_LIVE=true`)**: trails from T1 onwards, **12% below HWM** (`V2_TRAIL_DISTANCE_PCT`), floored at the cost+5% lock
- v1 (live while `EXIT_V2_LIVE` is off): activates at LTP >= `entry × 1.5`, **20% below HWM** (`TRAIL_DISTANCE_PCT = 20`)
- Maintains `trail_high_water` — the highest premium seen since trailing activated
- Min improvement step: **₹5.0** (`MIN_TRAIL_STEP`) — prevents broker API churn
- For live trades: also calls `recreate_sl_order` to update broker SL via Upstox API


**Protect winner** (`trailing_sl.protect_winner`, exit v2, before T1): once the premium has been ≥ +15% (`PROTECT_AT_PCT`, from `max_favorable_ltp`), the stop moves to entry +5% (`PROTECT_LOCK_PCT`) — a trade that was green can't end as a time-stop/SL loss. Why: 2026-10-07 capture analysis — trailing exits kept 18% of the best move; 3 time-stop trades up ₹8.4k closed at −₹6.8k.

**Key files:**
- `autotrade/services/trailing_sl.py` — continuous trailing logic
- `autotrade/tasks.py:_check_trade()` — hook point; runs every **1 s** via `autotrade.fast_exit_check` (exits) and every 60 s via `monitor_positions` (also drawdown). Per-trade lock prevents double booking.
- `autotrade/models.py:AutoTrade` — `trail_high_water` field (added in migration 0016)

## Option buyers only (20 Oct 2026)

Futures trading was removed: futures views/templates (war room, marketplace,
creator, PMS, managed algo, portfolio optimizer), services (executor, copy,
monitor, audit, orders, rollover), conditional orders, futures tasks/beat
entries, the scanner's futures ticket, the webhook's futures path (now 410).
`strategy/futures_runner.py` keeps its name but runs OPTION bots only.
Kept on purpose: `autotrade/futures_config.py` and index-futures instrument
lookups (`candle_service.get_instrument_key_for_futures`) — index futures
VOLUME feeds the option signals. The `FuturesPosition` / `FuturesAuditLog` /
`ConditionalOrder` / `StrategyListing` models and `futures_*` profile fields
still exist (dropping them needs an approved migration); nothing writes them.

## Entry-time gate (21 Oct 2026)

A signal can be right at 10:00 and wrong to enter at 10:10. Every entry path —
manual, live AutoTrade (`_legacy_execute`) and PAPER (`paper_trade_signal` via
`_paper_entry_gate`) — runs `buyer_protection.pre_trade_checks`: event/IV gate
→ `entry_chase_guard` (premium above the signal's entry-zone top, collapsed, or
wide spread) → `resistance_room_guard` (CE with call wall ≤ 1 strike above
spot / PE with put wall ≤ 1 strike below; stale chain → fail-open). Paper used
to skip all of this and rescale levels to a chased fill. The War Room hero
shows the same verdict (`entry_timing_view`): buy-up-to, valid till, next wall.
Tests open the paper gate by default (conftest); mark `@pytest.mark.paper_entry_gate`
to apply it.

## Points display (20 Oct 2026)

Every buyer surface shows premium points ("entry 100 → T1 155 = +55 pts"):
`accounts/signal_pnl.py` `points()` / `signal_points()` / `fmt_points()` and
template tags `{% load points_tags %}` → `{% pts entry price %}`,
`{% sig_pts entry_lo entry_hi level %}`, `{{ n|points_text }}`. Signals use
the entry-range midpoint (same base as the P&L %); trades use the fill. Used
on Signal Log (+ "Points captured" total), War Room hero + history, landing
track record, trade tables / P&L Book, Night Plan and Telegram alerts. New
pages showing levels should use these, not their own arithmetic.

## Common Patterns & Gotchas

### 1. `{% with %}` tag evaluates ALL bindings against original context
```html
<!-- WRONG: d in st=d.short_term_trade refers to outer context (no d exists there) -->
{% with d=decision ep=expert_plan st=d.short_term_trade %}

<!-- RIGHT: reference the original context variable name -->
{% with d=decision ep=expert_plan st=decision.short_term_trade %}
```

### 2. Django `|date` filter only works on datetime objects, not strings
```html
<!-- WRONG: s.date is already a pre-formatted string "05 Jun 09:40" -->
{{ s.date|date:"d M 'y" }}

<!-- RIGHT: render directly -->
{{ s.date }}
```

### 3. Inline style with duplicate display property — last wins
```html
<!-- WRONG: display:flex overrides display:none, banner always visible -->
<div style="display:none;...;display:flex;">

<!-- RIGHT: keep only one, let JS set display:flex -->
<div id="banner" style="display:none;...;">
<!-- JS: document.getElementById('banner').style.display = 'flex' -->
```

### 4. Always use `list-of-dicts` for template loops (not nested dicts)
```python
# Wrong — Django template can't do live_data[idx] where idx is a loop var
ctx = {"live_data": {"NIFTY": {...}, "SENSEX": {...}}}
# Right
ctx = {"indices_data": [{"name": "NIFTY", "spot": ...}, {"name": "SENSEX", ...}]}
```

### 5. Option chain cache keys
```python
from django.core.cache import cache
cached = cache.get(f"oc:{index.upper()}")   # main Redis cache
# OR
from optionchain.data_cache import get as dc_get
cached = dc_get(index)                       # separate in-memory cache (different!)
```

### 6. Premium estimation off-market-hours
```python
import math
from marketdata.models_indicators import VIXIndicator
vix_row = VIXIndicator.objects.order_by("-date").first()
vix = float(vix_row.vix_value) if vix_row else 15.0
days = 5
atm_premium = (strike * vix / 100 * math.sqrt(days / 365)) / 2.5
return max(atm_premium, 30)
```

### 7. Market hours check
```python
import pytz
from django.utils import timezone
now = timezone.now().astimezone(pytz.timezone("Asia/Kolkata"))
is_open = (
    now.weekday() < 5 and
    ((now.hour == 9 and now.minute >= 15) or (10 <= now.hour <= 14) or
     (now.hour == 15 and now.minute <= 30))
)
```

### 8. Weekend/flat market signal result
When `live_pct` is 0 (weekend or market closed), guard against false "DIRECTION WRONG":
```python
_flat_market = abs(live_pct) < 0.05  # weekend or no movement
_direction_correct = (
    not _flat_market and (
        (_sig_dir == "PE" and live_pct < -0.05) or
        (_sig_dir == "CE" and live_pct >  0.05)
    )
)
```

### 9. Celery task naming
Tasks are named as `{app_name}.{task_name}` — e.g., `autotrade.monitor_positions`.
The `name=` kwarg in `@shared_task` must match what's in `CELERY_BEAT_SCHEDULE`.

### 10. Daphne process management
```bash
# Use fuser, not pkill (pkill can silently fail)
fuser -k 8002/tcp 2>/dev/null
sleep 1
nohup venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &
```

---

## Subscription Tiers

Source of truth: `accounts/views.py` → `PLAN_PRICES` (Razorpay amounts).

| Plan | Price | Notes |
|---|---|---|
| Free | ₹0 | Limited signals, option chain |
| Daily | ₹299/day | Pro features for a day |
| Monthly | ₹2,999/mo | All signals, Telegram, Sniper, Safety, AutoTrade |
| Yearly | ₹27,999/yr | Same as Monthly |
| Lifetime | ₹44,999 once | Same as Monthly |
| Legacy starter/pro/institutional | various | Kept for existing subscribers |

**Telegram alerts** (`accounts/telegram_access.py`): a chat is linked only through the one-time deep link started from the logged-in site (Profile → Connect Telegram); private chats only; one Telegram chat per account; alerts go only to linked chats of users with an active plan who left Telegram + signal alerts on. The bot ignores everyone else.

Subscription model: `accounts.Subscription` — `is_pro` property checks plan + status + expiry.

---

## AutoTrade Risk Controls

1. **Paper Mode** — Default for all new users. No real orders.
2. **Daily Loss Limit** — Stops trading for the day when hit (default ₹3,000)
3. **Max Open Trades** — Never hold more than N simultaneous positions (default 2)
4. **Margin Check** — Verifies `available_margin >= entry_price × qty × 1.25` before ordering
5. **SL Order Placed Immediately** — Upstox SL-Limit sell order placed right after BUY
6. **EOD Force-Close at 3:28 PM** — All F&O positions are intraday MIS, auto-squared by 3:20 PM
7. **Per-User Isolation** — Each user's token, orders, and P&L are completely separate

---

## Logs & Debugging

```bash
# Django/Daphne
tail -f /tmp/daphne.log

# Celery workers + tasks
tail -f logs/celery.log

# Check today's signals
venv/bin/python manage.py shell -c "
from accounts.models import TradeSignal
from django.utils import timezone
sigs = TradeSignal.objects.filter(generated_at__date=timezone.now().date()).order_by('-generated_at')[:5]
for s in sigs:
    print(s.generated_at.strftime('%H:%M'), s.index, s.direction, s.outcome, s.pnl_pct)
"

# Check 30-day NIFTY signal stats
venv/bin/python manage.py shell -c "
from accounts.models import TradeSignal
from django.utils import timezone
import datetime
ago = timezone.now() - datetime.timedelta(days=30)
qs = TradeSignal.objects.filter(index='NIFTY', generated_at__gte=ago)
total = qs.count()
wins = qs.filter(outcome__in=['WIN_T1','WIN_T2']).count()
print(f'Total: {total}, Wins: {wins}, Win rate: {wins/total*100:.1f}%' if total else 'No signals')
"

# Check Upstox auth status
venv/bin/python manage.py shell -c "from optionchain.upstox import is_authenticated; print(is_authenticated())"

# Check AutoTrade profile
venv/bin/python manage.py shell -c "
from autotrade.models import AutoTradeProfile
for p in AutoTradeProfile.objects.all():
    print(p.user.username, p.enabled, p.paper_mode, p.daily_pnl)
"

# Reset stuck BacktestRun
venv/bin/python manage.py shell -c "
from marketdata.models import BacktestRun
BacktestRun.objects.filter(status='RUNNING').update(status='FAILED', error_msg='Manual reset')
"

# Run backtest manually
venv/bin/python manage.py shell -c "
from accounts.tasks import run_single_backtest
t = run_single_backtest.delay('NIFTY', 90)
print('Task:', t.id)
"

# Check backtest results
venv/bin/python manage.py shell -c "
from marketdata.models import BacktestRun
for r in BacktestRun.objects.filter(status='DONE').order_by('-run_date')[:5]:
    print(r.index, r.period_days, r.total_trades, r.accuracy_pct, r.data_quality)
"
```

---

## Safe Implementation Protocol

> These rules apply in every session. They are duplicated from `IMPLEMENTATION_PLAN.md` so new sessions always see them.

1. **Read before touching.** Always read target files before editing — understand what exists.
2. **Smallest change.** Make the minimal change that solves the problem. No collateral cleanup.
3. **No scope creep.** Touch only what the task requires. Never add unrelated features.
4. **Verify after change.** Run `manage.py check` and the relevant tests after every edit.
5. **Schema = approval gate.** Any new model or migration requires explicit user approval before running `makemigrations`.
6. **One module at a time.** Implement → test → commit → wait for approval → next module.
7. **Never duplicate.** Before writing any logic (indicator, calculator, service), grep the codebase to confirm it doesn't already exist.
8. **Never modify production APIs** unless the task explicitly requires it. Prefer adding new endpoints over changing existing ones.
9. **Backward compatibility.** Never rename or remove public functions/models that existing code imports.
10. **Explain design decisions.** Always state WHY before implementing HOW.

---

## Files NOT to Edit

- `db.sqlite3` — use Django shell/admin for data changes
- `venv/` — virtual environment
- `staticfiles/` — collected static files (run `collectstatic`)
- `frontend/dist/` — built React output
- `celerybeat-schedule` — Celery beat state file

---

## Deployment Notes

- **Production**: Switch `DATABASE_URL` to PostgreSQL, `DEBUG=False`, use Daphne behind nginx
- **Render.com**: `render.yaml` is configured for cloud deploy
- **Static files**: `whitenoise` serves them in production
- **ASGI**: Use Daphne (not gunicorn) for WebSocket support
- **Redis**: Required for Celery + Django cache + Channels
