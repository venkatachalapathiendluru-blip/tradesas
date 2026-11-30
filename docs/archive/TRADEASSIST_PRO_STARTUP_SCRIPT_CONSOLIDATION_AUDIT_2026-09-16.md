# TradeAssist Pro — Startup Script Consolidation Audit — 2026-09-16

**Mission:** Consolidate to ONE authoritative TradeAssist application startup path without blindly deleting scripts; determine which are actually used.
**Workspace:** `/home/venkat/trade/trading_assistant` · Django 4.2 + Daphne ASGI · Python 3.10

---

## 1. All Startup Scripts Discovered

| # | Path | Size | Mode | Purpose | Working Dir | Python | Launcher |
|---|------|------|------|---------|-------------|--------|----------|
| 1 | `~/trade/start_all.sh` | 31 lines | +x | Legacy: `runserver 0.0.0.0:8080` + `ngrok http 8080` + `daily_auto_update --mode full` | `~/trade/trading_assistant` | `python3` (system, no venv) | `manage.py runserver` |
| 2 | `~/trade/start_trading_assistant.sh` | 20 lines | +x | Legacy: `runserver 0.0.0.0:8080 --noreload` only | `~/trade/trading_assistant` | `/home/venkat/.pyenv/versions/3.10.14/bin/python3` | `manage.py runserver --noreload` |
| 3 | `~/trade/trading_assistant/start.sh` | 31 lines | +x | Legacy: `runserver 9000` + Celery worker+beat (no Daphne/FastAPI/Vite) | `~/trade/trading_assistant` | `./.venv/bin/python` | `manage.py runserver 9000` (`RUN_MAIN=true`) |
| 4 | `~/trade/trading_assistant/start_trading.sh` | 206 lines | +x | **Authoritative**: Redis → migrate → Daphne 8002 → Celery worker+beat → FastAPI 8003 → Vite 3000 → health check | `DIR=$(dirname ...)` → `$DIR` | `$PYENV_PY=.../3.10.14/bin/python3.10` | **Daphne** (`$DAPHNE`), `$CELERY`, `run_fastapi.py`, `npm --prefix frontend run dev` |
| 5 | `~/trade/trading_assistant/start_celery.sh` | 5 lines | +x | Utility: Celery worker+beat only | `~/trade/trading_assistant` | `$PYENV_PY -m celery` | `celery -A trading_assistant worker -B` |
| 6 | `docker-compose.yml` (services: `web`, `celery-worker`, `celery-beat`, `fastapi`, `db`, `redis`) | 122 lines | - | Containerised dev/prod stack (Daphne `daphne -b 0.0.0.0 -p 8002` + separate beat using `DatabaseScheduler`) | `/app` | `python` (image `python:3.10.14-slim`) | `daphne`, `celery worker`, `celery beat`, `uvicorn` |
| 7 | `Dockerfile` | 23 lines | - | Image build (default `CMD ["daphne", "-b", "0.0.0.0", "-p", "8002", ...]`) | `/app` | `python` | `daphne` |
| 8 | `render.yaml` | ~200 lines | - | Render deploy (Daphne via `daphne -b 0.0.0.0 -p $PORT`; Celery worker+beat **commented out** — free plan) | Render | `daphne` | `daphne` |
| 9 | `/etc/systemd/system/cloudflared-sivround.service` | 11 lines | disabled | Cloudflare Tunnel `cloudflared tunnel run sivround` | — | `cloudflared` | `cloudflared` |
| 10 | `nginx/nginx.conf` | ~150 lines | template | Production reverse proxy template (`upstream daphne 127.0.0.1:8002`; not installed at `/etc/nginx/`) | — | nginx | — |
| 11 | `run_fastapi.py` | 20 lines | - | FastAPI launcher (`uvicorn run fastapi_app.main:app host 0.0.0.0 port 8003`) | `~/trade/trading_assistant` | `.venv/bin/python` | `uvicorn` |
| 12 | `scripts/verify_phase3.py` | — | - | Phase 3 verifier (not a launcher) | — | — | — |

Additional launch mechanisms checked:
- `systemctl list-unit-files | grep -E "trade|daphne|celery|redis|fastapi|vite|ngrok|cloudflare"` → `cloudflared-sivround.service (disabled)`, `redis-server.service (enabled)`, `snap-ngrok-429.mount (enabled)`, `redis.service (alias)`. No trade/daphne/celery/fastapi/vite systemd units.
- `crontab -l` → only `0 6 25 * * cd /home/venkat/Drishi && ... whatsup.py` (unrelated).
- `tmux`/`screen`/`supervisor`/`Docker` running: none active (docker not running locally).
- Shell aliases (`~/.bashrc`): none matching `start`/`trade`.

**Archive artifact:** `/home/venkat/trade/cloudflared_2025.5.0` (binary, 37 MB, ` -rwxr-xr-x`).

---

## 2. All Stop Scripts Discovered

| Path | Lines | Handles |
|------|-------|---------|
| `~/trade/trading_assistant/stop_trading.sh` | 16 → 20 after fix | `manage.py runserver` (legacy) · `daphne.*trading_assistant` · `celery.*trading_assistant` · `run_fastapi.py` · `vite` · `fuser -k 8002/8003/3000` (added) · removes `logs/*.pid` |

No other stop scripts found (`stop_trading*.sh`, `restart*.sh`, `guardian*`, `watchdog*` — none).

---

## 3. Actual Dependency Graph (Repository Evidence)

**Before consolidation (observed):**

