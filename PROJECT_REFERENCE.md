# TradeAssist Pro — Project Reference
> **Last Updated:** 2026-06-30 | **Version:** Production  
> The single source of truth for any developer or AI session starting fresh on this project.

---

## 1. What This Product Is

**TradeAssist Pro** is an Indian F&O (Futures & Options) **option-buyer signal platform** built as a multi-user SaaS. It targets retail intraday traders in India who buy NIFTY, SENSEX, and BANKNIFTY weekly options.

**Core value:** Generate live CE/PE trade signals every 5 minutes during market hours, score them A+–D for quality, and optionally auto-execute them via a connected Upstox broker account.

**Target users:** Indian retail F&O traders, primarily option buyers, who want signal guidance and automated execution without building their own system.

**Monetization:**
- ₹999/mo · ₹2,999/mo · ₹24,999/mo subscription tiers (Razorpay recurring)
- ₹299 Day Pass (one-time)
- API access for algo traders
- Referral system: ₹50 credit per referred user

**Live server:** `http://127.0.0.1:8002` (development) · Production via Render.com + ngrok

---

## 2. Tech Stack

| Layer | Technology | Version |
|-------|-----------|---------|
| Web server | Daphne ASGI | 4.0 |
| Framework | Django | 4.2.11 |
| Database (dev) | SQLite | — |
| Database (prod) | PostgreSQL | — |
| Cache / Message broker | Redis | 6379 |
| Task queue | Celery + django-celery-beat | 5.3.4 |
| WebSockets | Django Channels | 4.0 |
| High-perf API | FastAPI (skeleton, unused) | 0.115 |
| Frontend | React 19 + Vite + TypeScript | — |
| State management | Zustand | — |
| Charts | lightweight-charts (TradingView) | — |
| Primary data | Upstox v2 API (OAuth2 daily) | — |
| Fallback data | yfinance + Black-Scholes | — |
| Payments | Razorpay | 2.0.1 |
| Telegram alerts | python-telegram-bot | — |
| Error tracking | Sentry | 2.22.0 |
| AI providers | Claude / Gemini / OpenAI / DeepSeek | — |
| Tests | pytest + pytest-django | 697 tests |
| CI/CD | GitHub Actions | — |
| Deploy | Render.com + render.yaml | — |
| Tunnel | ngrok | — |

---

## 3. Project Structure

```
trading_assistant/
├── accounts/           ← SaaS core: auth, signals, subscriptions, Telegram, billing
├── autotrade/          ← Order execution engine: paper + live Upstox orders
├── backtesting/        ← Walk-forward runner, Sharpe, expectancy, metrics
├── copytrade/          ← Copy trading (resolution task done; leaderboard template exists)
├── dashboard/          ← Passthrough redirects only (candidate for removal)
├── fastapi_app/        ← Skeleton (not in use — candidate for removal)
├── frontend/           ← React + Vite SPA (/app/* routes), built to frontend/dist/
├── marketdata/         ← Market intelligence hub (views, indicators, AI analyst, backtest engine)
├── nginx/              ← Production nginx config (SSL, WS proxy, rate limiting)
├── option_reversal/    ← PRI reversal signals
├── optionchain/        ← Live option chain (Upstox WS + REST fallback)
├── portfolio/          ← Portfolio P&L, virtual balance
├── publicapi/          ← Bearer-token REST API for external consumers
├── sniper/             ← Sniper entry level calculator
├── strategy/           ← BaseStrategy ABC plugin framework + 4 plugins
├── trade_plans/        ← AI trade plan generator
├── trading_assistant/  ← Django settings, URLs, ASGI, Celery config
└── traps/              ← SMC / CVD / GEX / Order Blocks / Trap detector
```

### Key Files
| File | Purpose |
|------|---------|
| `CLAUDE.md` | Claude Code CLI guide — quick start, gotchas, URL map, F&O constants |
| `FEATURE_INVENTORY.md` | Per-feature status: 144/170 complete (85%) |
| `IMPLEMENTATION_PLAN.md` | All gaps (G-1–G-10 done, GA-1–GA-14 pending) |
| `PROJECT_REFERENCE.md` | **This file** — complete project overview |
| `start_trading.sh` | Start everything: Redis → Daphne → Celery → ngrok |
| `stop_trading.sh` | Stop everything |
| `.github/workflows/ci.yml` | Lint + test on every push/PR |
| `.github/workflows/deploy.yml` | Health-poll deploy to Render on main merge |
| `nginx/nginx.conf` | Production: TLS 1.3, HSTS, WS proxy, rate limiting |

