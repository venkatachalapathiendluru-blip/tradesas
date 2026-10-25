#!/bin/bash
# TradeAssist — Stop all services
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "Stopping TradeAssist (authoritative: Daphne 8002 + Celery + FastAPI 8003 + Vite 3000)..."

# Kill by process pattern (covers both `python -m daphne` and `.venv/bin/daphne`)
pkill -f "manage.py runserver"       2>/dev/null && echo "  ✅ Django (runserver, legacy) stopped" || true
pkill -f "daphne.*trading_assistant" 2>/dev/null && echo "  ✅ Django (Daphne) stopped"    || echo "  Django wasn't running"
# Fallback: fuser kills any orphaned listener on the authoritative ports
fuser -k 8002/tcp 2>/dev/null && echo "  ✅ Daphne port 8002 freed (fuser)" || true
fuser -k 8003/tcp 2>/dev/null && echo "  ✅ FastAPI port 8003 freed (fuser)" || true
fuser -k 3000/tcp 2>/dev/null && echo "  ✅ Vite port 3000 freed (fuser)" || true

pkill -f "celery.*trading_assistant" 2>/dev/null && echo "  ✅ Celery stopped"  || echo "  Celery wasn't running"
pkill -f "run_fastapi.py"            2>/dev/null && echo "  ✅ FastAPI stopped" || echo "  FastAPI wasn't running"
pkill -f "vite"                      2>/dev/null && echo "  ✅ Vite stopped"      || echo "  Vite wasn't running"

bash "$DIR/scripts/stop_tunnel.sh" || true
bash "$DIR/scripts/keep_awake.sh" stop || true
# Note: feed producers (ao-cache-feed, upstox-ws-feed) are threads inside Daphne;
# killing Daphne terminates them. No separate kill needed. Celery beat is part of
# the `celery.*trading_assistant worker -B` process, killed above.

rm -f logs/django.pid logs/celery.pid logs/celery_exits.pid logs/fastapi.pid logs/vite.pid 2>/dev/null

echo "Done."
