#!/usr/bin/env bash
# External health check — runs from cron every 2 minutes, OUTSIDE Celery.
# The in-app watchdog (marketdata.watchdog_tasks) rides Celery beat, so it
# cannot report Celery itself dying. This script can. Telegram-alerts the owner
# (TELEGRAM_BOT_TOKEN / TELEGRAM_OWNER_CHAT_ID from .env), once per 30 min per issue.
#   */2 * * * * bash /home/venkat/trade/deploy/healthcheck.sh >> /home/venkat/trade/logs/healthcheck.log 2>&1
#
# Optional auto-recovery: HEALTHCHECK_AUTORESTART=1 (in the crontab line or
# .env) restarts a MISSING Celery role via scripts/celery_ctl.sh start, which
# is flock-guarded and refuses while any role is duplicated — so it can never
# create a second beat. Off by default. A restart does not replay missed
# schedules (e.g. a 15:24 EOD close skipped while the worker was down).
# Overrides for the isolated test: TA_DIR, TA_HEALTH_URL, TA_STATE_DIR,
# TA_FASTAPI_URL, TA_TUNNEL_UNIT, TA_TUNNEL_ADDR.
set -u
DIR="${TA_DIR:-$(cd "$(dirname "$0")/.." && pwd)}"
STATE="${TA_STATE_DIR:-$DIR/logs/.healthcheck}"; mkdir -p "$STATE"
env_get() { grep -E "^$1=" "$DIR/.env" 2>/dev/null | tail -1 | cut -d= -f2- | tr -d '"'"'"; }
TOKEN="$(env_get TELEGRAM_BOT_TOKEN)"; CHAT="$(env_get TELEGRAM_OWNER_CHAT_ID)"
REDIS_URL="$(env_get REDIS_URL)"; REDIS_URL="${REDIS_URL:-redis://localhost:6379/0}"
issues=(); recovered=()

# 1. Web server
code=$(curl -s -o /dev/null -m 8 -w '%{http_code}' "${TA_HEALTH_URL:-http://127.0.0.1:8002/}" || true)
# Two consecutive failures (~2 min) before alerting — a deliberate restart
# takes a few seconds and paged the owner at 04:54 on 12 Oct.
case "$code" in
  200|301|302) rm -f "$STATE/daphne.fail"
     [ -f "$STATE/alert.daphne" ] && recovered+=("✅ Daphne (port 8002) answering again") && rm -f "$STATE/alert.daphne" ;;
  *) if [ -f "$STATE/daphne.fail" ]; then
       issues+=("@daphne 🌐 Daphne (port 8002) not answering (HTTP ${code:-none}) — pages and APIs are down")
     else touch "$STATE/daphne.fail"; fi ;;
esac

# 2. Celery roles: exactly one main worker (+beat) and, when the exit queue is
#    on, exactly one exits worker (scripts/celery_ctl.sh).
CTL="$DIR/scripts/celery_ctl.sh"
celery_status() {
  st=$(TA_DIR="$DIR" bash "$CTL" status); st_rc=$?
  main=$(sed -n 's/.*main=\([0-9]*\).*/\1/p' <<<"$st"); exits=$(sed -n 's/.*exits=\([0-9]*\).*/\1/p' <<<"$st")
  exit_q=$(sed -n 's/.*exit_queue=\([0-9]*\).*/\1/p' <<<"$st"); orph=$(sed -n 's/.*orphans=\([0-9]*\).*/\1/p' <<<"$st")
}
celery_status
# A missing role that the auto-restart below brings back is ONE message, not
# "DOWN" + "restarted" (25 Oct 07:12: three alerts after a laptop reboot).
restarted=""
if [ "$st_rc" = 1 ] && [ "${HEALTHCHECK_AUTORESTART:-$(env_get HEALTHCHECK_AUTORESTART)}" = 1 ]; then
  was="main=${main:-0} exits=${exits:-0}"
  out=$(TA_DIR="$DIR" bash "$CTL" start 2>&1); rc=$?
  echo "$(date '+%d %b %H:%M') AUTORESTART rc=$rc $(tr '\n' ' ' <<<"$out")"
  celery_status
  if [ "${main:-0}" -eq 1 ] && { [ "$exit_q" != 1 ] || [ "${exits:-0}" -eq 1 ]; }; then
    restarted=1
    issues+=("🔁 Celery role(s) were missing ($was) — auto-restarted OK, now main=${main} exits=${exits:-0}. Missed schedules are not replayed.")
  else
    issues+=("🔁 Auto-restart of missing Celery role(s) FAILED: rc=$rc — $(head -c 200 <<<"$out")")
  fi
