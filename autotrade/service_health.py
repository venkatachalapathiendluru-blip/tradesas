"""Service health snapshot (C-3) — read-only, one call per component.

Used by `manage.py service_health`. Complements deploy/healthcheck.sh (cron,
shell, no Python) with the checks that need Django: a real DB query, Celery
worker ping per queue, queue depth through the broker connection, task
heartbeats (algo_health) and the exit-task drop/delay counters
(trading_assistant/celery.py).

Each check returns {"name", "ok", "detail"}; nothing here writes, retries or
restarts anything.
"""
from __future__ import annotations

import datetime as _dt

QUEUE_BACKLOG_MAX = {"celery": 500, "exits": 30}


def _row(name, ok, detail):
    return {"name": name, "ok": bool(ok), "detail": detail}


def check_web(url, timeout=5):
    try:
        import requests

        r = requests.get(url, timeout=timeout, allow_redirects=False)
        return _row("web", r.status_code in (200, 301, 302), f"HTTP {r.status_code} {url}")
    except Exception as exc:
        return _row("web", False, f"{url}: {type(exc).__name__}")


def check_database():
    try:
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return _row("database", True, f"{connection.vendor} ok")
    except Exception as exc:
        return _row("database", False, f"{type(exc).__name__}: {str(exc)[:120]}")


def check_cache():
    try:
        from django.core.cache import cache

        key = "service_health:probe"
        cache.set(key, 1, 30)
        return _row("redis_cache", cache.get(key) == 1, "set/get ok" if cache.get(key) == 1 else "set/get mismatch")
    except Exception as exc:
        return _row("redis_cache", False, f"{type(exc).__name__}: {str(exc)[:120]}")


def expected_queues():
    from trading_assistant.celery_routing import DEFAULT_QUEUE, EXIT_QUEUE, dedicated_exit_queue_enabled

    return [DEFAULT_QUEUE, EXIT_QUEUE] if dedicated_exit_queue_enabled() else [DEFAULT_QUEUE]


def check_workers(app, timeout=2.0):
    """Every expected queue has at least one live consumer (control ping)."""
    try:
        insp = app.control.inspect(timeout=timeout)
        active = insp.active_queues() or {}
    except Exception as exc:
        return _row("celery_workers", False, f"inspect failed: {type(exc).__name__}")
    consumers = {}
    for node, queues in active.items():
        for q in queues or []:
            consumers.setdefault(q.get("name"), []).append(node)
    missing = [q for q in expected_queues() if not consumers.get(q)]
    detail = ", ".join(f"{q}: {','.join(sorted(n))}" for q, n in sorted(consumers.items())) or "no workers answered"
    if missing:
        detail = f"no consumer for {missing} — {detail}"
    return _row("celery_workers", not missing, detail)


def queue_depths(app):
    out = {}
    with app.connection_for_write() as conn:
        ch = conn.default_channel
        for q in expected_queues():
            try:
                out[q] = ch.queue_declare(queue=q, passive=True).message_count
            except Exception:
                out[q] = None   # queue never declared = nothing waiting
                ch = conn.channel()
    return out


def check_backlog(app):
    try:
        depths = queue_depths(app)
    except Exception as exc:
        return _row("queue_backlog", False, f"broker unreachable: {type(exc).__name__}")
    over = {q: n for q, n in depths.items() if n is not None and n > QUEUE_BACKLOG_MAX.get(q, 500)}
    return _row("queue_backlog", not over, f"{depths}" + (f" over limit: {over}" if over else ""))


def check_heartbeats():
    try:
        from autotrade.algo_health import heartbeats

        hb = heartbeats()
    except Exception as exc:
        return _row("heartbeats", False, f"{type(exc).__name__}: {str(exc)[:120]}")
    down = [r["label"] for r in hb["rows"] if r["state"] == "down"]
    detail = "; ".join(f"{r['label']}: {r['state']} ({r['age']})" for r in hb["rows"])
    return _row("heartbeats", not down, detail)


