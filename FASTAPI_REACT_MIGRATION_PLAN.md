# FastAPI + React Migration Plan

Goal: move TradeAssist/StrykeX to a faster, cleaner stack where FastAPI owns all backend APIs, background orchestration, WebSockets, and broker execution, while React owns the full user interface.

This is not a cosmetic rewrite. Django currently owns auth, ORM models, admin, templates, Celery schedules, Channels WebSockets, billing, signal persistence, broker profile state, and most business workflows. The safe migration path is to move high-value runtime paths first, then retire Django once replacement coverage is complete.

## Target Architecture

```
React SPA
  |
  | HTTP + WebSocket
  v
FastAPI API Gateway
  |
  |-- Auth + subscriptions
  |-- Market data APIs
  |-- Signal engine APIs
  |-- Autotrade APIs
  |-- Public API v1/v2
  |-- WebSocket streams
  |
  v
Service Layer
  |
  |-- signal_engine
  |-- marketdata
  |-- optionchain
  |-- autotrade
  |-- risk
  |-- billing
  |-- notifications
  |
  v
PostgreSQL + Redis + Task Queue
```

Recommended runtime:

- Backend: FastAPI + Pydantic v2 + SQLAlchemy 2.0 or SQLModel.
- Database: PostgreSQL only. Drop SQLite for app runtime.
- Cache/stream: Redis for live market cache, rate limits, pub/sub, locks.
- Background work: keep Celery initially, then optionally move to Dramatiq/Arq only after parity.
- Frontend: React + Vite + TypeScript + TanStack Query + Zustand.
- WebSockets: FastAPI WebSocket endpoints only.
- Deployment: one FastAPI service, one worker service, one React static build.

## Current State

Already present:

- `fastapi_app/` exposes `/api/v2/realtime`, `/api/v2/optionchain`, `/api/v2/safety`, `/api/v2/autotrade/*`.
- `frontend/` already calls `/api/v2` through `frontend/src/api/client.ts`.
- Vite proxies FastAPI for `/api/v2`.
- Redis cache is already a good boundary for live option-chain reads.

Still Django-bound:

- User auth, sessions, profile, subscriptions, billing.
- All models and migrations.
- Signal persistence in `accounts.TradeSignal`.
- Most business views and API endpoints.
- Celery Beat schedule in `trading_assistant/settings.py`.
- Channels WebSockets for trade and position streams.
- Django templates for many product pages.
- Admin operations.

## Migration Phases

### Phase 1: FastAPI API Parity

Move all read APIs used by React into FastAPI.

Priority endpoints:

- Auth/session status.
- Signals list and signal detail.
- Daily setup/war-room payload.
- Option chain.
- Safety/risk gauge.
- Positions and P&L.
- Backtest status/results.
- Broker status.

React should stop embedding/proxying Django pages. Every `/app/*` page should render native React and call FastAPI.

### Phase 2: Shared Database Layer

Extract Django ORM usage into backend service modules with explicit repository boundaries.

Target modules:

- `backend/db/`
- `backend/models/`
- `backend/repositories/`
- `backend/services/`

Use SQLAlchemy models matching the existing Django schema first. Do not redesign tables during the first pass. Table redesign comes after parity.

### Phase 3: Auth + Billing Replacement

Replace Django auth/session flows with FastAPI-native auth.

Options:

- Simple: JWT access token + refresh token.
- SaaS-grade: Clerk/Auth0.
- Internal: email/PIN/OAuth persisted in PostgreSQL.

Billing routes must move with auth because subscription gates depend on user identity.

### Phase 4: FastAPI WebSockets

Move all WebSocket streams to FastAPI:

- `/ws/stream/{index}`
- `/ws/positions`
- trade updates
- signal updates
- health updates

Use Redis pub/sub or streams as the fanout source. Remove Django Channels after parity.

### Phase 5: Signal + Autotrade Runtime

Move scheduled execution paths out of Django modules:

- signal generation
- signal orchestration
- live outcome tracking
- position monitoring
- EOD close
- risk snapshots
- broker readiness checks
- instrument refresh

Keep Celery at first, but point Celery tasks at pure service modules instead of Django app modules. Once the service layer is Django-free, changing the task runner is easy.

### Phase 6: Remove Django

Only remove Django after these are true:

- React has no Django page embeds or Django route proxies.
- FastAPI owns auth and API permissions.
- FastAPI or worker process owns all scheduled jobs.
- SQLAlchemy/SQLModel owns all runtime DB writes.
- Alembic owns migrations.
- Admin workflows have a replacement.

## Immediate Speed Wins Before Full Rewrite

These can improve performance without waiting for full migration:

- Make React use FastAPI for all read-heavy live pages.
- Add FastAPI endpoint for the complete war-room payload.
- Remove duplicated Phase 2 payload logic in `fastapi_app/routers/realtime.py` and `optionchain.py`.
- Cache expensive smart-money/news/multi-timeframe calculations by index for 10-30 seconds.
- Keep hot live data in Redis and avoid ORM reads in request paths.
- Move broker execution fanout to FastAPI async path by default.
- Add response models and strict payload contracts for every React page.

## First Implementation Slice

Build a FastAPI `war-room` endpoint and point the React `DailySetup`/`TradingCockpit` pages at it.

Why first:

- It is the main product surface.
- It removes a Django template dependency.
- It exercises signal, option chain, safety, execution context, and Redis cache paths.
- It gives immediate perceived speed improvement.

Suggested endpoint:

```
GET /api/v2/war-room/{index}
```

Payload:

- index metadata
- spot/ATM/expiry
- current signal
- entry plan
- safety gates
- option-chain slice
- smart-money snapshot
- market regime
- recent signal history
- live position summary

## Non-Negotiables

- Do not rewrite trading logic while changing framework. First preserve behavior, then optimize.
- Do not run live orders through new code without paper-mode soak testing.
- Do not remove Django until auth, billing, admin, task schedules, and WebSockets are replaced.
- Keep PostgreSQL as the migration target, even if SQLite remains useful for local experiments.