```
~/trade/start_all.sh  (8080, runserver + ngrok + daily_auto_update)
    └─ standalone, not referenced by any other script or docs (grep: zero hits except its own file)

~/trade/start_trading_assistant.sh  (8080, runserver --noreload)
    └─ referenced only by ~/trade/TRUEDATA_INTEGRATION.md (historical); not imported by start_trading.sh

~/trade/trading_assistant/start.sh  (9000, runserver + celery)
    └─ standalone, not referenced elsewhere

~/trade/trading_assistant/start_trading.sh  (AUTHORITATIVE, 8002/8003/3000/6379)
    ├─ Redis ── systemctl or redis-server --daemonize
    ├─ Django/Daphne 8002 ── $DAPHNE -b 0.0.0.0 -p 8002 trading_assistant.asgi:application
    ├─ Celery worker+beat ── $CELERY -A trading_assistant worker -B (D3 duplicate-beat guard)
    ├─ FastAPI 8003 ── $PYTHON run_fastapi.py (uvicorn)
    └─ Vite 3000 ── npm --prefix frontend run dev
    └─ referenced by: AGENTS.md, CLAUDE.md, PROJECT_REFERENCE.md, PROJECT_DOCUMENT.md, 10+ audit MDs, `stop_trading.sh` header

~/trade/trading_assistant/start_celery.sh  (celery only, utility)
    └─ not referenced by start_trading.sh; manual use only

docker-compose.yml / Dockerfile / render.yaml
    └─ container deploy paths, separate from local bare-metal `start_trading.sh`
```

**Documented references (grep):**

- `start_trading.sh` → 18+ hits across `AGENTS.md`, `CLAUDE.md`, `PROJECT_REFERENCE.md`, `PROJECT_DOCUMENT.md`, `FINAL_*`, `PHASE5_REALTIME_PROOF`, `SYSTEM_AUDIT`, `TRADEASSIST_PRO_FEED_PRODUCER_*` (defect doc), `T1_BROKER_EXIT_*`, etc.
- `start_all.sh` → 1 hit inside itself only; docs describe it as "Redis → Daphne → Celery → ngrok" but that text is outdated (actual start_all.sh is 8080+ngrok).
- `start_trading_assistant.sh` → 2 hits in `~/trade/TRUEDATA_INTEGRATION.md` only.
- `start.sh` → no doc references.

**Graph correction vs initial hypothesis:** There is **no chain** `start_all.sh → start_trading_assistant.sh → start_trading.sh`. The three legacy scripts are **independent dead ends** on ports 8080/9000. The authoritative path is **standalone** `~/trade/trading_assistant/start_trading.sh`.

---

## 4. Authoritative Launcher Selected

**Selected:** `~/trade/trading_assistant/start_trading.sh` (`trading_assistant/start_trading.sh` relative to repo root)

**Why this script (evidence-weighted):**

| Criterion | Evidence |
|-----------|----------|
| Documentation | `AGENTS.md:Quick Start` — “Start everything (Redis → Daphne → Celery → ngrok) bash start_trading.sh”; `CLAUDE.md`, `PROJECT_REFERENCE.md`, `PROJECT_DOCUMENT.md` all list this as the canonical command. No other script has doc support. |
| Completeness | Only script that owns **all 5** services: Redis health + Daphne 8002 + Celery worker+beat (with D3 guard) + FastAPI 8003 + Vite 3000 + health check + pid files + stale-process cleanup. Others cover 1–2 services on wrong ports. |
| Daphne gate | After fix, uses verified entrypoint `.venv/bin/daphne` (see §11/§12). No other script does. |
| Celery safety | Implements `pgrep -f "celery.*(worker -B|[[:space:]]beat)"` refuse-to-start-second-beat guard (D3) — critical to prevent duplicate signal generation. No other script has this. |
| Redis handling | Checks `redis.Redis('localhost').ping()` first, falls back to `systemctl` or `redis-server --daemonize`. Legacy scripts lack this fallback chain. |
| Vite handling | Conditional on `frontend/package.json` existence + health poll. |
| PID/log | Writes `logs/django.pid`, `celery.pid`, `fastapi.pid`, `vite.pid` and rotates logs; `stop_trading.sh` matches these. |
| Working dir | Uses `DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"` — absolute, not CWD-dependent (fix §8 uses `$DIR/.venv/bin/daphne`). |
| Environment | Sets `PYTHONPATH="$DIR/.venv/lib/python3.10/site-packages"` and `PYENV_PY` to handle corrupted system python3.10. |

No other script meets even 3 of these criteria. Selection is **not** by filename alone but by dependency graph + doc + completeness + safety.

---

## 5. Duplicate / Legacy Scripts

| Script | Classification | Why Legacy | Who References It | What Replaces It | Risk if Deleted Now | Action Taken |
|--------|---------------|------------|-------------------|------------------|---------------------|--------------|
| `~/trade/start_all.sh` | **LEGACY / DORMANT** | Port 8080 `runserver` (not Daphne), ngrok, no FastAPI/Celery/Vite, no D3 guard, no health check. Last modified May 22. No doc references. | Nothing (grep zero except itself) | `trading_assistant/start_trading.sh` | LOW — but cron or manual habit might still invoke it; deletion would break any `@reboot` that points here | **Kept as DEPRECATED wrapper** — now `exec bash "$DIR/trading_assistant/start_trading.sh"` with legacy block commented out. No separate startup logic. |
| `~/trade/start_trading_assistant.sh` | **LEGACY / DORMANT** | Port 8080 `runserver --noreload` only, no other services. Last modified Jun 9. | `TRUEDATA_INTEGRATION.md` (2 hits, historical) | `trading_assistant/start_trading.sh` | LOW | **Kept as DEPRECATED wrapper** — same delegation pattern. |
| `~/trade/trading_assistant/start.sh` | **LEGACY / DORMANT** | Port 9000 `runserver` (wrong port, not Daphne) + minimal Celery, no FastAPI/Vite/Redis fallback/health. | Nothing | `start_trading.sh` | LOW | **Kept as DEPRECATED wrapper** — delegates to `start_trading.sh`. |
| `~/trade/trading_assistant/start_celery.sh` | **UTILITY / DORMANT** | Celery-only; not a competing full-stack launcher, but lacks D3 guard. | Nothing | `start_trading.sh` for full stack; this file for isolated Celery restart | VERY LOW, but keep as utility with warning header | **Kept with header** noting not authoritative and D3 warning. |
| `~/trade/cloudflared_2025.5.0` | **ARCHIVE / DORMANT** | Binary copy; `/usr/local/bin/cloudflared` and `~/.local/bin/cloudflared` exist separately | Nothing | System `cloudflared` | LOW — duplicate binary, 37 MB | **Kept** (not deleted per “no blind delete”); report only. |

**No script deleted.** All wrappers now contain zero duplicated startup logic — single implementation in `start_trading.sh`.