---

## 4. Quick Start

```bash
# Start all services
bash start_trading.sh

# Stop all services
bash stop_trading.sh

# Restart Daphne only (after template changes)
fuser -k 8002/tcp 2>/dev/null; sleep 1
nohup .venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > /tmp/daphne.log 2>&1 &

# Run migrations
.venv/bin/python manage.py makemigrations && .venv/bin/python manage.py migrate

# Run tests
.venv/bin/python -m pytest tests/ -q

# Django shell
.venv/bin/python manage.py shell

# Celery
nohup .venv/bin/celery -A trading_assistant worker -B --loglevel=warning --logfile=logs/celery.log &

# Frontend (dev)
cd frontend && npm run dev
```

> **Critical:** Django uses `cached.Loader` — always restart Daphne after editing any `.html` template.

---

## 5. Complete Feature List (What's Built)

### Signal Engine
- Master signal engine scores NIFTY/SENSEX/BANKNIFTY 0–100 (bull/bear) every 5 min
- Confidence grade A+/A/B/C/D based on score + conditions
- Signal Guard: 10-condition reliability layer (dead zone, expiry protection, max pain penalty)
- Live outcome tracking every 5 min; resolution at 3:35 PM (WIN_T1/WIN_T2/LOSS/EXPIRED)
- 30-day rolling stats (win rate, streak, avg P&L, T2 hits)
- Signal history seeded for demo (59% WR)

### Daily Setup Page (`/marketdata/daily-setup/`)
- Hero trade card: direction badge / strike / entry zone / SL / T1 / T2 / R:R / grade
- 6-gate live conditions checklist (VIX / PCR / Global / DTE / Grade / FII)
- P&L strip per lot (Max Loss / T1 profit / T2 profit in ₹)
- CPR band, Volume Profile chips (POC/VAH/VAL), Orderflow Cockpit, Smart Money chips
- Market Structure (S2/S1/ATM/R1/R2), AI Market Intelligence, Global Context
- Signal history table + prediction tracking stats bar
- Post-market analysis section (after 3:30 PM)
- Trap Detector & Smart Money section (CVD/GEX/Order Blocks)

### Option Chain (`/option_chain/`)
- Live OI heatmap (Indian format K/L), PCR, Max Pain
- ATM-first recommendation with Delta column
- Greeks per strike (Δ/Θ/ν/γ via Black-Scholes)
- Real-time WebSocket feed (Upstox v3)
- WS circuit breaker: trips at 20 failures, Telegram alert every 10 min

### AutoTrade Engine
- Paper mode (default) + live Upstox order execution
- SL order placed immediately after entry
- T1 partial exit (50% at first target)
- Trailing SL: 20% below HWM after T1
- EOD force-close at 3:28 PM (all F&O = intraday MIS)
- Max drawdown circuit breaker: trips at daily_loss_limit OR 15% of ₹1L notional
  - Auto-disables profile, force-closes all positions, Telegram alert to user
- Manual kill switch (user-triggered via UI)
- Per-user P&L isolation
- Execution Guard: fill verification, position reconciliation, SL protection

### Trading Indicators (all in `marketdata/indicators.py`)
EMA · SMA · VWAP · RSI · ATR · Supertrend · MACD · Bollinger Bands · Fibonacci · Pivot Points (Standard/Woodie/Camarilla/CPR) · IV Rank · IV Percentile

### Smart Money Concepts (`marketdata/services/advanced_smc.py`)
HH/HL/LH/LL · BOS · CHoCH · Liquidity Sweep · Order Blocks · Breaker Blocks · Mitigation Blocks · FVG · IFVG · Premium/Discount zones · Supply/Demand zones

### Wyckoff (`marketdata/services/wyckoff_engine.py`)
Accumulation/Distribution phases A/B/C/D · PS · SC · AR · ST · Spring · SOS · LPS · UT · UTAD

### Volume Analysis
- Volume Profile (POC/VAH/VAL/HVN/LVN) — `marketdata/services/volume_profile_engine.py`
- Fixed Range Volume Profile (FRVP) — `marketdata/frvp_engine.py`
- Delta Volume + CVD — `traps/cvd_engine.py` (1-min Celery capture)
- Real-time VPIE from Upstox WebSocket ticks

