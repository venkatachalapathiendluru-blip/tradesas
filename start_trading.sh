#!/bin/bash
# ─────────────────────────────────────────────────────────────────────────────
#  Trading Assistant — Daily Start Script
#  Run this every morning before market opens (before 9:00 AM)
# ─────────────────────────────────────────────────────────────────────────────
set -e

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

PYTHON=".venv/bin/python"
LOG_DIR="$DIR/logs"
mkdir -p "$LOG_DIR"

echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  Trading Assistant — Starting all services"
echo "  $(date '+%A %d %B %Y %I:%M %p IST')"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"

# ── 1. Redis ──────────────────────────────────────────────────────────────────
echo ""
echo "[1/4] Redis..."
if redis-cli ping > /dev/null 2>&1; then
  echo "      ✅ Already running"
else
  sudo systemctl start redis-server 2>/dev/null || sudo systemctl start redis 2>/dev/null || redis-server --daemonize yes
  sleep 1
  redis-cli ping > /dev/null && echo "      ✅ Started" || { echo "      ❌ Redis failed to start"; exit 1; }
fi

# ── 2. Kill any stale processes ───────────────────────────────────────────────
echo ""
echo "[2/4] Cleaning up old processes..."
pkill -f "manage.py runserver" 2>/dev/null && echo "      Killed old Django" || true
pkill -f "run_fastapi.py" 2>/dev/null && echo "      Killed old FastAPI" || true
sleep 1

# ── 3. Django (port 8002) ─────────────────────────────────────────────────────
echo ""
echo "[3/4] Django (port 8002)..."
nohup $PYTHON manage.py runserver 8002 --noreload > "$LOG_DIR/django.log" 2>&1 &
DJANGO_PID=$!
echo $DJANGO_PID > "$LOG_DIR/django.pid"
sleep 3
if kill -0 $DJANGO_PID 2>/dev/null; then
  echo "      ✅ Running (PID $DJANGO_PID)"
else
  echo "      ❌ Django failed — check $LOG_DIR/django.log"
  tail -20 "$LOG_DIR/django.log"
  exit 1
fi

# ── 4. FastAPI (port 8003) ────────────────────────────────────────────────────
echo ""
echo "[4/4] FastAPI (port 8003)..."
nohup $PYTHON run_fastapi.py > "$LOG_DIR/fastapi.log" 2>&1 &
FASTAPI_PID=$!
echo $FASTAPI_PID > "$LOG_DIR/fastapi.pid"
sleep 3
if kill -0 $FASTAPI_PID 2>/dev/null; then
  echo "      ✅ Running (PID $FASTAPI_PID)"
else
  echo "      ❌ FastAPI failed — check $LOG_DIR/fastapi.log"
  tail -20 "$LOG_DIR/fastapi.log"
  exit 1
fi

# ── Health Check ──────────────────────────────────────────────────────────────
echo ""
echo "─────────────────── Health Check ─────────────────"
sleep 2

HEALTH=$(curl -s http://127.0.0.1:8003/health 2>/dev/null)
echo "  FastAPI : $HEALTH"

DJANGO_CODE=$(curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:8002/ 2>/dev/null)
echo "  Django  : HTTP $DJANGO_CODE (302 = OK, needs login)"

NIFTY=$(curl -s "http://127.0.0.1:8003/api/v2/realtime/NIFTY" 2>/dev/null | python3 -c \
  "import sys,json; d=json.load(sys.stdin); print(f\"NIFTY ₹{d.get('spot',0):,.1f} | {d.get('status','?')} | age={d.get('age_s',0):.0f}s\")" 2>/dev/null || echo "cache warming...")
echo "  Live    : $NIFTY"

echo ""
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
echo "  ✅ All services running"
echo ""
echo "  OPEN IN BROWSER:"
echo "  📊 React App   →  http://127.0.0.1:3000/app/      (dev, live reload)"
echo "  📊 Django App  →  http://127.0.0.1:8002/signals/  (production)"
echo "  🔌 FastAPI     →  http://127.0.0.1:8003/docs      (API explorer)"
echo ""
echo "  LOGS:"
echo "  tail -f $LOG_DIR/django.log"
echo "  tail -f $LOG_DIR/fastapi.log"
echo ""
echo "  STOP: bash stop_trading.sh"
echo "━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━"
