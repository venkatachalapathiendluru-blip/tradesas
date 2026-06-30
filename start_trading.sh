#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
#  TradeAssist — Master Start Script
#  Usage:  bash start_trading.sh
#  Stop:   bash stop_trading.sh
# ─────────────────────────────────────────────────────────────────────────────
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

# Use pyenv Python 3.10.14 (system python3.10 binary is corrupted/checksums mismatch)
PYENV_PY="/home/venkat/.pyenv/versions/3.10.14/bin/python3.10"
export PYTHONPATH="$DIR/.venv/lib/python3.10/site-packages"
PYTHON="$PYENV_PY"
CELERY="$PYENV_PY -m celery"
DAPHNE="$PYENV_PY -m daphne"
LOG="$DIR/logs"
mkdir -p "$LOG"

PORT=8002
# Tunnel: set TUNNEL=cloudflared or TUNNEL=ngrok (default: cloudflared if config exists)
if command -v cloudflared &>/dev/null && [ -f "$HOME/.cloudflared/config.yml" ]; then
    TUNNEL="${TUNNEL:-cloudflared}"
else
    TUNNEL="${TUNNEL:-ngrok}"
fi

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
echo -e "${BOLD}[0/4] Cleaning up stale processes...${RESET}"
pkill -f "daphne.*trading_assistant" 2>/dev/null && warn "Killed old Daphne" || true
pkill -f "manage.py runserver" 2>/dev/null && warn "Killed old Django" || true
pkill -f "celery.*trading_assistant" 2>/dev/null && warn "Killed old Celery" || true
pkill -f "ngrok http $PORT" 2>/dev/null && warn "Killed old ngrok" || true
sleep 1
ok "Clean"

# ── 1. Redis ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[1/4] Redis...${RESET}"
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
echo -e "${BOLD}[2/4] Database migrations...${RESET}"
"$PYTHON" manage.py migrate --noinput 2>&1 | tail -3 || warn "Migration issue (non-fatal)"
ok "Migrations done"

echo ""
echo -e "${BOLD}[3/4] Django / Daphne (port $PORT)...${RESET}"
nohup $DAPHNE -b 0.0.0.0 -p "$PORT" trading_assistant.asgi:application \
    > "$LOG/django.log" 2>&1 &
DJANGO_PID=$!
echo "$DJANGO_PID" > "$LOG/django.pid"
for i in $(seq 1 15); do
    curl -s -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/" 2>/dev/null | grep -q "302\|200" && break
    sleep 1
done
if kill -0 "$DJANGO_PID" 2>/dev/null; then
    ok "Running (PID $DJANGO_PID)"
else
    fail "Django failed — check $LOG/django.log"
    tail -20 "$LOG/django.log"
    exit 1
fi

# ── 3. Celery worker + beat ───────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[4/4] Celery worker + beat (signals & Telegram alerts)...${RESET}"
rm -f celerybeat-schedule celerybeat-schedule.db 2>/dev/null || true
nohup $CELERY -A trading_assistant worker -B \
    --loglevel=warning \
    --logfile="$LOG/celery.log" \
    > /dev/null 2>&1 &
CELERY_PID=$!
echo "$CELERY_PID" > "$LOG/celery.pid"
sleep 4
if kill -0 "$CELERY_PID" 2>/dev/null; then
    ok "Running (PID $CELERY_PID)"
else
    fail "Celery failed — check $LOG/celery.log"
    tail -20 "$LOG/celery.log"
    exit 1
fi

# ── Tunnel (Cloudflare Tunnel or ngrok) ────────────────────────────────────────
echo ""
if [ "$TUNNEL" = "cloudflared" ]; then
    echo -e "${BOLD}[+] Cloudflare Tunnel (port $PORT)...${RESET}"
    CLOUDFLARED_LOG="$LOG/cloudflared.log"
    nohup cloudflared tunnel --no-autoupdate run \
        > "$CLOUDFLARED_LOG" 2>&1 &
    TUNNEL_PID=$!
    echo "$TUNNEL_PID" > "$LOG/cloudflared.pid"

    # Read tunnel URL from config
    TUNNEL_URL=$(grep -oP 'https?://[a-z0-9.-]+' "$HOME/.cloudflared/config.yml" 2>/dev/null | grep -v "http://localhost" | head -1)
    [ -z "$TUNNEL_URL" ] && TUNNEL_URL="https://sivround.com"
