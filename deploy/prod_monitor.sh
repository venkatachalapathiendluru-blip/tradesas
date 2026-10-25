#!/usr/bin/env bash
# External monitor for the PRODUCTION site (24 Oct 2026) — runs on the owner's
# machine, outside the production VM, so it still alerts when the VM, Caddy,
# Django, PostgreSQL or Redis is down. Telegram-alerts the owner with the same
# bot as deploy/healthcheck.sh (TELEGRAM_BOT_TOKEN / TELEGRAM_OWNER_CHAT_ID from
# .env; sendMessage only, no polling). Two consecutive failures (~4 min) before
# alerting, once per 30 min per issue, plus a one-shot "recovered" message.
#   */2 * * * * bash /home/venkat/trade/deploy/prod_monitor.sh >> /home/venkat/trade/logs/prod_monitor.log 2>&1
# Covers: HTTPS reachability, /health/ (DB + Redis), certificate expiry.
# Does NOT cover the Celery worker (its status is staff-only); the VM restarts it
# (restart: unless-stopped) and logs to /var/log/tradeassist-health.log.
# Overrides for tests: TA_DIR, TA_PROD_URL, TA_STATE_DIR, HEALTHCHECK_DRY=1.
set -u
DIR="${TA_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
URL="${TA_PROD_URL:-https://trade.sivdevtech.in}"
HOST="$(printf '%s' "$URL" | sed -E 's#^https?://##; s#/.*##')"
STATE="${TA_STATE_DIR:-$DIR/logs/.prod_monitor}"; mkdir -p "$STATE"
env_get() { grep -E "^$1=" "$DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'"; }
TOKEN="$(env_get TELEGRAM_BOT_TOKEN)"; CHAT="$(env_get TELEGRAM_OWNER_CHAT_ID)"
ts="$(date '+%d %b %H:%M')"
issues=(); recovered=()

send() {
  echo "$ts ALERT $1"
  if [ -z "${HEALTHCHECK_DRY:-}" ] && [ -n "$TOKEN" ] && [ -n "$CHAT" ]; then
    # Token + chat id go to curl as a config on stdin, never argv (visible in ps).
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\ndata-urlencode = "chat_id=%s"\n' "$TOKEN" "$CHAT" \
      | curl -s -m 10 -K - --data-urlencode "text=TradeAssist PRODUCTION · ${ts}
$1" >/dev/null || echo "$ts telegram send failed"
  fi
}

# 1. Site + /health/ (DB and Redis)
body=$(curl -s -m 15 -w '\n%{http_code}' "$URL/health/" 2>/dev/null); rc=$?
code="${body##*$'\n'}"; json="${body%$'\n'*}"
if [ $rc -ne 0 ] || [ "$code" != 200 ] || ! printf '%s' "$json" | grep -q '"status": *"ok"'; then
  why="curl exit $rc"; [ $rc -eq 0 ] && why="HTTP $code $(printf '%s' "$json" | tr -d '\n' | cut -c1-120)"
  n=$(( $(cat "$STATE/fail.site" 2>/dev/null || echo 0) + 1 )); echo $n > "$STATE/fail.site"
  [ $n -ge 2 ] && issues+=("@site 🛑 $URL is DOWN or degraded ($why). Check: ssh to the VM, docker compose ps, /var/log/tradeassist-health.log")
else
  rm -f "$STATE/fail.site"
  [ -f "$STATE/alert.site" ] && recovered+=("✅ $URL recovered — /health/ ok") && rm -f "$STATE/alert.site"
fi

# 2. Certificate expiry (Caddy renews ~30 days before; < 14 days means renewal is failing)
end=$(echo | timeout 15 openssl s_client -connect "$HOST:443" -servername "$HOST" 2>/dev/null | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)
if [ -n "$end" ]; then
  days=$(( ($(date -d "$end" +%s) - $(date +%s)) / 86400 ))
  [ $days -lt 14 ] && issues+=("@cert ⚠️ TLS certificate for $HOST expires in $days days — Caddy renewal failing (docker logs tradeassist-caddy-1)")
fi

for msg in "${issues[@]}"; do
  id="alert.${msg%% *}"; id="${id/@/}"; msg="${msg#* }"; key="$STATE/$id"
  if [ -f "$key" ] && [ $(( $(date +%s) - $(stat -c %Y "$key") )) -lt 1800 ]; then continue; fi
  touch "$key"; send "$msg"
done
for msg in "${recovered[@]}"; do send "$msg"; done
exit 0
