# Live launch gates — website (Gate A) and real-money trading (Gate B)

Status as of **24 Oct 2026** (rev6 applied to the working tree; services NOT
restarted; all profiles disabled + paper). Statuses: **PASS** (evidence in
`/var/tmp/ta_recovery_20261024/`), **FAIL**, **BLOCKED** (needs the owner or an
outside party), **NOT TESTED**. BLOCKED / NOT TESTED never count as passed.
No environment variable or UI toggle bypasses these gates: live entry is
refused in code (`autotrade/services/live_policy.py`) whenever a safety state
is unresolved, whatever the flags say.

## What rev6 changed (24 Oct 2026)

| Area | Change |
|---|---|
| Stop protection | `sl_verified` is set only when the broker's order book lists the stop *working* (trigger pending / open). Accepted-but-unlisted, restore and manual-update paths no longer claim "verified". Any OPEN live trade without a confirmed working stop blocks **all** new live entries (`live_policy`). |
| Alerts | `autotrade/services/safety_alerts.py`: owner chat + the user's linked chat, never raises, always logs, 10-min throttle (sent anyway when Redis is down). Raised on: stop placement/replacement/restore unclear or refused, flatten unconfirmed, exit SELL lost, every broker_exit window that can leave a position without a stop, kill-switch failure/result. |
| Kill switch | Entry block written with retries and read back; if unconfirmed a cache fallback flag is set (honoured by the entry lock), alerted, and reported. Concurrent runs serialized (second run re-applies the entry block only). Re-checked immediately before every live BUY (manual + automatic): engaged or unreadable ⇒ BUY not sent, intent row FAILED. Strategy page link is now a POST form; the view never 500s. Reset clears the fallback flag. |
| broker_exit | Every SELL first proves the safety store (Redis) can write and read; refuses otherwise. Unclear-order holds are read back; a lost hold is alerted. |
| P&L | Open P&L labelled "indicative" (dashboard, portfolio, risk, my algos). `manage.py settle_live_trade` (dry run by default, broker evidence required, audit-logged) settles blocking trades with `_close_trade` arithmetic. |
| Health | `service_health` row `live_safety` fails while any live trade blocks entries. |
| Backups | Nightly prune only rotates the nightly series (`db_YYYYMMDD.sql.gz` / `.sqlite3`); manual snapshots are never deleted. |

## Gate A — public website (signals, paper trading, no real money)

| # | Check | Status | Evidence / next step |
|---|---|---|---|
| A1 | Test suite green on the working tree | PASS | 5441 passed, exit 0 (`logs/l7_full_suite_rev6_final.log`); `autotrade/tests.py` (outside testpaths) has 29 failing — 15 pre-existing, 14 stale fakes since rev5 |
| A2 | `manage.py check`, no pending migrations | PASS | `check` 0 issues; `makemigrations --check` no changes |
| A3 | Frontend type-check + build | PASS | `tsc --noEmit` exit 0; `vite build` to `/var/tmp/.../fe_build` exit 0 (`frontend/dist` untouched) |
| A4 | API auth / login tests | PASS (in suite) | `tests/test_api_auth.py` (23), `tests/test_login_auth.py` (29) |
| A5 | Production settings refuse unsafe boot | PASS (code) | `settings.py`: no SECRET_KEY ⇒ refuse when DEBUG off; secure cookies, HSTS, SSL redirect, X-Frame DENY when DEBUG off |
| A6 | Production host provisioned (OCI/other), separate DB + secrets, DEBUG off | BLOCKED | Owner: choose/provision host (paid resources need approval). Kit: `docs/DEPLOY_LOW_COST.md`, `docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/env.production.example` — compose not yet run end-to-end |
| A7 | Domain + DNS + TLS | BLOCKED | Owner: buy/confirm domain (GoDaddy). Config already references `trade.sivround.com` (ALLOWED_HOSTS) and `.sivround.com` (cookie default) — confirm or set `COOKIE_DOMAIN`. Steps below |
| A8 | Admin protected (strong password, 2FA or IP allow-list, non-default path) | NOT TESTED | `/admin/` is the default path |
| A9 | Billing (Razorpay) | BLOCKED | Dev `.env` holds a **live** Razorpay key with DEBUG on — owner: use test keys in dev; enable collection only after webhook + refund flow verified on the production domain |
| A10 | Off-site encrypted backups + restore test | FAIL → partial | Nightly local `pg_dump` exists (latest `db_20261023.sql.gz`); no off-machine or encrypted copy. Restore test: see owner report |
| A11 | External monitoring + alerts | PASS (local) | `deploy/healthcheck.sh` cron every 2 min (Telegram), `service_health` exit code; production host needs the same cron |
| A12 | Legal pages, SEBI RA details, disclaimers | BLOCKED | Owner + lawyer: Site settings placeholders, RA number |
| A13 | Live-trading status explicit in UI | NOT TESTED | Verify after restart that paper/live and "indicative" labels render |