### Strategy Plugin Framework (`strategy/`)
- `BaseStrategy(ABC)` + `SignalResult` dataclass + `StrategyRegistry` singleton
- 4 registered plugins: Opening Range Breakout · VWAP Cross · Option Buying (master engine wrapper) · Smart Money (SMC 5-confluence)

### AI Layer (`marketdata/services/ai_provider.py`)
- Provider abstraction: Claude / Gemini / OpenAI / DeepSeek / Rule-based fallback
- Switch provider without changing business logic
- Morning Brief Celery task (9:20 AM Mon–Fri)
- AI Chat (`/marketdata/ai-chat/`)
- Market Analyst AI (bull/bear narrative, scenario analysis)
- Trade Readiness Engine (0–100 score, 5 categories)

### Risk Engine
- Position sizing + Kelly Criterion (`autotrade/rms.py`)
- Capital allocation per trade
- Daily loss limit (DB field `daily_loss_limit`) + live enforcement every 60s
- Max drawdown live circuit breaker (15% of ₹1L)
- Trailing stop-loss with HWM tracking
- Partial exits at T1 (50% quantity)

### Backtesting (`/marketdata/backtest/`)
- Tier-1: Real NSE BHAV F&O data (81,664 rows in `HistoricalOptionSnapshot`)
- Tier-2: yfinance + Black-Scholes fallback
- Walk-forward runner (`backtesting/walk_forward.py`)
- Metrics: Sharpe Ratio, Expectancy, Max Drawdown, Win Rate, Avg R:R
- Weekly auto-run (Sunday 6 AM) for NIFTY/SENSEX/BANKNIFTY
- Backfill command: `manage.py backfill_bhav --days N [--force]`

### Portfolio & Trade Journal
- `AutoTradeProfile.daily_pnl` with 11 PM daily snapshot
- Portfolio P&L page with virtual balance simulation
- `TradeNote` model (OneToOne to AutoTrade) with journal APIs
- Journal APIs: `POST /autotrade/journal/save/`, `GET /autotrade/journal/`, `GET /autotrade/journal/<id>/`
- Portfolio Greeks API: `GET /autotrade/api/portfolio-greeks/` (aggregate Δ/Θ/ν/γ)

### SaaS / Billing
- `PricingPlan` DB model (admin-editable pricing)
- Razorpay recurring subscriptions + webhook (activated/halted/cancelled)
- `Coupon` model: flat/pct discounts, max_uses, expiry, `GET /accounts/coupon/validate/`
- `ReferralCode` + `ReferralSignup` (₹50 credit per referral)
- Usage limits via `Subscription.signals_used_today`
- Bearer token API keys (`accounts/models.py:APIToken`)
- `UserAuditLog`: 25 action codes, immutable, hooked into login/logout/payment/kill-switch

### Public API (`/api/v1/`)
- `GET /api/v1/signals/` · `GET /api/v1/market-snapshot/` · `GET /api/v1/option-chain/`
- Rate limiting: 60/120/30 req/hour by IP (`django-ratelimit`)
- Token management: `GET|POST|DELETE /api/v1/token/`

### Notifications
- Telegram: signal alerts, morning brief, drawdown alerts, WS dead-man alerts
- Email: morning digest, EOD report (`accounts/tasks.py`)

### Infrastructure
- CI: `.github/workflows/ci.yml` — flake8 (E9,F7,F821 only) + pytest with Redis service
- CD: `.github/workflows/deploy.yml` — Render health-poll after deploy
- Nightly DB backup at 11 PM (`accounts.db_backup`): SQLite copy or `pg_dump` + gzip, keeps 30 files
- Production nginx: TLS 1.3 + HSTS + WS proxy + static files + rate limiting
- Sentry error tracking

---

## 6. URL Map

