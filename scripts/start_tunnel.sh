#!/bin/bash
# Start Cloudflare Tunnel fully detached (survives tool-timeout process-group kills)
pkill -f "cloudflared tunnel --config.*trad" 2>/dev/null
sleep 1
setsid /home/venkat/.local/bin/cloudflared tunnel \
  --config /home/venkat/trade/scripts/cloudflared/config.yml run trad \
  </dev/null >/tmp/cloudflared.log 2>&1 &
echo "cloudflared started pid $!"