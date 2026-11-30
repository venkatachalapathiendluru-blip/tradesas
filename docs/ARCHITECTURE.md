# TradeAssist Pro — Architecture

Single source of truth for *what lives where*. Operational how-to (start/stop, gotchas,
F&O constants) is in `CLAUDE.md`; feature status is in `docs/reference/FEATURE_INVENTORY.md`.

## 1. Runtime topology

| Process | Entry point | Port | Started by |
|---|---|---|---|
| Django + Channels (ASGI) | `trading_assistant.asgi:application` via Daphne | 8002 | `start_trading.sh` |
| FastAPI (high-perf endpoints) | `run_fastapi.py` → `fastapi_app/main.py` | 8003 | `start_trading.sh` |
| Celery worker + beat | `celery -A trading_assistant worker -B` | — | `start_trading.sh` / `start_celery.sh` (Celery only) |
| React dev server | `frontend/` (Vite) | 5173 | `start_trading.sh` |
| Redis | cache, Celery broker, Channels layer | 6379 | `start_trading.sh` |

Python env is `venv/` (not `.venv/`). Beat schedule lives in `trading_assistant/settings.py`
(`CELERY_BEAT_SCHEDULE`). Process-start policy (which process may start feeds/pollers) is in
`startup_context.py`.

## 2. Request / data flow

```
Upstox WS + REST ─► optionchain (cache, quote provenance) ─┐
Angel One / yfinance / NSE feeds ─► marketdata (indicators) ┤
                                                            ▼
                          marketdata.master_signal_engine (scoring, candidate)
                                                            ▼
                     accounts.signal_engine.generate_signals_now  ── persists TradeSignal
                          │            │              │
                          ▼            ▼              ▼
                  autotrade (paper/live)   copytrade   strategy/webhooks
                          │
                 broker adapters (Upstox, Dhan…) ─► SL/target monitor ─► exit
                          │
        mbie / cai / knowledge  (shadow intelligence + learning; advisory only)
```

`accounts.TradeSignal` is the canonical signal record. Secondary producers
(`marketdata.secondary_signal_tasks`, `optionchain.signal_engine_v2`, `sniper`,
`option_reversal`) must not be assumed to feed AutoTrade — check each one's consumer first.

## 3. Django apps (all in `INSTALLED_APPS`)

| App | Responsibility |
|---|---|
| `accounts` | Users, subscriptions (Razorpay), Telegram/SMS/email, **`TradeSignal` + signal engine**, outcome resolution |
| `autotrade` | Order execution: profiles, risk checks, paper/live orders, broker adapters, trailing SL, EOD close, futures runner |
| `marketdata` | Market data hub: indicators, safety score, patterns, backtest, AI chat/analyst, night plan, daily-setup view (largest app) |
| `optionchain` | Live option chain, Upstox/AngelOne providers, WS ticks, in-memory cache |
| `option_reversal` | PRI reversal signals, reliability engines |
| `sniper` | Sniper entry levels; `sniper/intraday/` is the intraday state-machine strategy (spec: `docs/reference/INTRADAY_SNIPER_STRATEGY_SPEC_2026-09-24.md`) |
| `traps` | SMC / trap detector, CVD, GEX, footprint, big-move scanner |
| `strategy` | User strategy builder, condition engine, algo/deployment engine, backtesters, plugins |
| `copytrade` | Follow verified traders; consumes `TradeSignal` |
| `portfolio` | Portfolio P&L views/models |
| `publicapi` | Bearer-token REST API `/api/v1/` |
| `mbie` | Market Behavior & Intelligence Engine: canonical MarketState, similarity, patterns, LangGraph orchestration, realtime AI |
| `knowledge` | Knowledge RAG (chunking, ingestion, retrieval) used by mbie |
| `cai` | Continuous AI Improvement loop (NVIDIA NIM + Ollama), audits, dashboard |
| `dashboard` | Dashboard + Trade Now views (thin) |

## 4. Non-app packages

| Path | Purpose |
|---|---|
| `trading_assistant/` | Settings, root URLs, ASGI, Celery config |
| `fastapi_app/` | Separate FastAPI service (routers, schemas) — started by `start_trading.sh` |
| `backtesting/` | Walk-forward runner, metrics, reports (imported by marketdata/accounts) |
| `analytics/` | Orderflow validation helper |
| `frontend/` | React 19 + Vite + TS SPA (`/app/*`); build output `frontend/dist/` |
| `nginx/`, `Dockerfile`, `docker-compose.yml`, `render.yaml` | Deployment |
| `tests/` | Central pytest suite (`pytest.ini`: `tests/test_*.py`) |
| `scripts/` | Tunnel/daphne helper scripts |
| `docs/` | This file and `docs/reference/` (living docs only) |

## 5. Conventions

- New logic goes in the owning app above; grep before adding (`CLAUDE.md` → Safe Implementation Protocol).
- Lot sizes: `marketdata.IndexConfig` via `get_index_config()`, not new hardcoded dicts.
- Point-in-time audit/verification reports are **not** kept in the repo root; they belong in git history
  or an external archive, not beside the code.
