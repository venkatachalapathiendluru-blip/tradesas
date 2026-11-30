#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
#  TradeAssist — Master Start Script
#  Usage:  bash start_trading.sh
#  Stop:   bash stop_trading.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

PYENV_PY="$DIR/venv/bin/python"
export PYTHONPATH="$DIR/venv/lib/python3.10/site-packages"
PYTHON="$PYENV_PY"
CELERY="$PYENV_PY -m celery"
DAPHNE="$DIR/venv/bin/daphne"
LOG="$DIR/logs"
mkdir -p "$LOG"

PORT=8002

# Exit tasks (SL/target/EOD) get their own queue + worker so slow AI tasks on
# the main pool cannot delay them (trading_assistant/celery_routing.py). Set
# before Daphne so every publisher routes the same way. 0 = old single queue.
export CELERY_DEDICATED_EXIT_QUEUE="${CELERY_DEDICATED_EXIT_QUEUE:-1}"

# ── Colour helpers ────────────────────────────────────────────────────────────
RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'
BLUE='\033[0;34m'; BOLD='\033[1m'; RESET='\033[0m'
ok()   { echo -e "      ${GREEN}✅ $*${RESET}"; }
warn() { echo -e "      ${YELLOW}⚠  $*${RESET}"; }
fail() { echo -e "      ${RED}❌ $*${RESET}"; }
info() { echo -e "      ${BLUE}ℹ  $*${RESET}"; }

echo ""
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo -e "${BOLD}  TradeAssist — Starting all services${RESET}"
echo -e "  $(date '+%A %d %B %Y %I:%M %p')"
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"

# ── 0. Kill stale processes ───────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[0/7] Cleaning up stale processes...${RESET}"
fuser -k 8002/tcp 2>/dev/null && warn "Killed old Daphne (8002)" || true
fuser -k 8003/tcp 2>/dev/null && warn "Killed old FastAPI (8003)" || true
fuser -k 3000/tcp 2>/dev/null && warn "Killed old Vite (3000)" || true
pkill -f "celery.*trading_assistant" 2>/dev/null && warn "Killed old Celery" || true
# Celery's warm shutdown finishes running tasks first (11–40 s typical; up to
# ~150 s when an NVIDIA translation task is running — its hard limit). The
# old `sleep 1` let step 3 see the still-exiting beat, refuse to start a second
# one and exit — leaving NO Celery and never starting FastAPI/Vite
# (16 Oct 2026 09:53: workers down until 12:21). Wait for a real exit.
for _i in $(seq 1 200); do
    pgrep -f "[c]elery -A trading_assistant worker" >/dev/null 2>&1 || break
    sleep 1
done
if pgrep -f "[c]elery -A trading_assistant worker" >/dev/null 2>&1; then
    warn "Celery still shutting down after 200 s — forcing stop (all worker processes, no orphan beat)"
    pkill -9 -f "[c]elery -A trading_assistant worker" 2>/dev/null || true
    sleep 2
fi
ok "Clean"

# ── 1. Redis ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[1/7] Redis...${RESET}"
if "$PYTHON" -c "import redis; redis.Redis('localhost').ping()" 2>/dev/null; then
    ok "Already running"
else
    # Try systemctl, then fallback to starting manually
    sudo systemctl start redis-server 2>/dev/null \
        || sudo systemctl start redis 2>/dev/null \
        || { "$PYTHON" -c "import subprocess; subprocess.run(['redis-server','--daemonize','yes','--loglevel','warning'])" 2>/dev/null; }
    sleep 2
    "$PYTHON" -c "import redis; redis.Redis('localhost').ping()" 2>/dev/null \
        && ok "Started" \
        || { fail "Redis failed"; exit 1; }
fi

# ── 2. Django (Daphne ASGI + WebSocket) ──────────────────────────────────────
echo ""
echo -e "${BOLD}[2/7] Database migrations...${RESET}"
"$PYTHON" manage.py migrate --noinput 2>&1 | tail -3 || warn "Migration issue (non-fatal)"
ok "Migrations done"

echo ""
echo -e "${BOLD}[2/7] Django / Daphne (port $PORT)...${RESET}"
# stdout goes to its own file: django.log is written by Django's file handler,
# and sharing it truncated it on every start and duplicated every line.
nohup $DAPHNE -b 0.0.0.0 -p "$PORT" trading_assistant.asgi:application \
    >> "$LOG/daphne.log" 2>&1 &