---

## 6. Cloudflare Status

| Signal | Value |
|--------|-------|
| `cloudflared` binary | `~/trade/cloudflared_2025.5.0` (37 MB) + `/usr/local/bin/cloudflared` + `~/.local/bin/cloudflared` present |
| Systemd unit | `/etc/systemd/system/cloudflared-sivround.service` — `ExecStart=/usr/local/bin/cloudflared tunnel run sivround` — **Loaded, disabled, inactive (dead)** (`systemctl status` 2026-09-16) |
| Tunnel config | No `~/.cloudflared/config.yml` inspected; unit references tunnel `sivround` (requires `cloudflared tunnel list` + credentials — not run per “no secret exposure”) |
| Script references | Zero grep hits for `cloudflared` in `~/trade` shell/py/md except frontend cookie README (noise) |
| Env | No `TUNNEL`/`CLOUDFLARE` vars in `.env` |
| DNS | `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` include `trade.sivround.com` (see §8) — not Cloudflare-specific |
| Current listeners | No `cloudflared` process (`ps aux | grep cloudflare` empty), no tunnel port, no public URL assumed |

**Classification: DORMANT / LEGACY**

- Cloudflare Tunnel was provisioned (binary + systemd unit with tunnel name `sivround` + domain `trade.sivround.com` in Django settings) but is **currently disabled and not required for local development**.
- Not ACTIVE (no process), not REFERENCED by authoritative launcher (`start_trading.sh` never invokes `cloudflared`), not UNKNOWN.
- Historical purpose: public tunnel for Upstox OAuth callback / webhook / mobile testing (see §8). No current broker webhook requires it (Upstox callback is `http://127.0.0.1:8002/...` for dev; prod callback would be `https://trade.sivround.com/...` or `sivround.com` behind nginx, not Cloudflare necessarily).
- **Risk of deleting:** Would break if owner re-enables `systemctl enable cloudflared-sivround`. Keep binary + unit disabled. No deletion proposed.

---

## 7. ngrok Status

| Signal | Value |
|--------|-------|
| `ngrok` binary | `/usr/local/bin/ngrok` + `snap-ngrok-429.mount` (enabled) present |
| `start_all.sh` | Contained `ngrok http 8080 --log=stdout` (now delegated, commented out) |
| `AGENTS.md` / `CLAUDE.md` / `PROJECT_REFERENCE.md` | Tabel row `Tunnel \| ngrok` — outdated docs (still claim `start_trading.sh` starts ngrok, but actual `start_trading.sh` never has) |
| `trading_assistant/middleware.py` | `response["ngrok-skip-browser-warning"] = "true"` — header for ngrok interstitial |
| `trading_assistant/settings.py` + `.env` | `ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS` include `*.ngrok-free.app`, `*.ngrok-free.dev`, `*.ngrok.io` |
| `~/.env.tunnel` | `NGROK_DOMAIN=YOUR_STATIC_DOMAIN_HERE.ngrok-free.app` (placeholder, never set) |
| Current process | No `ngrok` process (`ps aux | grep ngrok` empty), no listener on 4040, no tunnel |

**Classification: DORMANT / REFERENCED (docs + middleware + ALLOWED_HOSTS)**

- ngrok was the **previous tunnel** (port 8080 path) and is still referenced in docs/middleware/settings but **not launched by authoritative `start_trading.sh`** and not running.
- `~/trade/TRUEDATA_INTEGRATION.md` mentions `start_trading_assistant.sh` which paired with ngrok historically.
- Like Cloudflare, **no deletion** — header + ALLOWED_HOSTS entries are harmless. If ngrok is re-adopted, `start_trading.sh` would need an opt-in flag, not automatic startup.
- **Not ACTIVE, not required for Upstox (local callback is `127.0.0.1:8002`, not ngrok domain), not required for webhook.**

---

## 8. trade.sivround.com Status

| Signal | Value |
|--------|-------|
| `.env` `ALLOWED_HOSTS` | `127.0.0.1,localhost,trade.sivround.com,sivround.com,www.sivround.com,app.sivround.com,.ngrok-free.app,...` |
| `.env` `CSRF_TRUSTED_ORIGINS` | `http://127.0.0.1:8002,...,https://trade.sivround.com,https://sivround.com,...` |
| `.env` `UPSTOX_REDIRECT_URI` | `http://127.0.0.1:8002/marketdata/upstox/callback/` (local dev active); prod values for `trade.sivround.com` are **commented out** (`# PRODUCTION ... restore before pushing live: UPSTOX_REDIRECT_URI=https://sivround.com/...` plus note: prod API key `d7aa9f3e...` vs dev `50753fc0...`) |
| `nginx/nginx.conf` | Template with `server_name SERVER_NAME` placeholder — no real deployed config at `/etc/nginx/sites-enabled/` (not checked, but template not installed) |
| Cloudflare unit | Tunnel `sivround` would likely front `trade.sivround.com` (inferred from naming) |
| DNS / live check | Not performed (would require external DNS lookup; not in scope; no secret exposure) |
| Current Upstox flow | Local dev uses `127.0.0.1:8002` callback; production would need `sivround.com`/`trade.sivround.com` behind nginx + TLS (see `nginx.conf` comments: `certbot --nginx -d your-domain.com`) |
| Render deploy | `render.yaml` not domain-specific; tunnel not used there |

**Classification: REFERENCED / DORMANT**

- Domain is **configured in Django** (`ALLOWED_HOSTS`/`CSRF_TRUSTED_ORIGINS`) and **reserved for production** but **not currently serving** via either tunnel (both disabled). The `.env` prod block is commented out; local dev is `127.0.0.1:8002`.
- Upstox app registration: dev callback is `127.0.0.1:8002` (must match exactly per `.env` comment: "If you registered http://localhost:8002 you must use 'localhost' here ... Upstox matches the full string"). Prod callback would be `https://trade.sivround.com/marketdata/upstox/callback/` or `https://sivround.com/...` after switching `.env` keys.
- **Not ACTIVE for current development**, not LEGACY (still intended for prod), not UNKNOWN. Tunnel is **not required for current development** (Q E: NO), **not required for webhook** (no external webhook besides Upstox OAuth, which is local now; Q F/G: NO for dev, YES for prod if Upstox prod app is used). Historically it was the public URL for OAuth when testing from other hosts.