## Gate B — real-money trading (all of Gate A plus)

| # | Check | Status | Evidence / next step |
|---|---|---|---|
| B1 | Unresolved order/exit states block entries on every path | PASS (mocked) | rev5 + rev6 tests; mutation run: rev6 tests fail on rev5 code |
| B2 | No position marked protected without broker evidence | PASS (mocked) | rev6 tests `test_rev6_stop_verified_only_on_broker_working_evidence` etc. |
| B3 | Kill switch fails closed (DB error, concurrency, race before BUY, POST only) | PASS (mocked) | rev6 tests |
| B4 | Durable (DB) store for broker_exit unclear-order holds | BLOCKED | Holds live in Redis; now refused when Redis is down, but a Redis restart that loses keys mid-session drops holds. Needs a new model ⇒ migration ⇒ owner approval |
| B5 | Running processes use the patched code | BLOCKED | Restart Daphne + Celery (main, exits) + FastAPI — needs owner authorization (templates and tasks changed) |
| B6 | Static IP registered with Upstox; tunnel stable | BLOCKED | Tunnel up since 06:23:59 today but down most of 21–24 Oct (SSH :22 timed out — home IP vs the VM's /32 rule). Owner: register IP in Upstox; decide a stable path (VM-hosted app, or allow-list update procedure) |
| B7 | Upstox behaviour verified against the real API (read-only) | BLOCKED | See "Upstox assumptions" — needs owner-approved read-only calls |
| B8 | Exchange algo ID / broker algo registration (SEBI retail algo framework) | BLOCKED | Owner with Upstox |
| B9 | Paper validation days with zero safety alerts | NOT TESTED | `manage.py paper_validation preflight` after restart |
| B10 | Owner written go/no-go, profile switched by the owner only | BLOCKED | — |

**Gate A: NOT PASSED. Gate B: NOT PASSED.** Live trading must stay off.

## Upstox assumptions in code (each BLOCKED until verified read-only)

1. Order place / cancel / status at `https://api.upstox.com/v2` (docs also list `api-hft.upstox.com` for order mutation — host unchanged here on purpose).
2. Order `tag` accepted and echoed in the order book (`TAB…`, `TAS…`, `TAX…`, `TAT…`, `TAF…`, `TAM…`); length limit not verified.
3. Order-book row fields: `order_id`, `status` (lower-case values `trigger pending`, `open`, `complete`, `cancelled`, `rejected`), `filled_quantity`, `average_price`, `tag`, `transaction_type`, `order_type`; both wrapped and bare list shapes.
4. Positions fields: `instrument_token`, `quantity`, `day_sell_quantity`, `product`.
5. A timeout / connection reset after sending may mean the order exists (treated as UNKNOWN, never re-sent).
6. Rate limits and SL-L behaviour at circuit limits — not verified.
7. Orders accepted only from the registered static IP via `UPSTOX_ORDER_PROXY`.

## Regulatory requirements to confirm (no compliance claimed)

- SEBI retail-algo framework (circular Feb 2025, broker enforcement 2026): API orders only from a registered static IP; per-strategy algo ID from the exchange via the broker; broker-side order tagging; order-per-second thresholds.
- Who is the "algo provider": selling auto-execution or signals to the public may need SEBI Research Analyst (signals) and broker empanelment as an algo provider (execution). Lawyer + broker confirmation required before charging.
- Audit trail retention for orders, signals and user consent (the app logs `UserAuditLog`, notes, Celery logs — retention period not defined).
- Explicit user consent and risk disclosure before any live switch; per-user broker tokens only.
- Data protection (DPDP Act 2023): privacy policy, purpose limitation, breach process, storage of broker tokens encrypted (key derived from SECRET_KEY).
- Payment flows (Razorpay) — GST, refunds, invoices.

## Domain / DNS / TLS steps (when the owner has the domain)

1. GoDaddy DNS: `A` record for the chosen host → production server IP (TTL 600). No change made by this work.
2. `.env.prod`: `SITE_DOMAIN`, `SITE_URL=https://…`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `COOKIE_DOMAIN` (or leave the code default only if the domain really is `sivround.com`), `DEBUG=False`.
3. Caddy gets the Let's Encrypt certificate automatically on first request (ports 80/443 open; Postgres/Redis never published).
4. Update redirect URIs: Google OAuth, Upstox app (`/marketdata/upstox/callback/`, `/autotrade/upstox/callback/`), Razorpay webhook.
5. Verify: `curl -I https://DOMAIN/` → 200/302 with HSTS; `/admin/` asks for login; a 500 page shows no debug trace.

## Operator: settling a blocked live trade

```bash
venv/bin/python manage.py service_health --no-web          # live_safety row names the trade
venv/bin/python manage.py settle_live_trade <id> --exit-price 118 --evidence "Upstox SELL <order id>"   # dry run
venv/bin/python manage.py settle_live_trade <id> --exit-price 118 --evidence "Upstox SELL <order id>" --apply
```
