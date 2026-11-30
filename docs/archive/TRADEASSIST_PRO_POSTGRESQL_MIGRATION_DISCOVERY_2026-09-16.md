# TradeAssist Pro — PostgreSQL Migration Discovery Report

**Date:** 2026-09-16  
**Phase:** 0 — Discovery Only  
**Status:** COMPLETE — Ready for Phase 1

---

## 1. Current Database Architecture

| Component | Current State |
|-----------|---------------|
| **Primary DB** | SQLite (`db.sqlite3`, 333 MB) |
| **Realtime/Cache** | Redis (port 6379) — Pub/Sub, Celery broker, Django cache |
| **WebSocket Layer** | Django Channels + Daphne (port 8002) |
| **High-Perf API** | FastAPI (port 8003) |
| **Task Queue** | Celery + django-celery-beat |
| **Models** | 137 Django models across 13 apps |

### SQLite Database Status
- **File:** `db.sqlite3` (333 MB)
- **Corruption:** Confirmed — `prediction_snapshots` table has physical hole IDs 668721–668756
- **Data Classification:** TESTING/DEVELOPMENT ONLY — not required for production
- **WAL Mode:** Enabled via Django settings (conditional on SQLite)

---

## 2. PostgreSQL Availability

| Item | Status |
|------|--------|
| **PostgreSQL Installed** | ✅ Yes — v14.24 (Ubuntu 14.24-0ubuntu0.22.04.1) |
| **PostgreSQL Running** | ✅ Yes — cluster 14/main online on port 5432 |
| **psycopg2-binary** | ✅ Installed (v2.9.11 in requirements.txt) |
| **dj-database-url** | ✅ Installed (v2.1.0 in requirements.txt) |
| **Django PostgreSQL Support** | ✅ Native via `django.db.backends.postgresql` |

### Connection Details
- **Host:** localhost (Unix socket: `/var/run/postgresql/.s.PGSQL.5432`)
- **Default User:** `postgres` (password: `postgres`)
- **Test Database Created:** `tradeassist`
- **Test User Created:** `tradeassist` (password: `tradeassist_dev`, CREATEDB privilege granted)

---

## 3. Project Configuration for PostgreSQL

### Existing Configuration
| File | PostgreSQL Ready? |
|------|-------------------|
| `trading_assistant/settings.py` | ✅ Uses `dj_database_url.config()` with `DATABASE_URL` env var |
| `docker-compose.yml` | ✅ Defines `db` service with PostgreSQL 15-alpine |
| `render.yaml` | ✅ References `trading-assistant-db` PostgreSQL database |
| `.env.example` | ⚠️ No `DATABASE_URL` example (only SQLite default) |

### Django Settings Behavior
```python
# Current logic:
if dj_database_url:
    DATABASES = {"default": dj_database_url.config(
        default=f"sqlite:///{BASE_DIR / 'db.sqlite3'}",
        conn_max_age=60,
        conn_health_checks=True,
    )}
    # Refuses SQLite in production (DEBUG=False, not PRODUCTION_LIKE)
# SQLite-specific PRAGMA only runs when connection.vendor == "sqlite"
```

---

## 4. Django Migration State

### All Migrations Applied ✅
| App | Migrations | Status |
|-----|------------|--------|
| accounts | 30 | All applied |
| autotrade | 36 | All applied |
| marketdata | 66 | All applied |
| traps | 4 | All applied |
| mbie | 4 | All applied |
| optionchain | 2 | All applied |
| option_reversal | 7 | All applied |
| copytrade | 4 | All applied |
| strategy | 3 | All applied |
| portfolio | 1 | All applied |
| knowledge | 1 | All applied |
| publicapi | 1 | All applied |
| sniper | 0 | No migrations |
| django_celery_beat | 18 | All applied |
| django_celery_results | 11 | All applied |
| auth, admin, contenttypes, sessions | Standard | All applied |

**Total:** 218 migration files across all apps

### Key Migration Features
- `BigAutoField` for primary keys (compatible with PostgreSQL `BIGSERIAL`)
- `JSONField` (maps to PostgreSQL `jsonb`)
- `ArrayField` not used (no PostgreSQL-specific array types)
- Composite indexes, unique constraints, foreign keys all defined in migrations

---

## 5. Model/Table Inventory

### Critical Tables (Explicitly Validated)
| Table | App | Purpose | Key Columns |
|-------|-----|---------|-------------|
| `accounts_tradesignal` | accounts | Core signal engine output | id, index, direction, confidence, outcome, generated_at |
| `autotrade_autotrade` | autotrade | Automated trade execution log | id, user, index, strike, status, trailing_sl fields |
| `traps_oisnapshot` | traps | OI snapshots (5-min) | id, index, strike, timestamp, provenance |
| `traps_orderflowbar` | traps | Order flow bars (1-min) | id, index, strike, side, timestamp, delta |
| `traps_capturesession` | traps | Session coverage ledger | id, index, session_date, completeness_pct |
| `marketdata_marketrecord` | marketdata | Daily market records | id, index, date, close, vix, pcr |
| `marketdata_historicaloptionsnapshot` | marketdata | NSE BHAV option chain data | id, date, index, expiry, strike, option_type |
| `marketdata_indexconfig` | marketdata | Central index constants | id, index, lot_size, strike_step |
| `signal_state_log` | optionchain | Signal lifecycle transitions | id, index_name, prev_state, curr_state |
| `prediction_snapshots` | optionchain | ML training data | id, index_name, signal, confidence, timestamp |