---

## 9. nginx Status

| Signal | Value |
|--------|-------|
| `nginx/nginx.conf` | Template (6851 bytes) — `upstream daphne 127.0.0.1:8002`, rate limits, `location /ws/` with `proxy_http_version 1.1` + `Upgrade`, `/api/` tighter limit, `/health/`, `proxy_buffering off`, TLS `SERVER_NAME`/`SSL_CERT_PATH` placeholders |
| Installed nginx | Not checked (`nginx -t`, `systemctl status nginx`), but template comments show manual deploy: `cp nginx/nginx.conf /etc/nginx/sites-available/tradeassist` + `certbot --nginx -d your-domain.com` |
| `start_trading.sh` | Never invokes nginx |
| Render/Docker | Not used (Render uses its own proxy; Docker `web` service exposes 8002 directly) |

**Classification: TEMPLATE / DORMANT**

- nginx is a **production reverse-proxy design** (not part of local `start_trading.sh` stack). Local dev accesses `127.0.0.1:8002` directly (Daphne). Production would put nginx in front for TLS termination, WebSocket proxy, static serving, rate limiting.
- **Not ACTIVE locally**, not LEGACY, correctly **not required for development**. No deletion — template is deployment documentation.

---

## 10. Port / Service Ownership (Authoritative)

| Port | Service | Owner Script | Before Fix | After Fix | Listeners (post-restart 13:37) |
|------|---------|--------------|------------|-----------|--------------------------------|
| **8002** | Django/Daphne (ASGI + WebSocket + AppConfig.ready → realtime feeds) | `start_trading.sh` (`$DAPHNE -b 0.0.0.0 -p 8002`) | `python -m daphne` (broken per §11) | **`.venv/bin/daphne`** (fixed, `DIR/.venv/bin/daphne`) | `LISTEN 0.0.0.0:8002 users:("daphne",pid=77838,fd=13)` |
| **8003** | FastAPI (read path, `run_fastapi.py` → `uvicorn 0.0.0.0:8003`) | `start_trading.sh` (`$PYTHON run_fastapi.py` → fastapi_app/main.py with `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS=1`) | same | same (unchanged) | `LISTEN 0.0.0.0:8003 users:("python3.10",pid=78022,fd=14)` |
| **3000** | React/Vite (`frontend` dev server) | `start_trading.sh` (`npm --prefix frontend run dev`) | same | same | `LISTEN 127.0.0.1:3000 users:("node",pid=78174,fd=20)` |
| **6379** | Redis (broker + cache + Channels layer) | `start_trading.sh` (ping check → `systemctl start redis-server` or `redis-server --daemonize`) + `redis-server.service (enabled)` | same | same | `LISTEN 127.0.0.1:6379` + `[::1]:6379` (`redis-server.service` enabled at boot) |
| **8080** | **Legacy** — `runserver 0.0.0.0:8080` (no Daphne, no feed) | `~/trade/start_all.sh` + `~/trade/start_trading_assistant.sh` (both now wrappers) | Active if wrappers run directly (would conflict) | **Deprecated** — wrappers delegate to 8002, no longer bind 8080 | **No listener** (`ss -tlnp` shows no 8080) |
| **9000** | **Legacy** — `runserver 9000` | `~/trade/trading_assistant/start.sh` (now wrapper) | Would bind 9000 if run | **Deprecated** — delegates to 8002 | **No listener** |

**Deduplication results:**
- **8080 is LEGACY development path** (old Django `runserver`, duplicate application server). Verified from `start_all.sh:15` (`runserver 0.0.0.0:8080`) and `start_trading_assistant.sh:16` (`runserver 0.0.0.0:8080 --noreload`). `start_trading.sh` never used 8080. **Do NOT kill 8080 blindly** — but audit shows **no current listener** and wrappers now prevent accidental 8080 binding.
- **Two Django startup paths DID exist**: 8080 via legacy wrappers vs 8002 via authoritative Daphne. Consolidation collapses to **one**: 8002 via `.venv/bin/daphne`. No competing Daphne process (single PID 77838 observed; `producer_health` gen=1, no duplicate).
- **Celery Beat ownership:** Exactly ONE beat via `worker -B` embedded in PID 77895 (main) + workers 78016/78021/78035/78043/78051. `start_trading.sh` refuses to start a second (`pgrep -f "celery.*(worker -B|[[:space:]]beat)"` guard). No duplicate beat observed.

---

## 11. Daphne Launcher Status

**Before fix (`start_trading.sh:17`):**
```bash
DAPHNE="$PYENV_PY -m daphne"
# expands to: /home/venkat/.pyenv/versions/3.10.14/bin/python3.10 -m daphne
# invoked as: nohup $DAPHNE -b 0.0.0.0 -p 8002 trading_assistant.asgi:application > logs/django.log 2>&1 &
# actual argv[0]: /home/venkat/trade/trading_assistant/.venv/lib/python3.10/site-packages/daphne/__main__.py
# basename: __main__.py  → startup_context → FALSE (no feed)
```

**After fix (`start_trading.sh:17-20`):**
```bash
DAPHNE="$DIR/.venv/bin/daphne"
# $DIR = /home/venkat/trade/trading_assistant (absolute, not CWD-dependent)
# .venv/bin/daphne header: #!/home/venkat/trade/trading_assistant/.venv/bin/python
# actual argv[0]: /home/venkat/trade/trading_assistant/.venv/bin/daphne
# basename: daphne  → startup_context → TRUE (feed allowed)
# invoked as: nohup $DAPHNE -b 0.0.0.0 -p 8002 trading_assistant.asgi:application
```