fi
masters=$(( ${main:-0} + ${exits:-0} ))
if [ "${main:-0}" -eq 0 ]; then issues+=("@celery 🛑 Celery worker is DOWN — no signals, no SL/target exits, no alerts. Restart: bash start_trading.sh")
elif [ "${main:-0}" -gt 1 ]; then issues+=("⚠️ ${main} main Celery workers running — duplicate beat (double signals/orders risk)")
elif [ -f "$STATE/alert.celery" ]; then recovered+=("✅ Celery main worker running again"); rm -f "$STATE/alert.celery"; fi
if [ "$exit_q" = 1 ] && [ "${exits:-0}" -eq 0 ]; then issues+=("@exits 🛑 Celery EXITS worker is DOWN — stop/target/EOD checks are not running. Restart: bash scripts/celery_ctl.sh start")
elif [ "${exits:-0}" -gt 1 ]; then issues+=("⚠️ ${exits} exits workers running — stop them all and start once (bash stop_trading.sh)")
elif [ -f "$STATE/alert.exits" ]; then recovered+=("✅ Celery exits worker running again"); rm -f "$STATE/alert.exits"; fi
[ "${orph:-0}" -gt 0 ] && issues+=("👻 ${orph} orphaned Celery process(es) left by a crashed worker (an orphaned beat keeps publishing) — fix: bash scripts/celery_ctl.sh start")

# 3. Redis + queue backlog + beat heartbeat (marketdata.beat_heartbeat, every minute)
if ! redis-cli -u "$REDIS_URL" ping >/dev/null 2>&1; then
  issues+=("@redis 🧱 Redis not responding — cache, Celery broker and tokens unavailable")