def check_realtime_feed(now=None):
    """Upstox real-time WebSocket ticks (REAL_LIVE). Paper and live entries
    need them; on 15 Oct the feed was refused (403) from 05:24 and no entry
    could open all session while every other check said OK."""
    try:
        from autotrade.algo_health import IST, _market_open
        from autotrade.services.execution_guard import check_ws_freshness

        now = now or _dt.datetime.now(IST)
        if not _market_open(now):
            return _row("realtime_feed", True, "idle (market closed)")
        ok, why = check_ws_freshness("NIFTY")
        if ok:
            return _row("realtime_feed", True, "Upstox ticks fresh")
        return _row("realtime_feed", False,
                    f"{why} — entries need REAL_LIVE quotes, so new paper/live entries are blocked. "
                    "Check logs/django.log for [WS-FEED] 403; re-login at /marketdata/upstox/auth/")
    except Exception as exc:
        return _row("realtime_feed", False, f"{type(exc).__name__}: {str(exc)[:120]}")


PROXY_PROBE_HOST = "api.upstox.com"   # allowed by the VM's Squid ACL (docs/UPSTOX_STATIC_IP.md)
FASTAPI_HEALTH_URL = "http://127.0.0.1:8003/health"


def proxy_connect_status(host, port, timeout=5.0):
    """Squid's reply code to a bare ``CONNECT api.upstox.com:443``.

    Proves this machine -> SSH tunnel -> VM -> Squid -> Upstox (TCP) without an
    order: no TLS handshake, HTTP request or token reaches Upstox — the socket
    closes as soon as the status line is read. None = unparsable reply.
    Raises OSError (refused, timeout) like socket.create_connection."""
    import socket

    with socket.create_connection((host, port), timeout=timeout) as s:
        s.settimeout(timeout)
        s.sendall(f"CONNECT {PROXY_PROBE_HOST}:443 HTTP/1.1\r\nHost: {PROXY_PROBE_HOST}:443\r\n\r\n".encode())
        parts = s.makefile("rb").readline(200).decode("latin-1").split()
    return int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else None


def check_order_proxy(timeout=5.0):
    """UPSTOX_ORDER_PROXY (static-IP SSH tunnel) reaches Upstox. Orders, exits
    and SL changes go only through it (fail-closed). On 21–22 Oct it was down
    for a day (home IP changed, VM firewall allows one /32) while this row said
    OK because every profile was paper — so a down tunnel FAILS whatever the
    profiles are; the LIVE count only sharpens the message. Probe: see
    proxy_connect_status (nothing is ordered, no token is sent)."""
    import socket
    from urllib.parse import urlsplit

    try:
        from autotrade.models import AutoTradeProfile
        from autotrade.services.upstox_orders import order_proxy

        proxy = order_proxy()
        live = AutoTradeProfile.objects.filter(enabled=True, paper_mode=False).count()
        if not proxy:
            return _row("order_proxy", not live, "not configured — orders go direct"
                        + (f"; {live} LIVE profile(s) will be rejected (unregistered IP)" if live else ""))
        u = urlsplit(proxy)
        where = f"{u.hostname}:{u.port or 80}"          # never the userinfo part
        try:
            code = proxy_connect_status(u.hostname, u.port or 80, timeout)
        except ConnectionRefusedError:
            why = (f"tunnel DOWN (nothing listening on {where}) — SSH to the VM failing; "
                   "home IP changed? run: bash scripts/upstox_proxy_allow_ip.sh")
        except socket.timeout:
            why = f"tunnel STALE ({where} accepted but the proxy did not answer in {timeout:.0f} s)"
        except OSError as exc:
            why = f"tunnel DOWN ({where}: {type(exc).__name__})"
        else:
            if code == 200:
                return _row("order_proxy", True, f"tunnel up ({where} → proxy → {PROXY_PROBE_HOST}:443)")
            why = f"proxy refused CONNECT {PROXY_PROBE_HOST}:443 (HTTP {code}) via {where}"
        impact = (f"{live} LIVE profile(s): orders and exits will FAIL" if live
                  else "all profiles paper — a live switch would fail")
        return _row("order_proxy", False, f"{why}; {impact}")
    except Exception as exc:
        return _row("order_proxy", False, f"{type(exc).__name__}: {str(exc)[:120]}")