**Verification:**
- `ls -l .venv/bin/daphne` → `-rwxrwxr-x 237 Jun  4 09:29` with shebang `.venv/bin/python`.
- Live pre-fix: `ps aux | grep daphne` → `/home/venkat/.pyenv/versions/3.10.14/bin/python3.10 -m daphne ...` (PID 56033, 12:12, `python -m daphne`).
- Live post-fix: `ps aux | grep daphne` → `/home/venkat/trade/trading_assistant/.venv/bin/python /home/venkat/trade/trading_assistant/.venv/bin/daphne ...` (PID 77838, 13:37) + `cat /proc/<pid>/cmdline` confirms `.venv/bin/daphne`.
- `ss -tlnp` → `0.0.0.0:8002 users:("daphne",pid=77838,fd=13)` (kernel reports `daphne`, not `python3.10`, confirming direct entrypoint).
- Health check loop in `start_trading.sh:75-78` (`curl ... | grep -q "302\|200"`) passed post-fix (HTTP 302 observed).

**Other Daphne launchers (not changed):**
- `docker-compose.yml: web` → `daphne -b 0.0.0.0 -p 8002` (bare `daphne` on PATH, basename `daphne` → TRUE, correct).
- `Dockerfile CMD` → `["daphne", ...]` (TRUE).
- `render.yaml startCommand` → `daphne -b 0.0.0.0 -p $PORT` (TRUE).
- `AGENTS.md` ad-hoc snippet (`nohup .venv/bin/daphne ... > /tmp/daphne.log &`) — correct, matches fix.

---

## 12. startup_context Behavior

**Policy (`startup_context.py:102-132`):**

1. `FASTAPI_DISABLE_DJANGO_READY_SIDE_EFFECTS=1` → FALSE (FastAPI sets this)
2. `REALTIME_SERVICES_ENABLED=1` → TRUE (explicit opt-in)
3. pytest active → FALSE
4. Celery argv → FALSE
5. `manage.py <not runserver>` → FALSE; `runserver` requires `--noreload` or `RUN_MAIN=true`
6. **Serving server** → TRUE iff `basename(argv[0])` in `{"daphne","uvicorn","gunicorn","hypercorn"}` or `basename.startswith("daphne")` or any token equals serving token
7. Else → FALSE (fail-closed)

**Critical defect (pre-fix):**

- `python -m daphne` sets `sys.argv[0]` to `.../site-packages/daphne/__main__.py` (verified: `__main__.py` is 3 lines: `from daphne.cli import CommandLineInterface; CommandLineInterface.entrypoint()`). Basename is `__main__.py`, tokens are `[".../__main__.py","-b","0.0.0.0","-p","8002","trading_assistant.asgi:application"]` — no token equals `daphne`, so `_serving_process("__main__.py")` → FALSE, `realtime_services_allowed()` → FALSE.
- Therefore `optionchain.apps.ready()` early-returns, **never calls** `data_cache.start_background_feed()` or `upstox_ws.start_feed()`, **never registers** `VPIE`/`ExecutionGuard` listeners. Logs showed `feed 999s old` every minute and `AppConfig.ready()` produced no feed threads; `producer_health()` was `FAILED/no_heartbeat` (gen 0, started False) for the 56033 process (12:12→13:37).
- `.venv/bin/daphne` sets `sys.argv[0]` to `.../.venv/bin/daphne`, basename `daphne` → TRUE, feed starts. Docker/render bare `daphne` also TRUE.

**Post-fix validation:**

- Simulated in Python: `fake_argv_m = [".../daphne/__main__.py","-b","..."]` → `allowed FALSE` (correct); `fake_argv_bin = [".../.venv/bin/daphne","-b","..."]` → `allowed TRUE`.
- Live: after restart via `.venv/bin/daphne`, `producer_health()` → `HEALTHY` (gen 1, `started True`, `thread_alive True`, `data_fresh True`, `progress_fresh True`, `age_max 6.9s`, `threshold 45.0`, `state HEALTHY`); `data_cache.Angel One real-time cache feed started.` logged once at `13:37:32`; no `feed 999s old` spam after that (only healthy channel-over-capacity INFO, expected when WebSocket consumers saturate groups).

---

## 13. Changes Made

**File: `trading_assistant/start_trading.sh` (authoritative launcher)**

- Line 17: `DAPHNE="$PYENV_PY -m daphne"` → `DAPHNE="$DIR/.venv/bin/daphne"` with comment explaining the verified direct entrypoint and why `python -m daphne` fails the startup gate (`__main__.py` → FALSE vs `daphne` → TRUE). `DIR` is absolute (`$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)`) so path is not CWD-dependent. Arguments unchanged (`-b 0.0.0.0 -p 8002 trading_assistant.asgi:application`).

**File: `tests/test_realtime_startup_context.py`**

- `test_serving_processes_are_allowed` parametrized allowed set: removed `["python","-m","daphne",...]` (id `daphne pym`) which incorrectly mocked argv as containing a `daphne` token; replaced with `["/home/venkat/trade/trading_assistant/.venv/bin/daphne",...]` (id `daphne bin venv`). `["python","-m","uvicorn",...]` (id `uvicorn pym`) → `["uvicorn",...]` (id `uvicorn bin`) to avoid same `__main__.py` artifact (consistent with policy). Bin + runserver cases retained.
- `test_non_serving_processes_are_blocked`: added realistic `python -m daphne` blocked case with real argv `[".../.venv/lib/python3.10/site-packages/daphne/__main__.py","-b","0.0.0.0","-p","8002",...]` (id `daphne pym via __main__.py (real)`), with comment explaining the old mock was inaccurate and the gate intentionally rejects it. This ensures the test **does not claim `python -m daphne` is valid**.
- `test_pytest_active_always_blocks`: argv changed from `["python","-m","daphne",...]` to `[".../.venv/bin/daphne",...]` (env wins, so result same FALSE, but now uses valid serving argv).
- `test_fastapi_disable_env_wins`: same argv change to bin path.
- `test_daphne_still_starts_producers`: argv changed to bin path (still asserts `start_feed` and `register_heartbeat_on_ws` called).
- **New test:** `test_python_m_daphne_does_not_start_producers` — asserts `realtime_services_allowed() is False` for the real `__main__.py` argv and that `AppConfig.ready()` starts no producers (all mocks not called). Locks the fail-closed behavior.

**Wrapper conversions (delegate to ONE launcher, no duplicated logic):**