DJANGO_PID=$!
echo "$DJANGO_PID" > "$LOG/django.pid"
for i in $(seq 1 15); do
    curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" 2>/dev/null | grep -q "302\|200" && break
    sleep 1
done
if kill -0 "$DJANGO_PID" 2>/dev/null; then
    ok "Running (PID $DJANGO_PID)"
else
    fail "Django failed — check $LOG/daphne.log"
    tail -20 "$LOG/daphne.log"
    exit 1
fi

# ── 3. Celery worker + beat ───────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[3/7] Celery worker + beat (signals & Telegram alerts)...${RESET}"
# ONE authoritative Celery Beat scheduler (D3): duplicate beats would fire
# signals/warnings twice, so a second one is never started.
#
# The check is scoped to THIS project ("-A trading_assistant"). The old generic
# pattern "celery.*(worker -B|[[:space:]]beat)" also matched the OTHER app on
# this box (fundflow's "celery -A app.workers.celery_app worker -B") and its
# false positive aborted the whole startup on 22 Oct 2026 09:10 — the run died
# here, so FastAPI (8003), Vite (3000) and the tunnel never came up.
#
# scripts/celery_ctl.sh (below) is the authority: it starts ONLY the missing
# roles, reaps orphans and refuses while any role is duplicated — so an
# already-running beat is reused, never doubled.
if pgrep -f "[c]elery -A trading_assistant (worker -B|beat)" >/dev/null 2>&1; then
    info "Celery beat for this project is already running — reusing it (no second beat, D3)"
fi
# Lid close / idle suspended the host in market hours (15, 16, 19 Oct) and
# every user's exits stopped. Hold a sleep inhibitor while the platform runs.
if KA_OUT=$(bash "$DIR/scripts/keep_awake.sh" start); then ok "$KA_OUT"; else warn "$KA_OUT"; fi
# Main worker + beat (queue celery) and, with the exit queue on, the exits
# worker (queue exits). celery_ctl.sh starts only missing roles, never twice.
if CTL_OUT=$(bash "$DIR/scripts/celery_ctl.sh" start); then
    while IFS= read -r line; do ok "$line"; done <<< "$CTL_OUT"
else
    while IFS= read -r line; do fail "$line"; done <<< "$CTL_OUT"
    fail "Celery failed — check $LOG/celery.log and $LOG/celery_exits.log"
    tail -20 "$LOG/celery.log"
    exit 1
fi
CELERY_PID=$(cat "$LOG/celery.pid" 2>/dev/null)

# ── 4. FastAPI (port 8003) ───────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[4/7] FastAPI (port 8003)...${RESET}"
nohup "$PYTHON" run_fastapi.py >> "$LOG/fastapi.log" 2>&1 &
FASTAPI_PID=$!
echo "$FASTAPI_PID" > "$LOG/fastapi.pid"
for i in $(seq 1 15); do
    curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:8003/health" 2>/dev/null | grep -q "200" && break
    sleep 1
done
if kill -0 "$FASTAPI_PID" 2>/dev/null; then
    ok "Running (PID $FASTAPI_PID)"
else
    fail "FastAPI failed — check $LOG/fastapi.log"
    tail -20 "$LOG/fastapi.log"
    exit 1
fi

# ── 5. Frontend Vite (port 3000) ──────────────────────────────────────────────
echo ""
echo -e "${BOLD}[5/7] Frontend Vite (port 3000)...${RESET}"
if [ -d "frontend" ] && [ -f "frontend/package.json" ]; then
    nohup npm --prefix frontend run dev > /tmp/vite.log 2>&1 &
    VITE_PID=$!
    echo "$VITE_PID" > "$LOG/vite.pid"
    for i in $(seq 1 20); do
        curl -s -o /dev/null "http://127.0.0.1:3000/" 2>/dev/null && break
        sleep 1
    done
    if kill -0 "$VITE_PID" 2>/dev/null; then
        ok "Running (PID $VITE_PID)"
    else
        warn "Vite failed — check /tmp/vite.log (non-fatal)"
    fi
else
    warn "frontend/ not found — skipping Vite (non-fatal)"
fi

