# Going live on a low budget

One small server runs everything: **Caddy** (HTTPS) → **Daphne** (Django, WebSockets) · **Celery worker + beat** · **PostgreSQL 16** · **Redis**. All five are in `docker-compose.prod.yml`.

> Status of this guide: the database side (PostgreSQL schema, data copy, test suite on PostgreSQL) was exercised on the dev machine. `docker-compose.prod.yml` and `deploy/Caddyfile` were validated structurally but **not run end-to-end** — do the dry run in step 6 before you announce anything. Prices below are rough, from memory — check the provider's page.

## 1. What it needs (measured on the dev box)

| Process | Memory |
|---|---|
| Daphne (web) | ~200 MB |
| Celery worker + beat, `--concurrency=3` | ~500 MB (10 procs measured 1.3 GB) |
| PostgreSQL | ~200–400 MB |
| Redis (capped 256 MB) | ~50–100 MB |
| Caddy | ~30 MB |

**Total ≈ 1.5–2 GB → pick 4 GB RAM / 2 vCPU / 40 GB disk.** 2 GB works only with the swap file in step 2. The optional FastAPI service (~750 MB here) is *not* in the compose file; the Django pages don't need it.

## 2. Where to host (cheapest first)

| Option | Approx. cost | Notes |
|---|---|---|
| Hetzner CX22 (EU) | ~€4–5/mo | Cheapest. ~130 ms+ to Indian brokers — fine for 5-min signals, not for latency-sensitive entries |
| Oracle Cloud Always Free (Mumbai/Hyderabad, ARM) | ₹0 | Free, in-country, but capacity is hard to get and accounts are sometimes reclaimed. Build the image on the server (ARM) |
| DigitalOcean Bangalore / AWS Lightsail Mumbai, 2–4 GB | ~$12–24/mo | In-country latency, simplest billing |
| Render (`render.yaml`) | free tier will **not** work | Free tier sleeps and has no worker → no signals, no auto-trade |

Plus a **domain** (~₹800–1,000/yr). No domain? A free Cloudflare Tunnel works (`scripts/start_tunnel.sh`), but you lose Caddy's automatic HTTPS and must set `SITE_URL`/`ALLOWED_HOSTS` to the tunnel name.

Realistic total: **₹500–1,500/month** including the domain, versus ₹3,000+/mo for managed Postgres + Redis + web + worker on a PaaS.

## 3. Before you touch the server

1. **Domain** → A record to the server IP.
2. **Google OAuth**: add `https://YOUR_DOMAIN/auth/google/callback` as an authorised redirect and set `GOOGLE_OAUTH_REDIRECT_URI` to the same value (its default is a hard-coded domain).
3. **Razorpay**: live keys, webhook → `https://YOUR_DOMAIN/payment/webhook/` with the same secret as `RAZORPAY_WEBHOOK_SECRET`.
4. **Upstox app**: redirect URI `https://YOUR_DOMAIN/marketdata/upstox/callback/`.
5. **SECRET_KEY**: generate once and keep a copy offline. Broker API secrets are encrypted with a key derived from it — **changing it later makes every stored broker credential unreadable** (users would have to reconnect).
6. Regulatory: a paid signal / auto-execution service in India has SEBI implications (RA / algo rules). Get that checked before charging users — it is outside what this repo can answer.

## 4. Server setup (Ubuntu 22.04/24.04)

```bash
# as root, once
adduser deploy && usermod -aG sudo deploy
apt update && apt install -y docker.io docker-compose-v2 ufw git
usermod -aG docker deploy
ufw allow OpenSSH && ufw allow 80 && ufw allow 443 && ufw --force enable   # Postgres/Redis are NOT published
# only if RAM is 2 GB:
fallocate -l 2G /swapfile && chmod 600 /swapfile && mkswap /swapfile && swapon /swapfile
echo '/swapfile none swap sw 0 0' >> /etc/fstab
timedatectl set-timezone Asia/Kolkata
```
Disable SSH password login (key only) and keep the server patched (`unattended-upgrades`).

## 5. Deploy