else
  [ -f "$STATE/alert.redis" ] && recovered+=("✅ Redis responding again") && rm -f "$STATE/alert.redis"
  # Backlog: `exits` gets one message a second, so >30 waiting means nobody is
  # consuming it; `celery` above 500 means the main pool is far behind.
  for qb in "exits:${EXITS_BACKLOG_MAX:-30}" "celery:${CELERY_BACKLOG_MAX:-500}"; do
    qn=${qb%%:*}; qmax=${qb##*:}
    qlen=$(redis-cli -u "$REDIS_URL" llen "$qn" 2>/dev/null)
    [[ "$qlen" =~ ^[0-9]+$ ]] && [ "$qlen" -gt "$qmax" ] && issues+=("📥 Celery queue '$qn' backlog $qlen (> $qmax) — workers are not keeping up")
  done
  hb=$(redis-cli -u "$REDIS_URL" get ta:beat_hb 2>/dev/null)
  now=$(date +%s)
  # A beat restarted seconds ago has not ticked yet — judge it next run.
  if [ -n "$restarted" ]; then :
  elif [ -z "$hb" ]; then [ "$masters" -ge 1 ] && issues+=("⏱️ Celery beat heartbeat missing — scheduled tasks may not be running")
  elif [ $((now - hb)) -gt 300 ]; then issues+=("⏱️ Celery beat stalled for $(( (now - hb) / 60 )) min — scheduled tasks are not running"); fi
fi

# 3b. Upstox real-time feed (market hours). Entries need REAL_LIVE ticks; on
#     15 Oct 2026 the WebSocket was refused (403) from 05:24 and no paper entry
#     could open all session while every other check passed. The tick heartbeat
#     (execution_guard, key exguard:hb:NIFTY) lives in the Django cache, which
#     uses REDIS_URL when set and redis://localhost:6379/2 otherwise (settings.CACHES).
#     The NSE calendar is asked only when ticks are stale (holidays → no alert).
#     Overrides for a dry run: TA_MARKET_HOURS=1|0, TA_CACHE_URL.
CACHE_URL="${TA_CACHE_URL:-$(env_get REDIS_URL)}"; CACHE_URL="${CACHE_URL:-redis://localhost:6379/2}"
in_hours="${TA_MARKET_HOURS:-}"
if [ -z "$in_hours" ]; then
  dow=$(TZ=Asia/Kolkata date +%u); hm=$((10#$(TZ=Asia/Kolkata date +%H%M)))
  in_hours=0; [ "$dow" -le 5 ] && [ "$hm" -ge 925 ] && [ "$hm" -le 1525 ] && in_hours=1
fi
if [ "$in_hours" = 1 ]; then
  thb=$(redis-cli -u "$CACHE_URL" get exguard:hb:NIFTY 2>/dev/null); thb=${thb%%.*}
  age=-1; [[ "$thb" =~ ^[0-9]+$ ]] && age=$(( $(date +%s) - thb ))
  if [ "$age" -lt 0 ] || [ "$age" -gt "${FEED_STALE_S:-180}" ]; then
    closed=$(cd "$DIR" && timeout 40 "$DIR/venv/bin/python" -c 'import os,sys;sys.path.insert(0,".");os.environ.setdefault("DJANGO_SETTINGS_MODULE","trading_assistant.settings");import django;django.setup();from marketdata.holidays import closed_day_reason;print("CLOSED:"+(closed_day_reason() or ""))' 2>/dev/null | grep '^CLOSED:' | cut -d: -f2-)
    if [ -z "$closed" ]; then
      if [ -f "$STATE/feed.fail" ]; then
        issues+=("📡 Upstox real-time feed down ($([ "$age" -lt 0 ] && echo 'no tick' || echo "last tick $((age / 60)) min ago")) — paper/live entries are BLOCKED. Check logs/django.log for [WS-FEED] 403; re-login at /marketdata/upstox/auth/")
      else touch "$STATE/feed.fail"; fi
    fi
  else rm -f "$STATE/feed.fail"; fi
else rm -f "$STATE/feed.fail"; fi
# 4. Database reachable (TCP for Postgres; file for SQLite)
DB_URL="$(env_get DATABASE_URL)"
case "$DB_URL" in
  postgres*://*)
    hp="${DB_URL#*://}"; hp="${hp##*@}"; hp="${hp%%/*}"
    dbh="${hp%%:*}"; dbp="${hp##*:}"; [ "$dbp" = "$hp" ] && dbp=5432
    timeout 3 bash -c "exec 3<>/dev/tcp/$dbh/$dbp" 2>/dev/null \
      || issues+=("🗄️ Database $dbh:$dbp not reachable — signals, trades and pages will fail") ;;
  sqlite:///*) [ -f "${DB_URL#sqlite:///}" ] || issues+=("🗄️ SQLite database file missing") ;;
esac

# 5. Upstox order tunnel (UPSTOX_ORDER_PROXY, systemd user unit
#    upstox-proxy-tunnel). Orders, exits and stop changes go only through it
#    (fail-closed). 21–22 Oct 2026: the home IP changed, the VM firewall refused
#    SSH and the unit sat "active (running)" through 1,800+ restarts with
#    nothing on 127.0.0.1:8888 — no alert, because every profile was paper.
#    So this is UNHEALTHY whatever the profiles are. The probe sends a bare
#    `CONNECT api.upstox.com:443` and reads only the proxy's status line: no
#    TLS, HTTP request, order or token reaches Upstox. Proxy credentials (if
#    the URL ever carries any) are stripped and never printed.
proxy="${TA_TUNNEL_ADDR:-$(env_get UPSTOX_ORDER_PROXY)}"
if [ -n "$proxy" ]; then
  hp="${proxy#*://}"; hp="${hp##*@}"; hp="${hp%%/*}"
  th="${hp%:*}"; tp="${hp##*:}"; [ "$tp" = "$hp" ] && tp=80
  unit="${TA_TUNNEL_UNIT:-upstox-proxy-tunnel}"
  export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"   # cron has no user session env
  ustate=$(systemctl --user show "$unit" -p ActiveState --value 2>/dev/null)
  upid=$(systemctl --user show "$unit" -p MainPID --value 2>/dev/null)
  lpids=$(ss -ltnpH "( sport = :$tp )" 2>/dev/null | grep -o 'pid=[0-9]*' | cut -d= -f2 | sort -u | tr '\n' ' ')
  probe=$(timeout "${TUNNEL_PROBE_S:-8}" bash -c '
    exec 3<>"/dev/tcp/$1/$2" 2>/dev/null || { echo REFUSED; exit 0; }
    printf "CONNECT api.upstox.com:443 HTTP/1.1\r\nHost: api.upstox.com:443\r\n\r\n" >&3
    IFS= read -r line <&3 && echo "$line" || echo NOREPLY' _ "$th" "$tp" 2>/dev/null)
  pcode=$(awk '{print $2}' <<<"$probe")
  why=""
  # "activating" = systemd's auto-restart between failed ssh attempts.
  if [ "$ustate" != active ] && [ "$ustate" != activating ]; then why="service $unit is ${ustate:-unknown}"
  elif [ "$probe" = REFUSED ] || [ "$ustate" = activating ]; then why="nothing listening on $th:$tp — SSH to the VM is failing (home IP changed? bash scripts/upstox_proxy_allow_ip.sh)"
  elif [ -n "$lpids" ] && [ -n "$upid" ] && [ "$upid" != 0 ] && [ "${lpids% }" != "$upid" ]; then why="$th:$tp is held by pid(s) ${lpids% }, not the tunnel unit (pid $upid) — stale or manual ssh"
  elif [ -z "$probe" ] || [ "$probe" = NOREPLY ]; then why="tunnel stale — $th:$tp accepted but the proxy did not answer"
  elif [ "$pcode" != 200 ]; then why="proxy refused CONNECT api.upstox.com:443 (HTTP ${pcode:-?})"
  fi
  if [ -n "$why" ]; then
    if [ -f "$STATE/tunnel.fail" ]; then
      issues+=("@tunnel 🔌 Upstox ORDER tunnel down: $why. Live orders, exits and stop changes would FAIL (paper unaffected).")
    else touch "$STATE/tunnel.fail"; fi
  else
    rm -f "$STATE/tunnel.fail"
    [ -f "$STATE/alert.tunnel" ] && recovered+=("✅ Upstox order tunnel recovered — $th:$tp → proxy → api.upstox.com OK") \
      && rm -f "$STATE/alert.tunnel"
  fi
fi

# 6. FastAPI (run_fastapi.py, port 8003): listening and /health says ok.
fa_url="${TA_FASTAPI_URL:-http://127.0.0.1:8003/health}"
fa=$(curl -s -m 5 -w '\n%{http_code}' "$fa_url" 2>/dev/null); fa_rc=$?
fcode="${fa##*$'\n'}"; fbody="${fa%$'\n'*}"
why=""
case "$fa_rc" in
  0) [ "$fcode" = 200 ] && grep -Eq '"ok": *true' <<<"$fbody" || why="/health returned HTTP ${fcode:-?} without ok" ;;
  7) why="not listening on port 8003" ;;
  28) why="/health did not answer within 5 s" ;;
  *) why="/health failed (curl exit $fa_rc)" ;;