| URL | View | Notes |
|-----|------|-------|
| `/` | accounts/views.py | Landing/login |
| `/login/` | accounts/views.py | Login (email or username) |
| `/dashboard/` | dashboard/views.py | Main dashboard |
| `/marketdata/daily-setup/` | marketdata/views.py | **Primary page** — live trade setup |
| `/marketdata/safety/` | marketdata/views.py | Option buyer safety score |
| `/marketdata/backtest/` | marketdata/views.py | NSE BHAV backtest |
| `/marketdata/patterns/` | marketdata/views.py | Candlestick pattern scanner |
| `/marketdata/monitor/` | marketdata/views.py | 3-index market monitor |
| `/marketdata/night-plan/` | marketdata/views.py | Night holding plan (3 PM) |
| `/marketdata/insights/` | marketdata/views.py | Market insights |
| `/marketdata/signal-history/` | marketdata/views.py | Full signal history |
| `/marketdata/0dte/` | marketdata/views.py | 0DTE war room |
| `/marketdata/ai-chat/` | marketdata/ai_chat_views.py | AI chat interface |
| `/option_chain/` | optionchain/views.py | Live option chain |
| `/sniper/dashboard/` | sniper/views.py | Sniper entry levels |
| `/option-reversals/` | option_reversal/views.py | PRI reversal signals |
| `/market-intelligence/trade-plans/` | trade_plans/views.py | AI trade plans |
| `/autotrade/` | autotrade/views.py | AutoTrade dashboard |
| `/autotrade/broker-setup/` | autotrade/views.py | Broker connection |
| `/autotrade/journal/` | autotrade/views.py | Trade journal list |
| `/autotrade/api/portfolio-greeks/` | autotrade/views.py | Portfolio Greeks JSON |
| `/api/v1/signals/` | publicapi/views.py | Public API signals |
| `/api/v1/market-snapshot/` | publicapi/views.py | Public API snapshot |
| `/accounts/coupon/validate/` | accounts/views.py | Coupon preview |
| `/referral/` | accounts/views.py | Referral dashboard |
| `/marketdata/upstox/auth/` | marketdata/views.py | Platform Upstox OAuth |
| `/admin/` | Django admin | Admin panel |
| `/health/` | — | Health check (no auth, no rate limit) |

---

## 7. Key Models

### `accounts.TradeSignal`
```
index, direction (CE/PE/WAIT), confidence (HIGH/MEDIUM/LOW),
confidence_score (0-100), quality_grade (A+/A/B/C/D),
spot, atm, strike, entry_lo, entry_hi, target1, target2, stop_loss,
pcr, vix, is_premium, valid_until,
outcome (PENDING/WIN_T1/WIN_T2/LOSS/EXPIRED),
exit_price, pnl_pct, resolved_at, resolution_note
```

### `accounts.Subscription`
```
user, plan (free/daily/monthly/yearly/lifetime),
status (active/expired/cancelled), active_until,
razorpay_subscription_id, signals_used_today, is_pro (property)
```

### `accounts.UserAuditLog`
```
user (nullable FK), action (25 choices), ip_address, user_agent,
detail (JSONField), success, created_at
UserAuditLog.log(action, user, request, detail) — class method
```

### `accounts.Coupon`
```
code (unique), discount_type (flat/pct), discount_value,
max_uses (0=unlimited), used_count, valid_from/until, applicable_plans, is_active
compute_discount_paise(original_paise) → int
```

### `autotrade.AutoTradeProfile`
```
user (1:1), enabled, paper_mode, lots_per_trade, max_open_trades,
daily_loss_limit, min_confidence, indices, daily_pnl, pnl_reset_date,
kill_switch, kill_switch_reason, upstox_access_token (encrypted)
```

### `autotrade.AutoTrade`
```
user, index, strike, option_type, lots, lot_size, quantity,
buy_order_id, sl_order_id, entry_price, sl_price, target_price, exit_price,
pnl, status (PENDING/OPEN/CLOSED/FAILED), exit_reason (TARGET/SL/MANUAL/EOD/DRAWDOWN_LIMIT),
paper_trade, half_exited, trailing_sl_price, trail_high_water
```

### `autotrade.TradeNote`
```
trade (1:1 AutoTrade), notes, setup_type, grade (A/B/C/D/F),
mistake_type, emotion_state, created_at, updated_at
```

### `marketdata.BacktestRun`
```
index, period_days, run_date, status (PENDING/RUNNING/DONE/FAILED),
total_trades, wins, losses, accuracy_pct, avg_rr, total_pnl_pct,
data_quality ("bhav+BS" | "yfinance+BS"), error_msg
```

### `marketdata.HistoricalOptionSnapshot`
```
date, index, expiry, strike, option_type (CE/PE),
close_price, open_int, chg_in_oi
```
Populated daily at 4:30 PM by `marketdata.tasks.download_nse_bhav`.

