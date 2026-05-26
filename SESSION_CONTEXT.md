# Trading Assistant — Session Context & Handoff Doc

**Last updated:** 2026-05-23  
**Python runtime:** `/usr/bin/python3.11` (system venv at `venv/` has broken shared libs — do NOT use it)  
**Run server:** `/usr/bin/python3.11 manage.py runserver`  
**DB:** SQLite (`db.sqlite3`), 4 migrations applied (`0001`–`0004` in `accounts/`)

---

## What This Project Is

A Django SaaS for Indian F&O option traders. Targets NIFTY, BANKNIFTY, SENSEX.  
**₹99/month** subscription. UI styled after TradingView + Groww + Zerodha Kite.  
Primary URL entry: `/signals/` — the main product page.

---

## App Structure

| App | Purpose |
|-----|---------|
| `accounts` | Auth (Google OAuth + Razorpay), signals, performance, strategy builder |
| `marketdata` | Market monitor, news, FII/DII, daily trade setup, option chain |
| `optionchain` | Option chain with live data + Greeks |
| `option_reversal` | Reversal signal detection |
| `sniper` | Sniper-style entry signals |
| `trade_plans` | Near-expiry trade prediction, pattern insights, daily insights |
| `dashboard` | Trade now view |

---

## Key URLs

```
/signals/                    → Main signal feed (NIFTY/BANKNIFTY/SENSEX tabs)
/performance/                → Analytics: win rate, trap breakdown, 7-day chart
/strategy-builder/           → Option strategy payoff builder (canvas)
/backtest/                   → Strategy backtester
/pricing/                    → ₹99/mo Razorpay subscription page
/profile/                    → User profile + subscription status
/dashboard/                  → Main dashboard
/api/live-ltp/               → Live LTP JSON
/api/groww-chain/            → Groww option chain JSON
/api/signal-count/           → Today's HIGH signal count + latest signal (bell)
/option_chain/               → Option chain with Greeks toggle
/marketdata/                 → Market monitor, news, FII/DII
/option-reversals/           → Reversal signals
/market-intelligence/trade-plans/     → Near-expiry trade plans
/market-intelligence/pattern-insights/ → Pattern insights
/market-intelligence/daily-insights/  → Daily insights
```

---

## Database Models (`accounts/models.py`)

### UserProfile
- `user` (OneToOne), `google_id`, `avatar_url`, `phone`, `created_at`

### Subscription
- `user` (OneToOne), `plan` (free/pro), `razorpay_subscription_id`, `is_active`, `valid_until`

### TradeSignal
- `index` (NIFTY/BANKNIFTY/SENSEX)
- `signal_type` (CE/PE)
- `direction` (BUY/SELL)
- `confidence_score` (0–100)
- `entry_price_low/high`, `stop_loss`, `target_1/2/3`
- `lot_size` (75/30/10)
- `r_r_ratio`
- `reason` (text, 7-component explanation)
- `outcome` (PENDING/WIN/LOSS/EXPIRED)
- `pnl_points`, `resolved_at`
- `trap_type` (STOP_HUNT/BULL_TRAP/BEAR_TRAP/NEWS_IMPACT/OI_WALL/IV_CRUSH/MAX_PAIN — added in 0003)
- `failure_reason` (text — added in 0003)
- `event_risk` (label string — added in 0003)
- `generated_at`, `valid_until`

### MarketEvent (added in 0003)
- `date`, `event_type`, `title`, `severity` (HIGH/MEDIUM/LOW)
- `expected_bias`, `actual_nifty_move_pct`, `notes`, `created_at`
- 60+ events seeded for 2026 (RBI MPC ×6, US Fed ×8, CPI/NFP monthly, F&O expiries)

---

## Signal Engine (`accounts/signal_engine.py`)

8-component scoring system (0–100 confidence):

1. **RSI** — overbought/oversold via yfinance 1h data
2. **MACD** — momentum crossover
3. **Bollinger Bands** — mean reversion
4. **Volume** — above/below 20-period avg
5. **OI + PCR** — put-call ratio from option chain
6. **VIX zone** — India VIX (fear/greed) adjustment
7. **Time factor** — market session quality (first 30m / last 30m penalised)
8. **Event risk** — MarketEvent calendar penalty (added in latest sessions)

Key functions:
- `generate_signals_now()` — called by Celery every 15 min during market hours
- `_compute_signal(index)` → returns dict with all signal fields
- `_already_generated(index, direction, score)` — deduplication
- `get_india_market_status()` — handles holidays, weekends, off-hours

---

## Trap Detection (`accounts/market_events.py`)

Called at 3:35 PM daily on LOSS signals:

| Trap Code | Detection Method |
|-----------|-----------------|
| `STOP_HUNT` | yfinance 5m candles — wick > 2.5× body AND > 0.25% spot with recovery |
| `BULL_TRAP` | CE signal + PCR < 0.65 (call side overwhelmed) |
| `BEAR_TRAP` | PE signal + PCR > 1.45 |
| `OI_WALL` | Signal strike at max call/put OI concentration |
| `IV_CRUSH` | Expiry day signal where IV collapse erodes premium |
| `MAX_PAIN` | Within 3 days of expiry, spot pulled toward max pain |
| `NEWS_IMPACT` | MarketEvent table lookup for same date |

Key functions:
- `get_today_event_risk(check_date)` → `{has_event, severity, label, score_penalty, advice}`
- `detect_trap_type(sig)` → `(trap_code, explanation_text)`
- `seed_2026_events()` — idempotent seeder (run via `python manage.py seed_market_events`)

---

## Celery Tasks (`accounts/tasks.py`)

| Task | Schedule | Purpose |
|------|----------|---------|
| `generate_trade_signals` | Every 15 min (market hours) | Runs signal engine for all 3 indices |
| `resolve_signal_outcomes` | 3:35 PM daily | Marks WIN/LOSS, runs trap detection on LOSS |
| `cleanup_old_signals` | Weekly | Deletes signals older than 30 days |
| `morning_email_digest` | 8:30 AM weekdays | Sends daily signal summary email |
| `send_telegram_alerts` | On new HIGH signal | Pushes to Telegram bot |
| `_record_event_move` | Called inside resolve | Writes actual Nifty move to MarketEvent |

---

## Option Greeks (`optionchain/services.py`)

Black-Scholes implementation:
- `_bs_price(S, K, T, r, sigma)` → `(ce_price, pe_price, atm_iv)`
- `_bs_greeks(S, K, T, r, sigma)` → `{ce_delta, pe_delta, gamma, ce_theta, pe_theta, vega}`
- `_norm_cdf(x)`, `_norm_pdf(x)` — standard normal helpers
- Greeks wired into `_build_synthetic_chain()` — every chain row has delta/gamma/theta/vega
- Frontend toggle: "Show Greeks" button in option_chain.html shows/hides `.grk` columns

---

## IV Rank & Expected Move (`accounts/views.py`)

`_get_iv_rank(index)` returns:
- `current_vix` — latest India VIX
- `iv_rank` — (current - 52wk_low) / (52wk_high - 52wk_low) × 100
- `iv_pctile` — % of past-year days where VIX < current
- `iv_zone` — EXTREME_FEAR / HIGH_FEAR / ELEVATED / NORMAL / LOW / VERY_LOW
- `iv_advice` — human-readable strategy recommendation
- `exp_move` — spot × (VIX/100) × √(DTE/365) [1σ expected move]
- `exp_move_up`, `exp_move_dn` — absolute breakeven prices
- `spot`, `dte` — current spot and days to expiry

Displayed in signals.html as gauge widget + Expected Move card.

---

## Frontend Pages

### signals.html (main product page)
- Index tabs: NIFTY / BANKNIFTY / SENSEX
- IV Rank gauge (color-coded: red=extreme, yellow=elevated, green=low)
- IV Percentile card
- Expected Move card (±pts, breakeven prices, 68% confidence)
- TradingView chart widget (5m default, interval buttons: 1m/5m/15m/1h)
- Signal cards: entry range, SL, targets, R:R, confidence, reason tags
- Inline Lot Calculator per signal (capital + risk% → max lots)
- Notification bell (polls `/api/signal-count/` every 3 min, shows red badge)
- PWA install banner (dismissible, stored in localStorage)
- Nav links: Performance, Strategy Builder

### performance.html
- Stat cards: total signals, win rate, avg PnL, event risk count
- Trap breakdown bar chart (JS canvas)
- 7-day daily win rate chart
- Per-index stats table
- 14-day upcoming event calendar (color by severity)
- Loss post-mortem table with failure reasons
- Trap avoidance educational guide (6 cards)

### strategy_builder.html
- Index + spot + DTE + IV inputs
- 8 preset strategy buttons (Long Call, Long Put, Bull Call Spread, Bear Put Spread, Iron Condor, Straddle, Strangle, Covered Call)
- Legs editor: add/remove legs, BUY/SELL toggle, type, strike, premium, lots
- HTML Canvas payoff diagram (profit fill, breakeven markers, strike/spot lines)
- Metrics: Max Profit, Max Loss, Breakeven(s), Net Premium, R:R, Prob of Profit
- Client-side Black-Scholes (`bsPrice()`, `normCDF()`)

