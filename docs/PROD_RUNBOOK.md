# TradeAssist production runbook (25 Oct 2026)

Production: `https://trade.sivdevtech.in` · VM `tradeassist-prod` 129.159.233.232 · app `/opt/tradeassist`.
Live trading and AutoTrade are OFF on production; nothing here turns them on.

```bash
SSH="ssh -F none -i ~/.ssh/tradeassist-prod -o UserKnownHostsFile=~/.ssh/known_hosts.tradeassist-prod ubuntu@129.159.233.232"
C="sudo docker compose -f docker-compose.prod.yml --env-file .env.prod"   # run from /opt/tradeassist
```
SSH times out → your home IP changed (port 22 allows one /32). Update the OCI rule yourself; nothing else changes.

## Who alerts what
| Sender header | Runs on | Watches |
|---|---|---|
| `TradeAssist PRODUCTION · …` | laptop cron, `deploy/prod_monitor.sh` | public HTTPS + `/health/` + TLS expiry |
| `TradeAssist PRODUCTION VM · …` | VM cron, `/usr/local/bin/tradeassist-healthcheck` (once installed) | containers, restarts, beat, PG connections, disk, memory, backup age |
| `TradeAssist LAPTOP dev stack (…) — not production · …` | laptop cron, `deploy/healthcheck.sh` | the laptop's own Daphne/Celery/Redis/FastAPI/tunnel |

A LAPTOP alert never means production is down.

## First five minutes
1. `curl -s -o /dev/null -w '%{http_code}\n' https://trade.sivdevtech.in/health/` (200 = DB + Redis OK).
2. `$SSH 'cd /opt/tradeassist; '"$C"' ps'` — all five services Up; web healthy.
3. `$C exec -T web python manage.py service_health --no-web --no-fastapi` — expect HEALTHY.
4. Logs (bounded): `$C logs --since 15m web | tail -100`, same for `worker`, `db`.
5. `uptime; df -h /; free -m` on the VM.

## Known failure modes
| Symptom | Cause / check | Fix |
|---|---|---|
| `/health/` 503, db log `too many clients already` | PostgreSQL at max_connections (24 Oct 18:01 IST). `select count(*) from pg_stat_activity` | Fixed in code 25 Oct (`asgi_limits` cap + `DB_CONN_MAX_AGE=0`); until deployed: `$C restart web` releases web's connections |
| beat heartbeat stale | worker down or wedged | `$C restart worker` (ONE worker only — never scale it; it embeds beat) |
| War Room shows "Estimated · synthetic" | no Upstox login today | staff daily login `/marketdata/upstox/auth/` (needs keys in `.env.prod`) — signals are NOT saved from synthetic data |
| container restarted | `docker logs --tail 200 tradeassist-<svc>-1` | investigate before restarting again |
| disk > 85% | `sudo docker system df` | ask before pruning; never delete backups to free space |

## Deploy (approved scope only)
1. Backup the files you will replace: `sudo sh -c 'umask 077; tar -cf /opt/tradeassist-backups/code/pre_<name>_<HHMMSS>.tar <files>'`, then `tar -xOf … <f> | cmp - <f>` per file.
2. `sudo docker tag tradeassist:latest tradeassist:pre_<name>` (image rollback point).
3. Stage files in `/tmp`, verify sha256, `cat` them into place (keeps owner/mode), verify again.
4. `$C build web` once, then `$C up -d --no-deps web worker` — ALWAYS both (the worker runs the signal engine, live policy, exits).
5. Verify: `/health/`, `/login/`, `check --deploy`, `service_health`, sha256 of each file in web AND worker.
Send remote steps as a script over `bash -s`, with `</dev/null` on every `docker compose exec`
(it swallows stdin), and never put `$VARS` inside a double-quoted ssh command (25 Oct: a local
expansion made `tar -cf` overwrite a source file).

## Rollback
```bash
cd /opt/tradeassist
sudo tar -xf /opt/tradeassist-backups/code/pre_<name>_<HHMMSS>.tar     # restores only those files
sudo docker tag tradeassist:pre_<name> tradeassist:latest                # or rebuild: $C build web
$C up -d --no-deps web worker
```
Never roll back the database automatically.

## Database restore drill (never over production)
`sudo /usr/local/bin/tradeassist-restore-test [backup.sql.gz]` — loads the dump into a throwaway
`postgres:16-alpine` container with no network and no volume, prints table/row counts, removes it.
A real restore into production is a separate, owner-approved operation.

## Backups
Nightly 02:00 `pg_dump` → `/opt/tradeassist-backups/ta_*.sql.gz` (600), 14 days. Code backups in
`code/` before every deploy. All on the same VM — off-machine copy still to be decided.