def check_fastapi(url=FASTAPI_HEALTH_URL, timeout=5):
    """FastAPI (run_fastapi.py, port 8003) is listening and /health says ok."""
    try:
        import requests

        r = requests.get(url, timeout=timeout, allow_redirects=False)
    except requests.exceptions.ConnectTimeout:
        return _row("fastapi", False, f"not answering ({url}: connect timeout) — check logs/fastapi.log")
    except requests.exceptions.ConnectionError:
        return _row("fastapi", False, f"not listening ({url}: connection refused) — check logs/fastapi.log")
    except Exception as exc:
        return _row("fastapi", False, f"{url}: {type(exc).__name__} — check logs/fastapi.log")
    try:
        ok = r.status_code == 200 and r.json().get("ok") is True
    except ValueError:
        ok = False
    return _row("fastapi", ok, f"HTTP {r.status_code} {url}" + ("" if ok else " — /health not ok"))


def exit_task_counters(day=None):
    from django.core.cache import cache

    from trading_assistant.celery import FAST_EXIT_TASK, obs_key
    from trading_assistant.celery_routing import EXIT_TASKS

    day = day or _dt.date.today().strftime("%Y%m%d")
    out = {}
    for task in EXIT_TASKS:
        for metric in ("expired", "revoked", "failed", "late"):
            v = cache.get(obs_key(task, metric, day))
            if v:
                out[f"{task}:{metric}"] = v
    for metric in ("last_delay_ms", "max_delay_ms"):
        v = cache.get(obs_key(FAST_EXIT_TASK, metric, day))
        if v is not None:
            out[f"{FAST_EXIT_TASK}:{metric}"] = v
    return out


def check_exit_tasks():
    try:
        c = exit_task_counters()
    except Exception as exc:
        return _row("exit_tasks", False, f"{type(exc).__name__}: {str(exc)[:120]}")
    bad = {k: v for k, v in c.items() if k.rsplit(":", 1)[1] in ("expired", "failed", "late")}
    return _row("exit_tasks", not bad, f"today: {c or 'no drops, failures or delays recorded'}")


def check_live_safety():
    """Live positions/orders a person must settle: any live trade that makes
    live_policy refuse entries (unprotected position, unknown order, unpriced
    close, unconfirmed P&L basis, kill-switch leftover). Read-only."""
    try:
        from autotrade.models import AutoTrade
        from autotrade.services.live_policy import account_entry_block

        users = list(AutoTrade.objects.filter(paper_trade=False).exclude(
            status__in=("FAILED", "CANCELLED")).values_list("user_id", flat=True).distinct())
        blocked = [f"user {u}: {r}" for u in users for r in [account_entry_block(u)] if r]
        if blocked:
            return _row("live_safety", False, "; ".join(blocked)[:400])
        return _row("live_safety", True, f"no unsettled live trades ({len(users)} live users)")
    except Exception as exc:
        return _row("live_safety", False, f"{type(exc).__name__}: {str(exc)[:120]}")


def snapshot(app=None, url="http://127.0.0.1:8002/", web=True, fastapi=None):
    if app is None:
        from trading_assistant.celery import app
    checks = []
    if web:
        checks.append(check_web(url))
    checks += [check_database(), check_cache(), check_workers(app), check_backlog(app),
               check_heartbeats(), check_realtime_feed(), check_order_proxy(), check_exit_tasks(),
               check_live_safety()]
    if fastapi is None:
        # Hosted deploys (docker-compose.prod.yml) run no FastAPI/React —
        # SERVICE_HEALTH_FASTAPI=false there; the laptop stack runs it.
        from django.conf import settings

        fastapi = bool(getattr(settings, "SERVICE_HEALTH_FASTAPI", True))
    if fastapi:
        checks.append(check_fastapi())
    else:
        checks.append(_row("fastapi", True, "not part of this deployment (not checked)"))
    return {"ok": all(c["ok"] for c in checks), "checks": checks,
            "at": _dt.datetime.now().isoformat(timespec="seconds")}
