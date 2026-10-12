#!/usr/bin/env bash
# External health check — runs from cron every 2 minutes, OUTSIDE Celery.
# The in-app watchdog (marketdata.watchdog_tasks) rides Celery beat, so it
# cannot report Celery itself dying. This script can. Telegram-alerts the owner
# (TELEGRAM_BOT_TOKEN / TELEGRAM_OWNER_CHAT_ID from .env), once per 30 min per issue.
#   */2 * * * * bash /home/venkat/trade/deploy/healthcheck.sh >> /home/venkat/trade/logs/healthcheck.log 2>&1
set -u
DIR="$(cd "$(dirname "$0")/.." && pwd)"
STATE="$DIR/logs/.healthcheck"; mkdir -p "$STATE"
env_get() { grep -E "^$1=" "$DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'"; }
TOKEN="$(env_get TELEGRAM_BOT_TOKEN)"; CHAT="$(env_get TELEGRAM_OWNER_CHAT_ID)"
REDIS_URL="$(env_get REDIS_URL)"; REDIS_URL="${REDIS_URL:-redis://localhost:6379/0}"
issues=()

# 1. Web server
code=$(curl -s -o /dev/null -m 8 -w '%{http_code}' http://127.0.0.1:8002/ || true)
# Two consecutive failures (~2 min) before alerting — a deliberate restart
# takes a few seconds and paged the owner at 04:54 on 12 Oct.
case "$code" in
  200|301|302) rm -f "$STATE/daphne.fail" ;;
  *) if [ -f "$STATE/daphne.fail" ]; then
       issues+=("🌐 Daphne (port 8002) not answering (HTTP ${code:-none}) — pages and APIs are down")
     else touch "$STATE/daphne.fail"; fi ;;
esac

# 2. Exactly one Celery master (children's parent is a celery pid)
mapfile -t rows < <(ps -eo pid=,ppid=,args= | grep "[c]elery -A trading_assistant worker")
pids=" "; for r in "${rows[@]:-}"; do [ -n "$r" ] && pids+="$(awk '{print $1}' <<<"$r") "; done
masters=0; for r in "${rows[@]:-}"; do [ -z "$r" ] && continue; pp=$(awk '{print $2}' <<<"$r"); [[ "$pids" == *" $pp "* ]] || masters=$((masters+1)); done
if [ "$masters" -eq 0 ]; then issues+=("🛑 Celery worker is DOWN — no signals, no SL/target exits, no alerts. Restart: bash start_trading.sh")
elif [ "$masters" -gt 1 ]; then issues+=("⚠️ $masters Celery masters running — duplicate beat (double signals/orders risk)"); fi

# 3. Redis + beat heartbeat (marketdata.beat_heartbeat, every minute)
if ! redis-cli -u "$REDIS_URL" ping >/dev/null 2>&1; then
  issues+=("🧱 Redis not responding — cache, Celery broker and tokens unavailable")
else
  hb=$(redis-cli -u "$REDIS_URL" get ta:beat_hb 2>/dev/null)
  now=$(date +%s)
  if [ -z "$hb" ]; then [ "$masters" -ge 1 ] && issues+=("⏱️ Celery beat heartbeat missing — scheduled tasks may not be running")
  elif [ $((now - hb)) -gt 300 ]; then issues+=("⏱️ Celery beat stalled for $(( (now - hb) / 60 )) min — scheduled tasks are not running"); fi
fi

[ ${#issues[@]} -eq 0 ] && exit 0
ts="$(date '+%d %b %H:%M')"
for msg in "${issues[@]}"; do
  key="$STATE/$(printf '%s' "$msg" | md5sum | cut -c1-16)"
  if [ -f "$key" ] && [ $(( $(date +%s) - $(stat -c %Y "$key") )) -lt 1800 ]; then continue; fi
  touch "$key"
  echo "$ts ALERT $msg"
  if [ -z "${HEALTHCHECK_DRY:-}" ] && [ -n "$TOKEN" ] && [ -n "$CHAT" ]; then
    curl -s -m 10 "https://api.telegram.org/bot${TOKEN}/sendMessage" --data-urlencode "chat_id=${CHAT}" \
      --data-urlencode "text=TradeAssist health · ${ts}
${msg}" >/dev/null || echo "$ts telegram send failed"
  fi
done
