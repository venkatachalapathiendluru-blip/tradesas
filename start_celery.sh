#!/bin/bash
# UTILITY — Celery-only starter (not the authoritative app launcher)
# Authoritative: ./start_trading.sh (starts Redis+Daphne+Celery+FastAPI+Vite)
# Use this script only to restart Celery in isolation (e.g., after code change).
# NOTE: D3 duplicate-beat guard lives in start_trading.sh; running this while
# another beat is active will create a duplicate scheduler — prefer stop_trading.sh + start_trading.sh.
cd /home/venkat/trade
# Refuse to start a second scheduler: a duplicate beat fires every task twice
# (signals, autotrade fan-out, EOD close).
if pgrep -f "celery -A trading_assistant worker" >/dev/null; then
    echo "Celery is already running — stop it first (bash stop_trading.sh). Not starting a duplicate beat." >&2
    exit 1
fi
export PYTHONPATH=/home/venkat/trade/venv/lib/python3.10/site-packages
PYENV_PY=/home/venkat/trade/venv/bin/python
exec "$PYENV_PY" -m celery -A trading_assistant worker -B --loglevel=warning --logfile=logs/celery.log
