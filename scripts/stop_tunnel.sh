#!/bin/bash
# Stop Cloudflare Tunnel (fully detached process)
pkill -f "cloudflared tunnel --config.*trad" 2>/dev/null && echo "Cloudflare Tunnel stopped" || echo "Cloudflare Tunnel wasn't running"