- `~/trade/start_all.sh` → DEPRECATED wrapper: sets `AUTH="$DIR/trading_assistant/start_trading.sh"`, prints `⚠  start_all.sh is a DEPRECATED wrapper — delegating...`, then `exec bash "$AUTH" "$@"`. Legacy `runserver 8080 + ngrok + daily_auto_update` block commented out below with `# --- LEGACY (disabled) ---`. `set -euo pipefail` added.
- `~/trade/start_trading_assistant.sh` → same pattern, message notes `runserver 8080 --noreload only`.
- `~/trade/trading_assistant/start.sh` → DEPRECATED wrapper inside repo: `AUTH="$DIR/start_trading.sh"`, message notes `runserver 9000 + Celery only`. Legacy block commented out.
- `~/trade/trading_assistant/start_celery.sh` → annotated as **UTILITY — Celery-only starter (not authoritative)**, header warns: D3 guard lives in `start_trading.sh`; running this while another beat is active duplicates scheduler.

**File: `trading_assistant/stop_trading.sh`**

- Enhanced `Daphne`/`port` handling: kept `pkill -f "daphne.*trading_assistant"` but added fallback `fuser -k 8002/tcp`, `8003/tcp`, `3000/tcp` with `✅ ... freed (fuser)` messages to catch orphaned listeners regardless of `python -m daphne` vs `.venv/bin/daphne` argv shape. Updated header echo to `Stopping TradeAssist (authoritative: Daphne 8002 + Celery + FastAPI 8003 + Vite 3000)...` and added comments: feed producers are threads inside Daphne, Celery beat is `worker -B` so no separate kill.

**No other file changed.** All changes are minimal, reversible, and scoped to startup/test.

---

## 14. Files Deliberately NOT Deleted

Per “Do NOT blindly delete scripts” + “Do not delete any startup script until its dependency/usage analysis is complete”:

- `~/trade/start_all.sh` — **NOT deleted**; converted to wrapper (see §13). Reason: could be referenced by `@reboot` cron, muscle memory, or `TRUEDATA_INTEGRATION.md` workflow; deletion would be destructive. Kept for audit with legacy block preserved.
- `~/trade/start_trading_assistant.sh` — **NOT deleted**; wrapper. Same rationale.
- `~/trade/trading_assistant/start.sh` — **NOT deleted**; wrapper. Still tracked by git; removal would appear as deletion in diff and break any manual `bash start.sh` habit.
- `~/trade/trading_assistant/start_celery.sh` — **NOT deleted**; utility with warning header. Useful for isolated Celery restart during debugging.
- `~/trade/cloudflared_2025.5.0` — **NOT deleted**; 37 MB duplicate binary but removing it without confirming which `cloudflared` path the systemd unit or user scripts expect would be risky. Keep; clean up later explicitly if desired.
- `/etc/systemd/system/cloudflared-sivround.service` — **NOT disabled/deleted**; already disabled/inactive, but deleting would remove the provisioned tunnel config (`sivround`) that may be needed for prod OAuth (trade.sivround.com).
- `nginx/nginx.conf` — **NOT deleted**; production template, not part of local startup but required for prod deploy.
- `docker-compose.yml` / `Dockerfile` / `render.yaml` — **NOT modified**; container deploy paths use bare `daphne` (correct) and are not competing with local `start_trading.sh`.
- `run_fastapi.py` / `trading_assistant/asgi.py` / `trading_assistant/settings.py` / `startup_context.py` — **NOT modified** (policy is correct; only launcher was wrong).
- No `git reset`/`restore`/`checkout`/`clean`/`stash`/`revert` executed (per safety rule).

---

## 15. Files Proposed for Deletion, If Any

**None proposed for immediate deletion.** If a future cleanup is desired, recommend this staged plan (requires explicit approval per Safety rule 5):

| File | Why Obsolete | Who References It (after wrapping) | What Replaces It | Risk | Validation Before Deleting |
|------|-------------|-----------------------------------|------------------|------|----------------------------|
| `~/trade/cloudflared_2025.5.0` (duplicate) | `/usr/local/bin/cloudflared` + `~/.local/bin/cloudflared` already exist; 37 MB duplicate | Nothing | System binaries | Very Low — but confirm `which cloudflared` resolves | `which cloudflared; ls -l /usr/local/bin/cloudflared ~/.local/bin/cloudflared` + check unit `ExecStart` points to `/usr/local/bin/cloudflared` (it does) |
| `~/trade/start_all.sh`, `~/trade/start_trading_assistant.sh`, `~/trade/trading_assistant/start.sh` (after 30-day wrapper period) | Wrappers only delegate; no logic | Nothing after grep | `trading_assistant/start_trading.sh` | Low — but wait for no cron/alias hits | `crontab -l; grep -r "start_all\|start_trading_assistant\|\"start.sh\"" ~/trade --include="*.sh" --include="*.md" --include="*.cron"` + observe 30 days of no invocations (`stat` atime) |
| `~/trade/.env.tunnel` (placeholder) | Contains `NGROK_DOMAIN=YOUR_STATIC_DOMAIN_HERE.ngrok-free.app` — never set | Nothing | `.env` with real domain if ngrok adopted | None | Check no script sources it (`grep -r ".env.tunnel"` — none) |

**Do NOT delete until §6/§7/§8 tunnel decision is finalized (Cloudflare vs ngrok vs nginx-only for prod) and docs updated (remove stale ngrok table row).**

---

## 16. Tests

**Focused tests run (per Phase 10):**

```
.venv/bin/python -m pytest tests/test_realtime_startup_context.py -v
  29 passed, 2 warnings (RemovedInDjango50Warning USE_L10N, RemovedInDjango51Warning STATICFILES_STORAGE)

.venv/bin/python -m pytest tests/test_upstox_ws_v3_tick_path.py tests/test_optionchain_producer_watchdog.py -v
  58 passed, 2 warnings (same)

.venv/bin/python manage.py check
  System check identified no issues (0 silenced).
```

**Key test deltas (see §13):**