else
    echo -e "${BOLD}[+] ngrok tunnel (port $PORT)...${RESET}"
    nohup ngrok http "$PORT" \
        --log=stdout \
        --log-level=warn \
        > "$LOG/ngrok.log" 2>&1 &
    TUNNEL_PID=$!
    echo "$TUNNEL_PID" > "$LOG/ngrok.pid"

    TUNNEL_URL=""
    for i in $(seq 1 10); do
        sleep 1
        TUNNEL_URL=$(curl -s http://127.0.0.1:4040/api/tunnels 2>/dev/null \
            | "$PYENV_PY" -c "
import sys, json
try:
    d = json.load(sys.stdin)
    tunnels = d.get('tunnels', [])
    https = [t['public_url'] for t in tunnels if t['public_url'].startswith('https')]
    print(https[0] if https else '')
except: pass
" 2>/dev/null)
        [ -n "$TUNNEL_URL" ] && break
    done
fi
[ -n "$TUNNEL_URL" ] && ok "Tunnel active: $TUNNEL_URL" || warn "Tunnel URL not ready — check $LOG"

# ── Health check ──────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}─────────────── Health Check ──────────────────${RESET}"

DJANGO_CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/" 2>/dev/null)
if [ "$DJANGO_CODE" = "302" ] || [ "$DJANGO_CODE" = "200" ]; then
    ok "Django responding (HTTP $DJANGO_CODE)"
else
    warn "Django HTTP $DJANGO_CODE"
fi

REDIS_OK=$("$PYTHON" -c "import redis; print(redis.Redis('localhost').ping())" 2>/dev/null)
[ "$REDIS_OK" = "True" ] && ok "Redis PONG" || warn "Redis check: $REDIS_OK"

CELERY_OK=$(grep -m1 "ready\|celery@" "$LOG/celery.log" 2>/dev/null || true)
[ -n "$CELERY_OK" ] && ok "Celery ready" || info "Celery warming up..."

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo -e "${GREEN}${BOLD}  ✅ TradeAssist is LIVE${RESET}"
echo ""
echo -e "  ${BOLD}Local:${RESET}  http://127.0.0.1:$PORT/"
if [ -n "$TUNNEL_URL" ]; then
    echo -e "  ${BOLD}Public:${RESET} ${GREEN}${BOLD}$TUNNEL_URL${RESET}"
fi
echo -e "  ${BOLD}Tunnel:${RESET} $TUNNEL"
echo ""
echo -e "  ${BOLD}Key pages:${RESET}"
echo -e "     /marketdata/daily-setup/       Daily trade setup"
echo -e "     /marketdata/safety/            Option buyer safety"
echo -e "     /marketdata/backtest/          Backtest system"
echo -e "     /marketdata/night-plan/        Night holding plan"
echo -e "     /marketdata/patterns/          Pattern detection"
echo -e "     /marketdata/monitor/           Market monitor"
echo -e "     /sniper/dashboard/             Sniper dashboard"
echo -e "     /option-reversals/             Option reversals"
echo -e "     /option_chain/                 Option chain"
echo -e "     /market-intelligence/trade-plans/   Trade plans"
echo -e "     /dashboard/                    Main dashboard"
echo -e "     /admin/                        Django admin"
echo ""
echo -e "  ${BOLD}Logs:${RESET}"
echo -e "     tail -f $LOG/django.log"
echo -e "     tail -f $LOG/celery.log"
echo ""
echo -e "  ${BOLD}Stop:${RESET} bash stop_trading.sh"
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo ""
