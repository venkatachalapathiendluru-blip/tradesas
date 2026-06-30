#!/bin/bash
cd /home/venkat/trade/trading_assistant
export PYTHONPATH=/home/venkat/trade/trading_assistant/.venv/lib/python3.10/site-packages
PYENV_PY=/home/venkat/.pyenv/versions/3.10.14/bin/python3.10
exec "$PYENV_PY" -m celery -A trading_assistant worker -B --loglevel=warning --logfile=logs/celery.log
