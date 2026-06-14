#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
#  TradeAssist — Master Start Script
#  Usage:  bash start_trading.sh
#  Stop:   bash stop_trading.sh
# ─────────────────────────────────────────────────────────────────────────────
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

PYTHON="$DIR/.venv/bin/python"
CELERY="$DIR/.venv/bin/celery"
DAPHNE="$DIR/.venv/bin/daphne"
LOG="$DIR/logs"
mkdir -p "$LOG"

PORT=8002
NGROK_PORT=8002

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
pkill -f "ngrok http $NGROK_PORT" 2>/dev/null && warn "Killed old ngrok" || true
sleep 1
ok "Clean"

# ── 1. Redis ──────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[1/4] Redis...${RESET}"
if redis-cli ping > /dev/null 2>&1; then
    ok "Already running"
else
    sudo systemctl start redis-server 2>/dev/null \
        || sudo systemctl start redis 2>/dev/null \
        || redis-server --daemonize yes --loglevel warning
    sleep 1
    redis-cli ping > /dev/null 2>&1 && ok "Started" || { fail "Redis failed"; exit 1; }
fi

# ── 2. Django (Daphne ASGI + WebSocket) ──────────────────────────────────────
echo ""
echo -e "${BOLD}[2/4] Database migrations...${RESET}"
"$PYTHON" manage.py migrate --noinput 2>&1 | tail -3 || warn "Migration issue (non-fatal)"
ok "Migrations done"

echo ""
echo -e "${BOLD}[3/4] Django / Daphne (port $PORT)...${RESET}"
nohup "$DAPHNE" -p "$PORT" trading_assistant.asgi:application \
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
nohup "$CELERY" -A trading_assistant worker -B \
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

# ── ngrok tunnel ──────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}[+] ngrok tunnel (port $NGROK_PORT)...${RESET}"
nohup ngrok http "$NGROK_PORT" \
    --log=stdout \
    --log-level=warn \
    > "$LOG/ngrok.log" 2>&1 &
NGROK_PID=$!
echo "$NGROK_PID" > "$LOG/ngrok.pid"

NGROK_URL=""
for i in $(seq 1 10); do
    sleep 1
    NGROK_URL=$(curl -s http://127.0.0.1:4040/api/tunnels 2>/dev/null \
        | python3 -c "
import sys, json
try:
    d = json.load(sys.stdin)
    tunnels = d.get('tunnels', [])
    https = [t['public_url'] for t in tunnels if t['public_url'].startswith('https')]
    print(https[0] if https else '')
except: pass
" 2>/dev/null)
    [ -n "$NGROK_URL" ] && break
done
[ -n "$NGROK_URL" ] && ok "Tunnel active" || warn "ngrok URL not ready — check $LOG/ngrok.log"

# ── Health check ──────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}─────────────── Health Check ──────────────────${RESET}"

DJANGO_CODE=$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:$PORT/" 2>/dev/null)
if [ "$DJANGO_CODE" = "302" ] || [ "$DJANGO_CODE" = "200" ]; then
    ok "Django responding (HTTP $DJANGO_CODE)"
else
    warn "Django HTTP $DJANGO_CODE"
fi

REDIS_OK=$(redis-cli ping 2>/dev/null)
[ "$REDIS_OK" = "PONG" ] && ok "Redis PONG" || warn "Redis: $REDIS_OK"

CELERY_OK=$(grep -m1 "ready\|celery@" "$LOG/celery.log" 2>/dev/null || true)
[ -n "$CELERY_OK" ] && ok "Celery ready" || info "Celery warming up..."

# ── Summary ───────────────────────────────────────────────────────────────────
echo ""
echo -e "${BOLD}━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━${RESET}"
echo -e "${GREEN}${BOLD}  ✅ TradeAssist is LIVE${RESET}"
echo ""
echo -e "  ${BOLD}Local:${RESET}  http://127.0.0.1:$PORT/"
if [ -n "$NGROK_URL" ] && [[ "$NGROK_URL" == https* ]]; then
    echo -e "  ${BOLD}Public:${RESET} ${GREEN}${BOLD}$NGROK_URL${RESET}"
fi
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