esac
if [ -n "$why" ]; then
  if [ -f "$STATE/fastapi.fail" ]; then
    issues+=("@fastapi 🚀 FastAPI down: $why — the /api/v2 service on port 8003 is unavailable. Check logs/fastapi.log")
  else touch "$STATE/fastapi.fail"; fi
else
  rm -f "$STATE/fastapi.fail"
  [ -f "$STATE/alert.fastapi" ] && recovered+=("✅ FastAPI recovered — /health ok") && rm -f "$STATE/alert.fastapi"
fi

[ ${#issues[@]} -eq 0 ] && [ ${#recovered[@]} -eq 0 ] && exit 0
ts="$(date '+%d %b %H:%M')"
send() {
  local msg="$1"
  echo "$ts ALERT $msg"
  if [ -z "${HEALTHCHECK_DRY:-}" ] && [ -n "$TOKEN" ] && [ -n "$CHAT" ]; then
    # Bot URL (holds the token) and chat id reach curl as a config on stdin, not
    # argv — argv is readable by every local user via ps. printf is a builtin.
    printf 'url = "https://api.telegram.org/bot%s/sendMessage"\ndata-urlencode = "chat_id=%s"\n' "$TOKEN" "$CHAT" \
      | curl -s -m 10 -K - --data-urlencode "text=TradeAssist ${LABEL} · ${ts}
${msg}" >/dev/null || echo "$ts telegram send failed"
  fi
}
# Which machine is talking: this script watches the stack on the machine it
# runs on (the laptop), NOT https://trade.sivdevtech.in — that is
# deploy/prod_monitor.sh ("TradeAssist PRODUCTION"). The 25 Oct 07:12 laptop
# reboot alerts read like a production outage.
LABEL="${HEALTHCHECK_LABEL:-$(env_get HEALTHCHECK_LABEL)}"
LABEL="${LABEL:-LAPTOP dev stack ($(hostname -s 2>/dev/null || echo local)) — not production}"
# Throttle: an issue re-alerts after 30 min. "@name msg" issues are keyed by
# name, not text, so a changing reason (refused → stale → refused) can't
# re-alert; their alert file also arms the one-shot "recovered" message above,
# and their reminders back off 30 min → 1 h → 2 h … up to 6 h while the issue
# persists (23–24 Oct: the same tunnel alert 36 times in 18 h).
for msg in "${issues[@]}"; do
  case "$msg" in
    @*) id="alert.${msg%% *}"; id="${id/@/}"; msg="${msg#* }"; keyed=1 ;;
    *) id="$(printf '%s' "$msg" | md5sum | cut -c1-16)"; keyed="" ;;
  esac
  key="$STATE/$id"
  n=0; [ -n "$keyed" ] && [ -f "$key" ] && n=$(cat "$key" 2>/dev/null); [[ "$n" =~ ^[0-9]+$ ]] || n=0
  wait_s=$(( 1800 << (n > 4 ? 4 : n) )); [ "$wait_s" -gt "${HEALTHCHECK_MAX_REPEAT_S:-21600}" ] && wait_s="${HEALTHCHECK_MAX_REPEAT_S:-21600}"
  if [ -f "$key" ] && [ $(( $(date +%s) - $(stat -c %Y "$key") )) -lt "$wait_s" ]; then continue; fi
  if [ -n "$keyed" ] && [ -f "$key" ]; then echo $((n + 1)) > "$key"; else : > "$key"; fi
  send "$msg"
done
for msg in "${recovered[@]}"; do send "$msg"; done