### option_chain.html (in optionchain app)
- Live option chain for NIFTY/BANKNIFTY/SENSEX
- Greeks columns (hidden by default, "Show Greeks" toggle): CE Δ, CE Θ/d, Vega, PE Δ, PE Θ/d, Γ
- Greeks explainer legend

---

## PWA Setup

- `accounts/static/manifest.json` — name, icons, shortcuts (NIFTY Signals, Strategy Builder, Performance)
- PWA meta tags in signals.html `<head>`
- `beforeinstallprompt` banner with install/dismiss
- `installPWA()` / `dismissPWA()` functions

---

## Python Environment Note

**CRITICAL:** The project venv (`venv/` and `.venv/`) has a broken shared library:
```
unexpected reloc type 0x00001007
```
Always use: `/usr/bin/python3.11`

Required packages (installed to `~/.local/lib/python3.11/`):
```
django celery python-dotenv pandas yfinance joblib ta holidays
redis razorpay textblob feedparser newspaper3k lxml_html_clean
Pillow beautifulsoup4
```

If a new `ModuleNotFoundError` appears: `/usr/bin/python3.11 -m pip install <package>`

---

## Migration State

```
accounts/migrations/
  0001_initial.py               — UserProfile, Subscription, TradeSignal base
  0002_outcome_tracking.py      — outcome, pnl_points, resolved_at fields
  0003_trap_analysis_and_market_events.py  — trap_type, failure_reason, event_risk + MarketEvent
  0004_...                      — index rename + field adjustments (auto-generated)
```

All 4 applied. Run `manage.py migrate` to check.

---

## Known Issues / Watch Out

1. **Razorpay keys** — must be in `.env`: `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`
2. **Google OAuth** — needs `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` in `.env`
3. **Celery** — requires Redis running. For local dev without Redis, tasks won't auto-run.
4. **yfinance rate limits** — heavy use during market hours may get throttled; `_get_iv_rank()` has try/except fallback to `_iv_defaults()`
5. **`newspaper3k` + lxml** — requires `lxml_html_clean` separately installed (lxml changed API)
6. **TradingView widget** — free/public widget; uses NSE:NIFTY, NSE:BANKNIFTY, BSE:SENSEX symbols

---

## What Was Built (Chronological)

### Phase 1 — Core SaaS + Signal Engine
- Google OAuth login, Razorpay ₹99/mo subscription
- 7-component signal engine for NIFTY/BANKNIFTY/SENSEX
- Signal cards with entry/SL/targets
- Market hours gate (no signals on weekends/holidays/off-hours)

### Phase 2 — UI Redesign (TradingView/Groww/Kite style)
- Dark theme (#131722 background, #1e2130 cards)
- Tabbed index selector
- Signal confidence score display
- Lot size info per index (NIFTY=75, BANKNIFTY=30, SENSEX=10)

### Phase 3 — Trap Detection + Failure Analysis
- `MarketEvent` model + 60+ 2026 events seeded
- 8th signal component: event risk penalty
- Post-mortem: STOP_HUNT, BULL_TRAP, BEAR_TRAP, NEWS_IMPACT, OI_WALL, IV_CRUSH, MAX_PAIN
- `trap_type` + `failure_reason` written to LOSS signals at 3:35 PM daily
- Performance Analytics page (`/performance/`)

### Phase 4 — Competitor Feature Parity (TradingView/Sensibull/Kite)
- **Option Greeks** (Δ/Γ/Θ/Vega) in option chain with toggle
- **TradingView chart** widget in signals page
- **IV Rank + IV Percentile** gauge widget
- **Expected Move** indicator (1σ, ±pts, breakeven prices)
- **Strategy Builder** with payoff diagram + 8 presets (`/strategy-builder/`)
- **Position Sizing Calculator** inline on each signal card
- **PWA** manifest + install banner
- **Notification bell** with badge (polls signal count API every 3 min)

---

## Suggested Next Features

These are ideas for future sessions (not started):

1. **Telegram bot integration** — send HIGH signals to subscribed users via Telegram
2. **Paper trading journal** — let users log their own trades against signals
3. **Signal accuracy leaderboard** — show public stats (no user data) to build trust
4. **Admin dashboard** — subscriber count, revenue, daily signal stats
5. **Email digest** — morning email at 8:30 AM with day's setup (Celery task exists, template missing)
6. **Multi-language** — Hindi UI option (large TAM in tier-2/3 cities)
7. **Mobile app** — PWA is ready; push notifications need a service worker
8. **Backtester improvements** — currently basic; add walk-forward, Monte Carlo
9. **Option strategy scanner** — scan all strikes for best risk/reward setup automatically
10. **Alerts** — price/signal alerts via WebSocket (channels app is installed but not wired)
