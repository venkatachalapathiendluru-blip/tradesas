# TradeAssist Pro

Indian F&O option-buyer signal platform: live data, signal engines, automated paper/live trading, multi-user SaaS.
Django 4.2 + Daphne (ASGI/WebSockets) · Celery · PostgreSQL · Redis · optional FastAPI / React.

| I want to… | Read |
|---|---|
| Understand the system | `docs/ARCHITECTURE.md`, `CLAUDE.md`, `PROJECT_REFERENCE.md` |
| Run it locally | `bash start_trading.sh` (Redis → Daphne → Celery), then http://127.0.0.1:8002 |
| Deploy cheaply to a VPS | `docs/DEPLOY_LOW_COST.md` (`docker-compose.prod.yml`, `deploy/`) |
| Move SQLite data to PostgreSQL | `scripts/sqlite_to_postgres.py` |
| Run the tests | `venv/bin/python -m pytest -q` (SQLite) · `DATABASE_URL=postgresql://… pytest -q` (PostgreSQL) |
| Find old audit reports | `docs/archive/` |

Configuration is environment-driven; see `.env.example` (development) and `deploy/env.production.example` (production).
