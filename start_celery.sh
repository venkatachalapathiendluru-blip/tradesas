#!/bin/bash
# UTILITY — Celery-only starter (not the authoritative app launcher)
# Authoritative: ./start_trading.sh (starts Redis+Daphne+Celery+FastAPI+Vite)
# Use this script only to restart Celery in isolation (e.g., after code change).
# NOTE: D3 duplicate-beat guard lives in start_trading.sh; running this while
# another beat is active will create a duplicate scheduler — prefer stop_trading.sh + start_trading.sh.
cd /home/venkat/trade/trading_assistant
export PYTHONPATH=/home/venkat/trade/trading_assistant/.venv/lib/python3.10/site-packages
PYENV_PY=/home/venkat/.pyenv/versions/3.10.14/bin/python3.10
exec "$PYENV_PY" -m celery -A trading_assistant worker -B --loglevel=warning --logfile=logs/celery.log