### All 137 Tables Created Successfully in PostgreSQL
- Primary keys: `BIGSERIAL` / `IDENTITY`
- Indexes: All Django-defined indexes created
- Foreign keys: All constraints with `DEFERRABLE INITIALLY DEFERRED`
- JSON fields: Stored as `jsonb`

---

## 6. SQLite-Specific Code Analysis

### Found in Codebase (Conditional/Non-Blocking)
| Pattern | Location | Assessment |
|---------|----------|------------|
| `PRAGMA journal_mode=WAL` | `settings.py:325` | ✅ Conditional: `if connection.vendor == "sqlite"` |
| `PRAGMA synchronous=NORMAL` | `settings.py:326` | ✅ Conditional: `if connection.vendor == "sqlite"` |
| `PRAGMA busy_timeout=30000` | `settings.py:327` | ✅ Conditional: `if connection.vendor == "sqlite"` |
| `sqlite:///` default | `settings.py:207` | ✅ Fallback only when `DATABASE_URL` not set |
| `strftime()` calls | Various files | ✅ Python datetime formatting, not SQL |

### No Blocking SQLite Dependencies
- No raw SQL with SQLite syntax
- No `sqlite3` module imports in application code
- No `AUTOINCREMENT`, `INSERT OR REPLACE`, `ROWID` usage
- All datetime handling uses Python `datetime` / Django ORM

---

## 7. Raw SQL Inventory

**Search Results:** No raw SQL found in application code using:
- `cursor.execute()` with raw SQL (except SQLite PRAGMA conditional)
- `.raw()` queryset method
- `RawSQL` expressions
- `.extra()` queryset method

All database access uses Django ORM.

---

## 8. Celery & FastAPI Database Access

### Celery Tasks
- All tasks use Django ORM via `django.setup()`
- No raw SQL in tasks
- `django-celery-beat` uses database scheduler (tables created)
- `django-celery-results` stores results in PostgreSQL (tables created)

### FastAPI
- Loads Django ORM via `django.setup()` in `fastapi_app/main.py`
- All endpoints use Django ORM or Redis (no direct DB connections)
- Health check only pings Redis

---

## 9. Risks & Blockers

| Risk | Severity | Mitigation |
|------|----------|------------|
| Test database creation requires CREATEDB privilege | LOW | ✅ Granted to `tradeassist` user |
| SQLite corruption in `prediction_snapshots` | N/A | Not migrating corrupted test data |
| Sequence collisions after data migration | MEDIUM | Phase 12 will validate sequences |
| Transaction behavior differences (SQLite vs PG) | MEDIUM | Phase 10 will audit `select_for_update`, `atomic` |
| Index performance differences | LOW | Phase 11 will run `EXPLAIN ANALYZE` |

### Blockers
**None identified** — PostgreSQL environment ready, all migrations apply cleanly, Django ORM fully compatible.

---

## 10. Migration Plan Summary

| Phase | Description | Status |
|-------|-------------|--------|
| **Phase 0** | Discovery & Analysis | ✅ COMPLETE |
| **Phase 1** | PostgreSQL Environment Setup | ✅ Ready (DB + user created) |
| **Phase 2** | Django Schema Migration | ✅ Ready (migrations tested) |
| **Phase 3** | Compatibility Audit | 🔄 Next |
| **Phase 4** | Data Migration Strategy | 🔄 Next |
| **Phase 5** | Data Migration (test data only) | 🔄 Next |
| **Phase 6** | Critical Table Validation | 🔄 Next |
| **Phase 7** | Realtime Compatibility | 🔄 Next |
| **Phase 8** | Celery Compatibility | 🔄 Next |
| **Phase 9** | FastAPI Compatibility | 🔄 Next |
| **Phase 10** | Transaction/Concurrency Audit | 🔄 Next |
| **Phase 11** | Index/Query Performance | 🔄 Next |
| **Phase 12** | Sequence Validation | 🔄 Next |
| **Phase 13** | Application Tests | 🔄 Next |
| **Phase 14** | Live-like Validation | 🔄 Next |
| **Phase 15** | Cutover Preflight | 🔄 Next |
| **Phase 16** | Cutover | 🔄 Next |
| **Phase 17** | Post-Cutover Validation | 🔄 Next |
| **Phase 18** | SQLite Decommission | 🔄 Next |

---

## 11. Next Steps

**Proceed to Phase 1-2:** The PostgreSQL environment is ready. The Django migrations have been successfully applied to a test PostgreSQL database (`tradeassist`). All 137 tables created with correct schema, indexes, and foreign keys.

**Key Decisions Needed:**
1. **Data Migration Scope:** Confirm only `marketdata_indexconfig` (5 rows) and reference data should be migrated. All other tables contain testing data that can be regenerated.
2. **Production DATABASE_URL:** Confirm the target production PostgreSQL connection string (Render managed DB per `render.yaml`).
3. **Cutover Timing:** Schedule after all validation phases pass.

**No BLOCKED_NEEDS_DECISION items at this phase.**