### `marketdata.IndexConfig`
```
Single source of truth for lot sizes and strike steps.
Access: from marketdata.models import get_index_config; cfg = get_index_config("NIFTY")
Admin-editable at /admin/marketdata/indexconfig/ — no restart needed.
```

---

## 8. F&O Constants (India 2026)

| Index | Lot Size | Strike Step | Expiry |
|-------|---------|-------------|--------|
| NIFTY 50 | **65** | 50 | Weekly **Tuesday** (SEBI Oct 2024) |
| BANKNIFTY | **30** | 100 | **Monthly** last Tuesday |
| SENSEX | **20** | 100 | Weekly **Thursday** |

> Always confirm at nseindia.com — NSE changed NIFTY lot size 3 times (50→75→65).

---

## 9. Celery Beat Schedule

| Task | Time | What |
|------|------|------|
| `accounts.generate_trade_signals` | 9:00–15:25, every 5 min, Mon–Fri | Signal generation + autotrade trigger |
| `accounts.morning_email_digest` | 9:00 AM Mon–Fri | Morning briefing email |
| `accounts.check_upstox_auth` | 9:00 AM + 9:10 AM Mon–Fri | Telegram alert if not authed |
| `accounts.resolve_signal_outcomes` | 3:35 PM Mon–Fri | WIN/LOSS/EXPIRED resolution |
| `accounts.track_live_signal_outcomes` | 9–15h every 5 min Mon–Fri | Live P&L tracking |
| `accounts.eod_report` | 3:45 PM Mon–Fri | EOD summary |
| `accounts.monitor_trade_alerts` | 9–15h every 2 min | Alert monitoring |
| `accounts.db_backup` | 11:00 PM daily | SQLite copy or pg_dump + gzip |
| `autotrade.monitor_positions` | 9–15h every 1 min | SL/target check + drawdown circuit breaker |
| `autotrade.eod_close_all` | 3:28 PM Mon–Fri | Force-close all F&O positions |
| `autotrade.refresh_instruments` | 8:45 AM Mon–Fri | Upstox instrument cache refresh |
| `marketdata.tasks.download_nse_bhav` | 4:30 PM Mon–Fri | NSE BHAV F&O data download |
| `marketdata.tasks.run_all_backtests` | Sunday 6 AM | Weekly backtest (all 3 indices) |
| `marketdata.analyst_morning_brief` | 9:20 AM Mon–Fri | AI morning brief via ai_provider |
| `marketdata.analyst_warmup_cache` | 9–15h every 10 min | AI analyst cache warmup |
| `traps.capture_orderflow` | 9:15–15:30h every 1 min | CVD/footprint data capture |

---

## 10. Signal Outcome Logic

At 3:35 PM (`accounts.resolve_signal_outcomes`), for each PENDING signal:
- Uses Black-Scholes to compute closing option premium
- `close >= target2` → `WIN_T2`
- `close >= target1` → `WIN_T1`
- `close <= stop_loss` OR `close < entry_lo` → `LOSS`
- Otherwise → `EXPIRED` (didn't hit SL but didn't reach T1 either)

**EXPIRED ≠ LOSS.** P&L on EXPIRED reflects actual premium change.

---

## 11. Upstox Integration

### Platform Data Feed (shared, for option chain)
- Auth: `GET /marketdata/upstox/auth/` → `/marketdata/upstox/callback/`
- Token: `cache.set("upstox_access_token", token, ttl=until_midnight)`
- Must re-auth every morning before 9:15 AM
- Check: `from optionchain.upstox import is_authenticated; print(is_authenticated())`

### Per-User AutoTrade Orders
- Connect: `GET /autotrade/upstox/connect/` → `/autotrade/upstox/callback/`
- Token: `AutoTradeProfile.upstox_access_token` (DB, Fernet-encrypted)

### WebSocket Feed (`optionchain/upstox_ws.py`)
- Subscribes ATM±8 strikes in "full" mode
- Circuit breaker: trips at 20 consecutive failures → disables reconnect loop, Telegram alert every 10 min
- Reconnect strategy: exponential 15s×n up to 120s, then 5 min back-off

---

## 12. AI Provider Abstraction