- `test_serving_processes_are_allowed` now expects **bin** `daphne`/`uvicorn`/`gunicorn`; removed unrealistic `python -m daphne` allowed case.
- `test_non_serving_processes_are_blocked` now includes **real** `__main__.py` argv blocked case.
- New `test_python_m_daphne_does_not_start_producers` locks fail-closed.
- `test_daphne_still_starts_producers` uses bin path and still passes (feed starts).
- No thread leak in test harness (`test_no_realtime_threads_running_in_test_harness` passes; `ao-cache-feed`/`upstox-ws-feed`/`tg-poll`/`vpie` absent).

**Coverage:** `test_realtime_startup_context.py` covers policy table (6 allowed, 11 blocked, pytest/opt-in/fastapi wins, helper predicates, AppConfig.ready integration). `test_upstox_ws_v3_tick_path.py` covers V3 frame builders (`fullFeed.marketFF/indexFF/ltpc/firstLevelWithGreeks`), malformed rejection, reconnect, no order path. `test_optionchain_producer_watchdog.py` covers health state machine, watchdog restart/escalate, generation guard, deadline bounds, producer_health reader, observability.

**Not run:** Full suite (`pytest` all) — would take >2 min and is not required by Phase 10 (focused tests only). No test was modified to weaken policy.

---

## 17. Live Validation

**Pre-fix live (12:12→13:37, PID 56033 `python -m daphne`):**

- `ps aux | grep daphne` → `/home/venkat/.pyenv/versions/3.10.14/bin/python3.10 -m daphne -b 0.0.0.0 -p 8002 ...`
- `producer_health()` → `{'status':'FAILED','reason':'no_heartbeat'}` , `payload {'gen':0,'started':False,'thread_alive':False, last_refresh:{}, state:'FAILED'}`
- `logs/django.log` → `generate_trade_signal_for_index: NIFTY cache is 999s old ... refusing`, `OI snapshot skipped for NIFTY — feed 999s old`, `Orderflow capture skipped`, `CircuitBreaker[ws] TRIPPED: No index has a fresh WS heartbeat`, `feed 999s old` every minute.
- Verdict: **dead feed confirmed** — `startup_context` gate FALSE, producer never started, signal engine blind.

**Fix applied then live restart (13:37):**

```bash
bash stop_trading.sh   # killed Daphne 8002, FastAPI 8003, Vite 3000, Celery (pids 56033/56056/56069/56225)
bash start_trading.sh  # authoritative launcher  → Redis Already running → migrate No migrations → Daphne PID 77838 → Celery PID 77895 → FastAPI PID 78022 → Vite PID 78153 → Health Check 302/200/200/200, Celery ready
```

**Post-fix live (PID 77838 `.venv/bin/daphne`):**

- `ps aux | grep daphne` → `/home/venkat/trade/trading_assistant/.venv/bin/python /home/venkat/trade/trading_assistant/.venv/bin/daphne -b 0.0.0.0 -p 8002 ...` (direct entrypoint)
- `ss -tlnp` → `0.0.0.0:8002 users:("daphne",pid=77838)` (kernel now reports `daphne`, not `python3.10`), `0.0.0.0:8003 users:("python3.10",pid=78022)`, `127.0.0.1:3000 users:("node",pid=78174)`, `127.0.0.1:6379` (Redis)
- `logs/django.log` → `INFO 13:37:32 Angel One real-time cache feed started.` (once, at startup; no repeat 999s spam); subsequent logs are `channels over capacity` (healthy WebSocket group backpressure, not error).
- `producer_health()` (after 5–15 s):
  ```json
  {"status":"HEALTHY","state":"HEALTHY","age":10.5,
   "payload":{"key":"optchain:health","gen":1,"pid":77838,"started":true,"thread_alive":true,
   "thread_id":134976961504832,
   "last_refresh":{"NIFTY":1789546088.93,"SENSEX":1789546092.40,"BANKNIFTY":1789546095.84},
   "age_max":6.9,"progress_ago":0.4,"data_fresh":true,"progress_fresh":true,
   "restart_count":0,"last_restart_ts":null,"threshold":45.0,"state":"HEALTHY"}}
  ```
  Gen 1, restart 0, single thread, single Daphne PID — **no duplicate producer**.
- `ws_diagnostics()` → `{"state":"DISCONNECTED","connected":false,"ticks_received":0}` — Upstox WS not connected (expected: needs `upstox_access_token` in cache via `/marketdata/upstox/auth/`; no token yet, not a startup defect; feed heartbeat is from Angel One cache loop, which is HEALTHY). Verified `upstox_ws.py` is not invoked for broker orders (see §18).
- Duplicate checks: `ps aux | grep celery` → one main worker+beat (77895) + 4 forked workers; `pgrep -f "celery.*(worker -B|[[:space:]]beat)"` would refuse second beat (not tested by starting one); no second Daphne; no duplicate feed gen.
- `liveprice:*` Redis keys → 0 (expected before first ticks propagate via `ws_data_cache`? Actually Angel One loop populates `oc:NIFTY` etc.; `liveprice` is Upstox-WS path, which is disconnected pending auth — not a failure of the Daphne fix).

**Genuine live data observed:** YES — Angel One cache feed started, `optchain:health` heartbeat with fresh timestamps, Redis reachable, health state HEALTHY (not simulated). **Not** claimed: tick-by-tick Upstox quotes (requires auth token), nor end-to-end signal generation (would need market-hours + fresh cache — cache is now fresh, so signals will generate on next `generate_trade_signals` Celery beat run, currently every 5 min).

---

## 18. Broker Calls

**REAL_BROKER_CALLS = 0**

- No Upstox REST `fetch_market_quotes`/`fetch_option_chain` with live credentials beyond the existing background loop (Angel One `fetch_option_chain` every few seconds — this loop is **started by the fix**, but the loop itself is mocked in tests and not triggered manually here; live it runs as part of `data_cache` refresh, which is expected and not an order call).
- No `upstox_orders.place_order`/`cancel_order`, no `execute_auto_trade`, no `order_place` invoked.
- Verified via `grep -r "place_order\|cancel_order\|upstox_orders\|execute_auto_trade"` in `optionchain/upstox_ws.py` source: zero hits (test `test_feed_source_has_no_order_api_usage` passes).
- `run_fastapi.py` / `stream.py` / `diagnostics.py` are read-only (`wb` not used for orders).
- No Telegram poll auto-order path triggered.

---

## 19. Git Changes

