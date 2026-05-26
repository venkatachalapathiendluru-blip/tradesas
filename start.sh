#!/bin/bash
# TradingAssistant — start all services
cd /home/venkat/trade/trading_assistant

VENV_PYTHON=./.venv/bin/python
VENV_CELERY=./.venv/bin/celery

echo "Starting Redis..."
sudo systemctl start redis-server 2>/dev/null || sudo systemctl start redis 2>/dev/null

mkdir -p logs

echo "Starting Django (port 9000)..."
nohup RUN_MAIN=true $VENV_PYTHON manage.py runserver 9000 > logs/django.log 2>&1 &
echo "  Django PID: $!"

echo "Starting Celery worker + beat..."
rm -f celerybeat-schedule celerybeat-schedule.db 2>/dev/null
nohup $VENV_PYTHON -m celery -A trading_assistant worker -B --loglevel=info \
  > logs/celery.log 2>&1 &
echo "  Celery PID: $!"

sleep 3
echo ""
echo "=== Status ==="
redis-cli ping && echo "Redis: OK"
curl -s -o /dev/null -w "Django: HTTP %{http_code}\n" http://localhost:9000/
grep -m1 "ready\|ERROR" logs/celery.log 2>/dev/null && echo "Celery: see logs/celery.log"
echo ""
echo "Logs: tail -f logs/django.log   tail -f logs/celery.log"
echo "Stop: pkill -f 'manage.py runserver'; pkill -f 'celery.*trading_assistant'"
