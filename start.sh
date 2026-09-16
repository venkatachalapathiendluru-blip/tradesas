#!/bin/bash
# DEPRECATED wrapper — delegates to the ONE authoritative launcher.
# Authoritative: ./start_trading.sh  (same directory)
# This file previously started Django on 9000 via `runserver` + Celery only.
# That path is LEGACY (port 9000, runserver not Daphne, no FastAPI/Vite, no health checks).
# Kept only for backwards-compatibility; all logic lives in start_trading.sh.
set -euo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AUTH="$DIR/start_trading.sh"
echo "⚠  start.sh is a DEPRECATED wrapper — delegating to $AUTH"
echo "   (legacy: runserver 9000 + Celery only; authoritative: Daphne 8002 + FastAPI 8003 + Celery + Vite)"
exec bash "$AUTH" "$@"
# --- LEGACY (disabled, kept for audit) ---
# cd /home/venkat/trade/trading_assistant
# VENV_PYTHON=./.venv/bin/python
# VENV_CELERY=./.venv/bin/celery
# sudo systemctl start redis-server 2>/dev/null || sudo systemctl start redis 2>/dev/null
# mkdir -p logs
# nohup RUN_MAIN=true $VENV_PYTHON manage.py runserver 9000 > logs/django.log 2>&1 &
# rm -f celerybeat-schedule celerybeat-schedule.db 2>/dev/null
# nohup $VENV_PYTHON -m celery -A trading_assistant worker -B --loglevel=info > logs/celery.log 2>&1 &
