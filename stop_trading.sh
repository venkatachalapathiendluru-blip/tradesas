#!/bin/bash
# TradeAssist — Stop all services
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$DIR"

echo "Stopping TradeAssist..."

pkill -f "manage.py runserver"       2>/dev/null && echo "  ✅ Django (runserver) stopped" || true
pkill -f "daphne.*trading_assistant" 2>/dev/null && echo "  ✅ Django (Daphne) stopped"    || echo "  Django wasn't running"
pkill -f "celery.*trading_assistant" 2>/dev/null && echo "  ✅ Celery stopped"  || echo "  Celery wasn't running"
pkill -f "run_fastapi.py"            2>/dev/null && echo "  ✅ FastAPI stopped" || echo "  FastAPI wasn't running"
pkill -f "ngrok http 8002"           2>/dev/null && echo "  ✅ ngrok stopped"   || echo "  ngrok wasn't running"

rm -f logs/django.pid logs/celery.pid logs/fastapi.pid logs/ngrok.pid 2>/dev/null

echo "Done."