```python
# marketdata/services/ai_provider.py
from marketdata.services.ai_provider import get_ai_provider

provider = get_ai_provider()   # reads AI_PROVIDER env var
result = provider.analyze_market(context_dict)
result = provider.morning_brief(signals, market_data)
result = provider.explain_decision(signal, rationale)
```

Providers: `claude` | `gemini` | `openai` | `deepseek` | `rules_based` (default fallback)
Set `AI_PROVIDER=claude` in `.env` to switch without changing business logic.

---

## 13. Strategy Plugin Framework

```python
# strategy/base.py
from strategy.base import BaseStrategy, SignalResult, registry
from strategy.plugins import *   # auto-registers all 4 plugins

names = registry.list_names()
# ['Opening Range Breakout', 'VWAP Cross', 'Option Buying (Master Engine)', 'Smart Money (SMC)']

plugin = registry.get("Opening Range Breakout")()
result: SignalResult = plugin.generate_signal(market_data)
if plugin.validate_entry(result, market_data):
    exit_rules = plugin.get_exit_rules(position)
```

Adding a new strategy: subclass `BaseStrategy`, implement `generate_signal()`, `validate_entry()`, `get_exit_rules()`, add `@registry.register`. Import in `strategy/plugins/__init__.py`.

---

## 14. Deployment

### Development
```bash
bash start_trading.sh      # Redis + Daphne + Celery + ngrok
```

### Production (Render.com)
- `render.yaml` is configured
- PostgreSQL + Redis as managed services
- `CONN_MAX_AGE = 60` recommended in settings (GA-9)
- Nginx in front of Daphne: `nginx/nginx.conf`

### Environment Variables
```env
SECRET_KEY=                     # Django secret key
DEBUG=True
SITE_URL=http://127.0.0.1:8002
DATABASE_URL=sqlite:///db.sqlite3

UPSTOX_API_KEY=
UPSTOX_API_SECRET=
UPSTOX_REDIRECT_URI=http://127.0.0.1:8002/marketdata/upstox/callback/

GOOGLE_CLIENT_ID=
GOOGLE_CLIENT_SECRET=

TELEGRAM_BOT_TOKEN=
TELEGRAM_OWNER_CHAT_ID=

RAZORPAY_KEY_ID=
RAZORPAY_KEY_SECRET=
RAZORPAY_WEBHOOK_SECRET=

SMTP_USER=
SMTP_PASSWORD=

AI_PROVIDER=claude              # claude | gemini | openai | deepseek | rules_based
ANTHROPIC_API_KEY=
OPENAI_API_KEY=
GEMINI_API_KEY=
```

---

## 15. Design System

- **Background:** `--bg:#0A0E1A` · **Surface:** `--s1:#101624`
- **Colors:** `--blue:#3B82F6` · `--green:#22C55E` · `--red:#EF4444`
- **Fonts:** Inter (body) · JetBrains Mono (numbers/prices)
- **Pattern:** Dot-grid via `radial-gradient(rgba(59,130,246,.025) 1px, transparent 1px)`
- **Base template:** `marketdata/templates/marketdata/base_trading.html`
- **React:** Tailwind CSS + same CSS variables + Lucide icons

---

## 16. Common Gotchas

**1. Template caching** — Always restart Daphne after `.html` changes.

**2. `{% with %}` evaluates ALL bindings against original context:**
```html
<!-- WRONG -->
{% with d=decision st=d.short_term_trade %}
<!-- RIGHT -->
{% with d=decision st=decision.short_term_trade %}
```

**3. Inline style with duplicate display:**
```html
<!-- WRONG: last wins, so display:none is overridden -->
<div style="display:none;...;display:flex;">
<!-- RIGHT -->
<div id="el" style="display:none;">  <!-- JS sets display:flex -->
```

**4. `|date` filter only works on datetime objects, not strings.** Pre-formatted date strings from views must be output directly: `{{ s.date }}` not `{{ s.date|date:"..." }}`

**5. Option chain cache keys:**
```python
from django.core.cache import cache
cached = cache.get(f"oc:{index.upper()}")     # Redis cache
from optionchain.data_cache import get as dc_get
cached = dc_get(index)                         # separate in-memory cache
```

**6. Market hours check:**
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

**7. IndexConfig is the canonical lot-size source:**
```python
from marketdata.models import get_index_config
cfg = get_index_config("NIFTY")   # {"lot_size": 65, "strike_step": 50, ...}
```