# ── 6. Cloudflare Tunnel (trad.sivround.com) ──────────────────────────────────
echo ""
echo -e "${BOLD}[6/7] Cloudflare Tunnel (https://trad.sivround.com)...${RESET}"
if [ -x "$HOME/.local/bin/cloudflared" ]; then
    bash "$DIR/scripts/start_tunnel.sh"
    sleep 5
    if pgrep -f "cloudflared tunnel --config.*trad" >/dev/null 2>&1; then
        ok "Tunnel running → https://trad.sivround.com"
    else
        warn "Tunnel failed — check /tmp/cloudflared.log (run: cloudflared tunnel login to re-auth)"
    fi
else
    warn "cloudflared not installed (~/.local/bin/cloudflared) — skipping tunnel"
fi

# ── 7. Health check ───────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[7/7] Health Check ────────────────────────────${RESET}"

DJANGO_CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/" 2>/dev/null)
if [ "$DJANGO_CODE" = "302" ] || [ "$DJANGO_CODE" = "200" ]; then
    ok "Django responding (HTTP $DJANGO_CODE)"
else
    warn "Django HTTP $DJANGO_CODE"
fi

REDIS_OK=$("$PYTHON" -c "import redis; print(redis.Redis('localhost').ping())" 2>/dev/null)
[ "$REDIS_OK" = "True" ] && ok "Redis PONG" || warn "Redis check: $REDIS_OK"

FASTAPI_CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:8003/health" 2>/dev/null)
[ "$FASTAPI_CODE" = "200" ] && ok "FastAPI responding (HTTP $FASTAPI_CODE)" || warn "FastAPI HTTP $FASTAPI_CODE"

VITE_CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:3000/" 2>/dev/null)
[ "$VITE_CODE" = "200" ] && ok "Vite responding (HTTP $VITE_CODE)" || warn "Vite HTTP $VITE_CODE"

CELERY_OK=$(grep -m1 "ready\|celery@" "$LOG/celery.log" 2>/dev/null || true)
[ -n "$CELERY_OK" ] && ok "Celery ready" || info "Celery warming up..."

PUBLIC_CODE=$(curl -s -o /dev/null -w "%{http_code}" --max-time 15 "https://trad.sivround.com/" 2>/dev/null)
[ "$PUBLIC_CODE" = "302" ] || [ "$PUBLIC_CODE" = "200" ] && PUBLIC_CODE_TEXT="$PUBLIC_CODE" || PUBLIC_CODE_TEXT="?"
[ "$PUBLIC_CODE" = "302" ] || [ "$PUBLIC_CODE" = "200" ] && ok "Tunnel URL responding (HTTP $PUBLIC_CODE_TEXT)" || warn "Tunnel URL HTTP $PUBLIC_CODE_TEXT"

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo -e "${GREEN}${BOLD}  ✅ TradeAssist is LIVE${RESET}"
echo ""
echo -e "  ${BOLD}Local:${RESET}  http://127.0.0.1:$PORT/"
echo -e "  ${BOLD}Public:${RESET} https://trad.sivround.com/   (Cloudflare Tunnel)"
echo ""
echo -e "  ${BOLD}Key pages:${RESET}"
echo -e "     /marketdata/war-room/         Daily trade setup (renamed from daily-setup)"
echo -e "     /marketdata/risk-gauge/        Option buyer safety (renamed from safety)"
echo -e "     /marketdata/strategy-lab/      Backtest system (renamed from backtest)"
echo -e "     /marketdata/swing-brief/       Night holding plan (renamed from night-plan)"
echo -e "     /marketdata/candle-scanner/    Pattern detection (renamed from patterns)"
echo -e "     /marketdata/index-pulse/       Market monitor (renamed from monitor)"
echo -e "     /signal-log/                Signal history (single merged log)"
echo -e "     /sniper/dashboard/             Sniper dashboard"
echo -e "     /option-chain/                 Option chain (renamed from option_chain)"
echo -e "     /market-intelligence/trade-plans/   Trade plans"
echo -e "     /autotrade/portfolio/          AutoTrade P&L book"
echo -e "     /traps/                        Trap detector / SMC / GEX"
echo -e "     /dashboard/                    Main dashboard"
echo -e "     /admin/                        Django admin"
echo -e "     http://127.0.0.1:3000/         React frontend (/app/*)"
echo ""
echo -e "  ${BOLD}Logs:${RESET}"
echo -e "     tail -f $LOG/django.log"
echo -e "     tail -f $LOG/celery.log"
echo -e "     tail -f $LOG/fastapi.log"
echo ""
echo -e "  ${BOLD}Stop:${RESET} bash stop_trading.sh"
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo ""