```bash
su - deploy
git clone <your repo> tradeassist && cd tradeassist && git checkout main
cp deploy/env.production.example .env.prod && chmod 600 .env.prod
nano .env.prod          # SITE_DOMAIN, SECRET_KEY, POSTGRES_PASSWORD, Google, Razorpay, Upstox …
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
docker compose -f docker-compose.prod.yml logs -f web      # wait for "Listening on TCP address"
docker compose -f docker-compose.prod.yml exec web python manage.py createsuperuser
docker compose -f docker-compose.prod.yml exec web python manage.py seed_index_config
```
`web` runs `migrate` and `collectstatic` on every start; Caddy fetches the HTTPS certificate on the first request (DNS must already point at the server).

### Bring your existing data (optional)
The dev data is mostly test data. Starting empty is fine. To carry it over (1.28 M rows took ~3 min on the dev box):
```bash
# on the dev machine: stop Celery + Daphne first so SQLite stops changing
DATABASE_URL=postgresql://tradeassist:PASSWORD@SERVER_OR_TUNNEL:PORT/tradeassist \
  venv/bin/python scripts/sqlite_to_postgres.py --sqlite db.sqlite3
```
It TRUNCATES the target, copies values verbatim, resets ID sequences and prints a row-count check. Run it only against an empty, freshly-migrated database (publish Postgres temporarily over an SSH tunnel; never open 5432 publicly).

## 6. Dry run before real users
1. `https://YOUR_DOMAIN/health/` → 200, `/health/tasks/` shows the worker alive.
2. Log in, open `/marketdata/war-room/`, `/marketdata/news/`, `/signal-log/`, `/autotrade/trader-profile/`.
3. Connect Upstox (`/marketdata/upstox/auth/`) — the platform token lives in Redis until midnight IST, **re-do this every morning before 9:15**.
4. Wait for 9:20 IST → signals appear; check `docker compose logs worker`.
5. Create two test users: confirm each sees only their own trades/settings and that each user's daily goal/loss limit only stops that user.
6. Keep every account on **Paper** until at least a week of paper results looks right. Live needs subscription + risk disclosure + connected broker (enforced by `live_readiness`).

## 7. Backups (do this on day 1)
```bash
# /etc/cron.d/tradeassist-backup  (daily 02:00 IST)
0 2 * * * deploy cd ~/tradeassist && docker compose -f docker-compose.prod.yml exec -T db pg_dump -U tradeassist tradeassist | gzip > ~/backups/ta_$(date +\%F).sql.gz && find ~/backups -mtime +14 -delete
```
Copy `~/backups` off the server (rclone to any free object storage, or the provider's snapshot feature ~₹100–200/mo). **Test a restore once**: `gunzip -c ta_DATE.sql.gz | docker compose … exec -T db psql -U tradeassist tradeassist` on a scratch database. Also back up `.env.prod`.

## 8. Keeping costs and risk down
- The tables that grow fastest are `traps_orderflowbar`, `traps_oisnapshot`, `marketdata_historicaloptionsnapshot`, `prediction_snapshots`. See `DATA_RETENTION_POLICY_2026-09-11.md`; watch `df -h` monthly.
- Alerts: set `SENTRY_DSN` (free tier) and a free uptime monitor on `/health/`.
- **Never scale `worker` past one replica** — a second beat fires every signal, auto-trade and 3:28 PM force-close twice.
- Update: `git pull && docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build` (migrations run on start). Roll back: check out the previous tag and run the same command; restore the latest dump if a migration must be undone.
- Outside market hours the stack is nearly idle; there is no cost saving from stopping it, but you *can* resize down if 4 GB proves too much (watch `docker stats` for a week).

## 9. What changed for PostgreSQL
- Settings already read `DATABASE_URL` (`dj-database-url`, `conn_max_age=60`, health checks) and refuse SQLite when `DEBUG=False`.
- All 131 migrations apply cleanly on PostgreSQL 16.
- `scripts/sqlite_to_postgres.py` is the one-shot data copy (FK triggers off, chunked, sequence reset, count verification).
- SQLite-only code (WAL pragma, 30 s lock timeout) is skipped automatically on PostgreSQL.