**Repo root:** `/home/venkat/trade/trading_assistant` (git repo)

**Modified (not staged, not committed, per safety rules 13–14):**

- `start_trading.sh` — DAPHNE fix (`$PYENV_PY -m daphne` → `$DIR/.venv/bin/daphne`)
- `start.sh` — wrapped to delegate
- `start_celery.sh` — header annotated
- `stop_trading.sh` — fuser fallback + comments
- `tests/test_realtime_startup_context.py` — argv realism fix + new test

**Modified but outside repo (parent dir, not tracked):**

- `~/trade/start_all.sh` — wrapped
- `~/trade/start_trading_assistant.sh` — wrapped

**Git dirty diff stat (inside repo):**

```
 71 files changed, 8540 insertions(+), 4067 deletions(-) — includes pre-existing WIP
 5 files touched by this audit (see above) among them; other 66 are pre-existing tracked modifications (accounts, autotrade, frontend, marketdata, etc.) unrelated to startup consolidation.
```

**No git operations performed:** `git reset`/`checkout`/`restore`/`clean`/`stash`/`revert`/`add`/`commit` — none executed (per safety 12–14). `git diff --stat` and `git status --porcelain` were read-only.

**No secrets committed or exposed:** `.env` not modified; keys (UPSTOX, RAZORPAY, TELEGRAM) not logged.

---

## 20. Remaining Risks

| # | Risk | Severity | Mitigation |
|---|------|----------|------------|
| 1 | **Legacy wrappers still present** (3 files) — if someone runs `bash ~/trade/start_all.sh` directly, it now delegates correctly, but the old log path (`~/trade/logs/django.log`) is no longer used (authoritative is `trading_assistant/logs/` + `/tmp/vite.log`). Expectation mismatch. | Low | Wrappers print `⚠ DEPRECATED` and delegate; keep for 30 days then delete after confirming no cron/alias hits. |
| 2 | **Docs still claim ngrok** (`AGENTS.md`/`CLAUDE.md`/`PROJECT_REFERENCE.md` table row “Tunnel \| ngrok”, `start_trading.sh` comment “Redis → Daphne → Celery → ngrok”). Authoritative launcher never starts ngrok; docs are stale. | Low | Update docs to remove ngrok or make it opt-in (`START_NGROK=1 bash start_trading.sh`). Not done in this audit to keep scope minimal. |
| 3 | **Cloudflare vs ngrok ambiguity for prod.** `trade.sivround.com` is reserved but no tunnel is ACTIVE. Prod deploy will need to choose: (a) nginx + certbot on VM, (b) Cloudflare Tunnel (`sivround`), or (c) ngrok. Keeping both binaries/units increases confusion. | Medium | Decide before prod push: for Render, none needed; for self-hosted VM, prefer nginx + Cloudflare (systemd unit) **or** ngrok, not both. Document chosen path and disable the other. |
| 4 | **`.venv` Python symlink points to `/usr/bin/python3` (system)**, not pyenv, yet `start_trading.sh` sets `PYENV_PY=/home/venkat/.pyenv/.../python3.10` for `PYTHON`/`CELERY` but `DAPHNE` now uses `.venv/bin/daphne` which shebangs `.venv/bin/python` → system python 3.10.12 vs pyenv 3.10.14 mismatch is harmless but could diverge on packages. | Low | Either align `.venv` to pyenv (`python -m venv --copies` from pyenv) or set `DAPHNE` to absolute pyenv path via wrapper that still presents basename `daphne` (e.g., symlink `$PYENV_PY` as `daphne`). Current fix is validated (health HEALTHY), so keep. |
| 5 | **Upstox WS `DISCONNECTED`** post-restart (needs daily OAuth `upstox_access_token` via `/marketdata/upstox/auth/`). Not a startup defect, but feed heartbeat is only Angel One side; Upstox tick path (`liveprice:*`) will stay empty until auth. | Medium (operational) | Daily auth before 9:15 AM per `optionchain/upstox.py`; `is_authenticated()` helper can gate UI badge. Not required for audit. |
| 6 | **Vite log at `/tmp/vite.log`** (not `logs/vite.log`) — `stop_trading.sh` removes `logs/vite.pid` but not `/tmp/vite.log`; stale log accumulates. | Very Low | Move vite log to `$LOG/vite.log` in next polish (not done here to keep minimal). |
| 7 | **stop_trading.sh pattern `pkill -f "vite"`** is broad (kills any vite process, not just `frontend`). | Very Low | Could tighten to `vite.*frontend` or `node.*vite`, but current is acceptable for dev. |
| 8 | **No live signal generation proven end-to-end** (market was presumably closed or cache just refreshed; Celery beat runs every 5 min 9:20–15:25). `producer_health` is HEALTHY, so signals will generate when schedule fires, but not witnessed in this window. | Low | Re-check during market hours via `TradeSignal.objects.filter(generated_at__date=today)` after next beat. |

---

## Final Status

**STARTUP_CONSOLIDATION_COMPLETE_WITH_LEGACY_SCRIPTS**

- **One authoritative startup implementation:** `~/trade/trading_assistant/start_trading.sh` (DAPHNE now `.venv/bin/daphne`, absolute via `$DIR`, verified HEALTHY, single gen, no duplicate beat/producer, ports 8002/8003/3000/6379 owned).
- **One authoritative service ownership model:** 8002 Daphne, 8003 FastAPI, 3000 Vite, 6379 Redis — no competing 8080/9000 listeners.
- **No duplicate Daphne/feed producers, no duplicate Celery Beat, no conflicting ports, no accidental dead-feed startup** (dead `python -m daphne` path fixed), **no hidden Cloudflare/ngrok dependency** (both classified DORMANT/REFERENCED, not launched by authoritative path).
- **Legacy scripts preserved as non-duplicating wrappers** (no deleted file, no blind cleanup). Safe to stop after this report — no new phase auto-started.

---

*Evidence: `ps aux`, `ss -tlnp`, `producer_health()` JSON, `logs/django.log`, `startup_context.py` policy simulation, `pytest` 87 passed, `manage.py check` 0 issues, `git status` uncommitted. REAL_BROKER_CALLS=0. No stage/commit.*
