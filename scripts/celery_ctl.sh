#!/usr/bin/env bash
# Celery worker topology for local runs (C-3 / C-4).
#
#   main   one worker with the embedded beat (-B), queue `celery` (everything
#          except exit tasks). There must never be two: two beats fire every
#          scheduled task (signals, orders) twice.
#   exits  when CELERY_DEDICATED_EXIT_QUEUE=1 (the default here): one worker
#          on queue `exits` only — fast_exit_check / monitor_positions /
#          eod_close_all (trading_assistant/celery_routing.py), so slow AI work
#          on the main pool cannot delay stop/target checks.
#
# Usage:
#   bash scripts/celery_ctl.sh status   prints "main=N exits=N exit_queue=0|1 orphans=N"
#                                       exit 0 healthy · 1 a role is missing or orphans
#                                       are left over · 2 duplicates
#   bash scripts/celery_ctl.sh start    reaps orphans, then starts ONLY the missing roles
#                                       (flock-guarded); refuses while any role is duplicated
#
# Never kills a running worker master — only orphans (see procs). To restart,
# stop first (bash stop_trading.sh).
# Env overrides (used by the isolated crash test): TA_DIR, TA_LOG_DIR, TA_PYTHON,
# TA_MAIN_CONCURRENCY, TA_EXITS_CONCURRENCY.
set -u
DIR="${TA_DIR:-$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)}"
LOG="${TA_LOG_DIR:-$DIR/logs}"
PY="${TA_PYTHON:-$DIR/venv/bin/python}"
EXITS_CONCURRENCY="${TA_EXITS_CONCURRENCY:-3}"
mkdir -p "$LOG"
PATTERN="[c]elery -A trading_assistant worker"

# "<pid> <role> <kind>" for every root worker process (parent is not itself
# a worker process). kind=master when it has worker children (pool, embedded
# beat) or is younger than TA_ORPHAN_AGE seconds (still forking its pool);
# kind=orphan otherwise. An orphan is what a SIGKILLed master leaves behind:
# measured 2026-10-13, the embedded beat survives its master and keeps
# publishing every schedule with nothing consuming (1 msg/s), and a new
# worker started beside it would make two beats.
procs() {
  ps -eo pid=,ppid=,etimes=,args= | grep "$PATTERN" | awk -v age="${TA_ORPHAN_AGE:-30}" '
    { pid[NR]=$1; pp[NR]=$2; et[NR]=$3; ex[NR]=($0 ~ /-Q exits/); is[$1]=1; kids[$2]++ }
    END { for (i = 1; i <= NR; i++) { if (pp[i] in is) continue
            kind = (kids[pid[i]] > 0 || et[i] < age) ? "master" : "orphan"
            print pid[i], (ex[i] ? "exits" : "main"), kind } }'
}
masters() { procs | awk '$3=="master"{print $1, $2}'; }
orphans() { procs | awk '$3=="orphan"{print $1}'; }

# The exit-queue flag the running beat publishes with (its own environment is
# authoritative); falls back to this shell's setting when no main worker runs.
exit_queue_flag() {
  local pid val
  pid=$(masters | awk '$2=="main"{print $1; exit}')
  if [ -n "$pid" ] && [ -r "/proc/$pid/environ" ]; then
    val=$(tr '\0' '\n' < "/proc/$pid/environ" | grep -m1 '^CELERY_DEDICATED_EXIT_QUEUE=' | cut -d= -f2-)
  else
    val="${CELERY_DEDICATED_EXIT_QUEUE:-1}"
  fi
  case "${val,,}" in 1|true|yes|on) echo 1 ;; *) echo 0 ;; esac
}

status() {
  local m e o q code=0
  m=$(masters | awk '$2=="main"' | wc -l)
  e=$(masters | awk '$2=="exits"' | wc -l)
  o=$(orphans | wc -l)
  q=$(exit_queue_flag)
  echo "main=$m exits=$e exit_queue=$q orphans=$o"
  if [ "$m" -gt 1 ] || [ "$e" -gt 1 ]; then code=2
  elif [ "$m" -eq 0 ] || { [ "$q" = 1 ] && [ "$e" -eq 0 ]; } || [ "$o" -gt 0 ]; then code=1; fi
  return $code
}

# Kill orphaned worker processes (their master is gone). Only processes that
# match the worker pattern AND have no master above them are touched.
reap() {
  local o; o=$(orphans | tr '\n' ' ')
  [ -z "${o// }" ] && return 0
  echo "reaping orphaned celery process(es) left by a dead master: $o"
  kill $o 2>/dev/null; sleep "${TA_REAP_WAIT:-3}"; kill -9 $o 2>/dev/null
  return 0
}

wait_alive() {  # wait_alive <pid> <label>
  sleep "${TA_START_WAIT:-4}"
  if kill -0 "$1" 2>/dev/null; then echo "started $2 (pid $1)"; return 0; fi
  echo "FAILED to start $2 — see its log"; return 1
}

start() {
  exec 9>"$LOG/.celery_ctl.lock"
  if ! flock -n 9; then echo "another celery_ctl start is running — not starting"; return 3; fi
  local m e rc=0
  reap
  m=$(masters | awk '$2=="main"' | wc -l)
  e=$(masters | awk '$2=="exits"' | wc -l)
  if [ "$m" -gt 1 ] || [ "$e" -gt 1 ]; then
    echo "REFUSING: duplicate workers (main=$m exits=$e) — stop all first: bash stop_trading.sh"; return 2
  fi
  # exit_queue_flag follows the running beat when there is one (it decides
  # where exit tasks are published), else this shell's setting (default on).
  CELERY_DEDICATED_EXIT_QUEUE="$(exit_queue_flag)"
  export CELERY_DEDICATED_EXIT_QUEUE
  cd "$DIR" || return 1
  if [ "$m" -eq 0 ]; then
    rm -f celerybeat-schedule celerybeat-schedule.db 2>/dev/null || true
    nohup "$PY" -m celery -A trading_assistant worker -B -Q celery \
      ${TA_MAIN_CONCURRENCY:+--concurrency=$TA_MAIN_CONCURRENCY} \
      --loglevel=warning --logfile="$LOG/celery.log" > /dev/null 2>&1 9>&- &
    local pid=$!; echo "$pid" > "$LOG/celery.pid"
    wait_alive "$pid" "main worker + beat (queue celery)" || rc=1
  fi
  if [ "$CELERY_DEDICATED_EXIT_QUEUE" = 1 ] && [ "$e" -eq 0 ]; then
    nohup "$PY" -m celery -A trading_assistant worker -Q exits -n exits@%h \
      --concurrency="$EXITS_CONCURRENCY" --prefetch-multiplier=1 -O fair \
      --loglevel=warning --logfile="$LOG/celery_exits.log" > /dev/null 2>&1 9>&- &
    local xpid=$!; echo "$xpid" > "$LOG/celery_exits.pid"
    wait_alive "$xpid" "exits worker (queue exits)" || rc=1
  fi
  return $rc
}

case "${1:-status}" in
  status) status ;;
  start) start ;;
  *) echo "usage: $0 status|start"; exit 64 ;;
esac
