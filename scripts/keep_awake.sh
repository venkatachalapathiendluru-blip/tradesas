#!/bin/bash
# Keep the host awake while TradeAssist runs: blocks suspend, idle-sleep and
# the lid switch through a systemd-logind inhibitor (no root needed for the
# logged-in desktop user).
#
# Why: the platform host is a laptop. Closing the lid suspended it in market
# hours — 15 Oct 10:11→14:26, 16 Oct 13:25→15:11, 19 Oct 14:34→14:59 and
# 15:00→16:06 — so no SL/target checks, no EOD close (15:28), no outcome
# grading (15:45) ran for any user while it slept.
#
# Usage: bash scripts/keep_awake.sh start|stop|status
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PIDFILE="$DIR/logs/keep_awake.pid"
WHY="TradeAssist: SL/target exits, EOD close and signals must keep running"

running() {
    local p
    p=$(cat "$PIDFILE" 2>/dev/null) || return 1
    [ -n "$p" ] && kill -0 "$p" 2>/dev/null
}

case "${1:-status}" in
  start)
    if running; then
        echo "keep-awake already active (pid $(cat "$PIDFILE"))"
        exit 0
    fi
    nohup systemd-inhibit --what=sleep:idle:handle-lid-switch --who=TradeAssist \
        --why="$WHY" --mode=block sleep infinity >/dev/null 2>&1 &
    echo $! > "$PIDFILE"
    sleep 1
    if running; then
        echo "keep-awake active (pid $(cat "$PIDFILE")) — lid close / idle will not suspend"
    else
        rm -f "$PIDFILE"
        echo "keep-awake FAILED — inhibitor refused (not in an active session?)"
        exit 1
    fi
    ;;
  stop)
    if running; then
        kill "$(cat "$PIDFILE")" 2>/dev/null
        echo "keep-awake released"
    else
        echo "keep-awake was not active"
    fi
    rm -f "$PIDFILE"
    ;;
  status)
    if running; then
        echo "keep-awake=on pid=$(cat "$PIDFILE")"
    else
        echo "keep-awake=off"
        exit 1
    fi
    ;;
  *)
    echo "usage: $0 start|stop|status"; exit 2 ;;
esac