**8. Celery task naming** — `name=` kwarg must match `CELERY_BEAT_SCHEDULE` exactly.

**9. Use `fuser` not `pkill` for Daphne:**
```bash
fuser -k 8002/tcp 2>/dev/null
```

---

## 17. Debugging

```bash
# Daphne / Django logs
tail -f /tmp/daphne.log

# Celery task logs
tail -f logs/celery.log

# Today's signals
.venv/bin/python manage.py shell -c "
from accounts.models import TradeSignal
from django.utils import timezone
sigs = TradeSignal.objects.filter(generated_at__date=timezone.now().date()).order_by('-generated_at')[:5]
for s in sigs: print(s.generated_at.strftime('%H:%M'), s.index, s.direction, s.outcome, s.pnl_pct)
"

# Upstox auth status
.venv/bin/python manage.py shell -c "
from optionchain.upstox import is_authenticated; print(is_authenticated())
"

# AutoTrade profiles
.venv/bin/python manage.py shell -c "
from autotrade.models import AutoTradeProfile
for p in AutoTradeProfile.objects.all():
    print(p.user.username, p.enabled, p.paper_mode, p.daily_pnl)
"

# Trigger manual backup
.venv/bin/python manage.py shell -c "
from accounts.tasks import db_backup; print(db_backup())
"

# Reset stuck backtest
.venv/bin/python manage.py shell -c "
from marketdata.models import BacktestRun
BacktestRun.objects.filter(status='RUNNING').update(status='FAILED', error_msg='Manual reset')
"
```

---

## 18. Everything Built (Chronological Summary)

### Phase 1 — Foundation (May 2026)
- Django project setup, Celery, Redis, Upstox OAuth2 integration
- Signal engine v1 (EMA/RSI/PCR scoring)
- Basic option chain page

### Phase 2 — Signal Quality (May 2026)
- Master signal engine v2 (0–100 bull/bear scores, A+–D grade)
- Signal outcome resolution (WIN_T1/WIN_T2/LOSS/EXPIRED) at 3:35 PM
- Quality grade system and confidence scoring
- AI coach and premium velocity tracking

### Phase 3 — Platform Build (May 2026)
- LOT_MAP consolidation → `marketdata.IndexConfig` DB model
- Black-Scholes deduplication (one canonical `bs_price`)
- Structured JSON logging
- Greeks display on option chain (Δ/Θ/ν/γ)
- 0DTE War Room (`/marketdata/0dte/`)
- AI Trading Analyst chat (`/marketdata/ai-chat/`)
- Security hardening: CSRF, rate limiting, DB indexes, N+1 fixes

