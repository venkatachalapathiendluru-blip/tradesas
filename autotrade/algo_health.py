"""Algo health — one screen answering "is the algo running, and is it any good?"

Read-only. Pulls from what already exists:
  heartbeats      hb:* (Django cache) + ta:beat_hb (raw Redis, deploy/healthcheck.sh)
  engine stages   autotrade/services/engine_stage.py
  calibration     accounts/confidence_calibration.py
  replay          backtesting/signal_replay.py (cached 1 h — it walks 5-min paths)
  alerts          logs/healthcheck.log (external cron check)
"""
from __future__ import annotations

import datetime as _dt
import os
import time

import pytz
from django.conf import settings
from django.core.cache import cache

IST = pytz.timezone("Asia/Kolkata")

HEARTBEATS = (
    # key, label, stale after (s), market-hours only
    ("ta:beat_hb", "Celery beat (scheduler)", 300, False),
    ("hb:fast_exit_check", "1-second exit checker (SL / target)", 180, True),
    ("hb:monitor_positions", "Position monitor (every minute)", 300, True),
    ("hb:trade_signals", "Main signal engine (every 5 min)", 1200, True),
    ("hb:secondary_signals", "Secondary engines (every 5 min)", 1200, True),
)
REPLAY_KEY = "algo_health:replay:v1"


def _market_open(now):
    if now.weekday() >= 5:
        return False
    try:
        from marketdata.holidays import closed_day_reason

        if closed_day_reason(now.date()):
            return False
    except Exception:
        pass
    m = now.hour * 60 + now.minute
    return 9 * 60 + 20 <= m <= 15 * 60 + 30


def _raw_redis_get(key):
    try:
        import redis

        return redis.Redis.from_url(os.getenv("REDIS_URL", "redis://localhost:6379/0")).get(key)
    except Exception:
        return None


def heartbeats(now=None):
    now = now or _dt.datetime.now(IST)
    is_open = _market_open(now)
    out = []
    for key, label, stale, market_only in HEARTBEATS:
        raw = _raw_redis_get(key) if key.startswith("ta:") else cache.get(key)
        try:
            age = time.time() - float(raw) if raw is not None else None
        except (TypeError, ValueError):
            age = None
        if age is not None and age <= stale:
            state = "ok"
        elif market_only and not is_open:
            state = "idle"
        else:
            state = "down"
        out.append({"label": label, "state": state, "age": _age_text(age), "stale_min": stale // 60 or 1})
    return {"market_open": is_open, "rows": out, "down": sum(1 for r in out if r["state"] == "down")}


def _age_text(age):
    if age is None:
        return "never"
    if age < 90:
        return f"{int(age)} s ago"
    if age < 5400:
        return f"{int(age // 60)} min ago"
    if age < 172800:
        return f"{age / 3600:.1f} h ago"
    return f"{int(age // 86400)} d ago"


def engines():
    from accounts.confidence_calibration import table
    from autotrade.services.engine_stage import ENGINES, stage_info

    try:
        cal = table()
    except Exception:
        cal = {"engine": {}, "cell": {}, "global": (0, 0, 0.5)}
    rows = []
    for e in ENGINES:
        s = stage_info(e)
        sig = s.get("signals") or {}
        paper = s.get("paper") or {}
        w, n, p = cal["engine"].get(e, (0, 0, None))
        rows.append({"engine": e, "stage": s["stage"], "reason": s["reason"],
                     "sig_n": sig.get("n"), "sig_avg": sig.get("avg"), "sig_pf": sig.get("pf"),
                     "paper_n": paper.get("n"), "paper_net": paper.get("net"), "paper_pf": paper.get("pf"),
                     "win_p": round(p * 100) if p is not None else None, "graded": n})
    cells = sorted(({"engine": c[0], "hour": c[1], "vix": c[2], "wins": v[0], "n": v[1], "p": round(v[2] * 100)}
                    for c, v in cal["cell"].items()), key=lambda x: (-x["n"], x["engine"]))
    return {"rows": rows, "cells": cells, "global": cal["global"]}


def replay(refresh=False):
    hit = None if refresh else cache.get(REPLAY_KEY)
    if hit:
        return hit
    try:
        from backtesting.signal_replay import compare

        rows = compare(days=30)
        out = {"rows": [{"preset": r["preset"], **r["overall"], "signals": r["signals"]} for r in rows],
               "at": _dt.datetime.now(IST).strftime("%d %b %H:%M")}
    except Exception as exc:
        out = {"rows": [], "error": str(exc)[:200]}
    cache.set(REPLAY_KEY, out, 3600)
    return out


def recent_alerts(limit=8):
    path = os.path.join(settings.BASE_DIR, "logs", "healthcheck.log")
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.strip() for ln in fh.readlines()[-200:] if "ALERT" in ln]
        return lines[-limit:][::-1]
    except OSError:
        return []


def positions():
    from django.utils import timezone

    from autotrade.models import AutoTrade

    today = timezone.localdate()
    qs = AutoTrade.objects.filter(created_at__date=today)
    return {"open": AutoTrade.objects.filter(status="OPEN").count(),
            "today": qs.count(), "live_today": qs.filter(paper_trade=False).count(),
            "closed_today_pnl": round(sum(float(t.net_pnl_value()) for t in qs.filter(status="CLOSED")))}


def build():
    return {"hb": heartbeats(), "engines": engines(), "replay": replay(), "alerts": recent_alerts(),
            "positions": positions(), "now": _dt.datetime.now(IST).strftime("%a %d %b · %H:%M IST")}
