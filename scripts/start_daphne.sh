#!/bin/bash
# Start Daphne fully detached (survives tool-timeout process-group kills)
cd /home/venkat/trade
fuser -k 8002/tcp 2>/dev/null
sleep 2
setsid venv/bin/daphne -b 0.0.0.0 -p 8002 trading_assistant.asgi:application \
  </dev/null >/tmp/daphne.log 2>&1 &
echo "daphne started pid $!"