### Phase 4 — AutoTrade & SaaS (May–Jun 2026)
- AutoTrade engine: paper + live Upstox orders
- T1 partial exit + trailing SL
- Razorpay subscription integration (₹99/mo → ₹999/mo → current tiers)
- StrykeX algo marketplace: 46 pre-built algos, 5-step wizard, My Algos
- Portfolio P&L, virtual balance, multi-algo deployment
- React frontend: 12 /app/* pages (Signals, Chain, Safety, etc.)

### Phase 5 — Smart Money & Analytics (Jun 2026)
- Smart Money: CVD, GEX, Order Blocks, FVG, Breaker Blocks (`traps/` app)
- Market Structure Engine (BOS, CHoCH, HH/HL)
- VPIE (real-time Volume Profile from Upstox WS)
- Institutional Data Engine (FII/client/pro OI scoring)
- Trade Readiness Engine (0–100 composite score)
- Market Analyst AI (Claude/Gemini/OpenAI/DeepSeek abstraction)
- NSE BHAV download + 81,664 rows populated
- Walk-forward backtesting engine

### Phase 6 — Production Hardening (Jun 2026)
- Signal Guard (10-condition reliability layer)
- Execution Guard (fill verification, position reconciliation)
- Hero Card Upgrade (CPR, FRVP, Orderflow Cockpit, Smart Money chips)
- Live Trading Audit: 30/30 URLs verified working
- 46 algos seeded, email login fixed
- Algo activation 5-step wizard
- Positions Cockpit (5s LTP poll, SL/target adjust, exit all)
- Manual order helper on daily-setup page
- Subscription gating (`preview_for_non_pro` decorator)
- Signal history seeded (59% WR for demo)
- Pricing restructure: ₹499→₹999→₹2,999→₹24,999 tiers
- `PricingPlan` DB model (admin-editable)
- Events Calendar (32 events seeded)
- Elite UI design system v3

### Phase 7 — CTO Gap Closure (Jun 30, 2026)
- **G-1:** CI/CD GitHub Actions (lint + pytest + deploy)
- **G-2:** FEATURE_INVENTORY.md (154 features, 90% complete)
- **G-3:** BaseStrategy ABC + 4 plugins (ORB, VWAP, Option Buying, SMC)
- **G-4:** Nginx production config (TLS 1.3, WS proxy, HSTS, rate limiting)
- **G-5:** Nightly DB backup at 11 PM (SQLite + PostgreSQL)
- **G-6:** NSE BHAV download fix (7-day lookback, holiday handling)
- **G-7:** Coupon/promo code system (flat/pct, checkout integration)
- **G-8:** UserAuditLog (25 action codes, immutable, compliance trail)
- **G-9:** Max drawdown circuit breaker (live, every 60s, auto-kill + Telegram)
- **G-10:** WS circuit breaker (20-failure trip, dead-man alert)

---

## 19. What Remains (Priority Order)

### High Priority
*(None — all High items from both audits are done)*

### Medium Priority
| ID | Feature | Effort |
|----|---------|--------|
| GA-1 | Wyckoff Strategy Plugin (`strategy/plugins/wyckoff.py`) | S |
| GA-2 | OI 4-Quadrant pattern engine (Long/Short Build-up, Long/Short Unwinding) | M |
| GA-3 | AI EOD Summary Celery task (3:45 PM, Telegram to Pro users) | S |
| GA-4 | AI Trade/Loss Explanation endpoint (`/autotrade/trade/<id>/explain/`) | M |
| GA-5 | Trade Journal UI page (APIs done, template missing) | M |
| GA-8 | Max Pain deduplication (4 → 1 canonical function) | M |
| GA-9 | PostgreSQL `CONN_MAX_AGE=60` (critical before prod under load) | S |
| GA-10 | Test coverage in CI (`pytest-cov`, 40% floor) | S |

### Low Priority
| ID | Feature | Effort |
|----|---------|--------|
| GA-6 | Portfolio Greeks widget on dashboard | S |
| GA-7 | Strategy comparison in backtesting | M |
| GA-11 | User login 2FA/TOTP | L |
| GA-12 | Retire dead `accounts/signal_engine.py` | S |
| GA-13 | T-shirt sizing in roadmap | S |
| GA-14 | *(Done — Safe Protocol now in CLAUDE.md)* | — |
| — | Copy trading leaderboard linked in nav | S |
| — | Trade Journal — credit redemption at checkout | M |
| — | Webhook outbound (signal events to external systems) | M |
| — | Payoff diagram | M |
| — | MTM P&L chart (intraday) | M |
| — | Multi-tenant organizations | XL |
| — | 0DTE War Room live (fully operational) | L |

---

## 20. Test Suite

```bash
.venv/bin/python -m pytest tests/ -q          # 695 tests, ~14s
.venv/bin/python -m pytest tests/ -k "signal" # run only signal tests
.venv/bin/python manage.py check              # system check (0 issues)
```

Test files: `tests/test_signal_engine.py`, `tests/test_backtest.py`, `tests/test_indicators.py`, `tests/test_strategy.py`, `tests/test_autotrade.py`, etc.

**Note:** No coverage report yet (GA-10). Estimated ~45% by file count.

---

## 21. Files That Must NEVER Be Edited Directly
- `db.sqlite3` — use Django shell or admin
- `.venv/` — virtual environment
- `staticfiles/` — run `collectstatic`
- `frontend/dist/` — run `npm run build`
- `celerybeat-schedule` — Celery beat state file
- `backups/` — automated DB backups (gitignored)

---

## 22. Safe Implementation Protocol

Before any code change, follow this in order:
1. Read the target file(s) before touching them
2. Make the smallest possible change
3. Never add features beyond what the task requires
4. Run `manage.py check` and tests after every change
5. Schema changes (migrations) require explicit approval before `makemigrations`
6. One module at a time: implement → test → commit → wait for approval
7. Never duplicate existing logic — grep first
8. Never modify existing APIs unless required — add new endpoints instead
9. Maintain backward compatibility — never rename/remove imported symbols
10. Explain WHY before HOW
