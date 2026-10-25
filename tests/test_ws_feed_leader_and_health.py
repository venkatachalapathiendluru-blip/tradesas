"""15 Oct 2026: several Daphne starts each opened an Upstox WebSocket with the
same token; Upstox refused every handshake (403) from 05:24 for the rest of the
day, paper entries (REAL_LIVE quotes only) could not open, and service_health
still said every component was OK.

1. Single-leader lock: only one process may hold the Upstox feed.
2. service_health reports the real-time feed during market hours.
"""
import datetime as dt
from unittest import mock

import pytest

from optionchain import upstox_ws as W


@pytest.fixture
def leader_key():
    from django_redis import get_redis_connection

    r = get_redis_connection("default")
    r.delete(W.WS_LEADER_KEY)
    yield r
    r.delete(W.WS_LEADER_KEY)


def _as(ident):
    return mock.patch.object(W, "_leader_id", return_value=ident)


def test_first_process_takes_the_lock(leader_key):
    with _as("host:1"):
        assert W.acquire_ws_leader() is True
    assert leader_key.get(W.WS_LEADER_KEY) in (b"host:1", "host:1")
    assert 0 < leader_key.ttl(W.WS_LEADER_KEY) <= W.WS_LEADER_TTL_S


def test_second_process_stands_by(leader_key):
    with _as("host:1"):
        assert W.acquire_ws_leader()
    with _as("host:2"):
        assert W.acquire_ws_leader() is False


def test_holder_reacquires_and_renews(leader_key):
    with _as("host:1"):
        W.acquire_ws_leader()
        leader_key.expire(W.WS_LEADER_KEY, 5)
        assert W.acquire_ws_leader() is True
        assert leader_key.ttl(W.WS_LEADER_KEY) > 5
        leader_key.expire(W.WS_LEADER_KEY, 5)
        W.renew_ws_leader()
        assert leader_key.ttl(W.WS_LEADER_KEY) > 5


def test_release_only_by_the_holder(leader_key):
    with _as("host:1"):
        W.acquire_ws_leader()
    with _as("host:2"):
        W.release_ws_leader()
    assert leader_key.get(W.WS_LEADER_KEY) is not None
    with _as("host:1"):
        W.release_ws_leader()
    assert leader_key.get(W.WS_LEADER_KEY) is None


def test_expired_holder_is_replaced(leader_key):
    with _as("host:1"):
        W.acquire_ws_leader()
    leader_key.delete(W.WS_LEADER_KEY)                 # holder died; TTL elapsed
    with _as("host:2"):
        assert W.acquire_ws_leader() is True


def test_redis_failure_fails_open():
    with mock.patch.object(W, "_leader_redis", side_effect=ConnectionError("redis down")):
        assert W.acquire_ws_leader() is True           # same as before the lock existed


def test_standby_process_never_connects(leader_key):
    feed = W.UpstoxRealtimeFeed()
    calls = {"n": 0}

    def _wait(_s):
        calls["n"] += 1
        feed._stop_event.set()                          # one loop iteration
        return True

    with _as("host:2"), \
         mock.patch.object(feed, "_get_access_token", return_value="tok"), \
         mock.patch.object(feed, "_build_instrument_keys", return_value=["NSE_INDEX|Nifty 50"]), \
         mock.patch.object(feed, "_connect") as connect, \
         mock.patch.object(feed._stop_event, "wait", side_effect=_wait):
        leader_key.set(W.WS_LEADER_KEY, "host:1", ex=60)  # another process leads
        feed._run_loop()
    assert not connect.called and calls["n"] == 1


def test_leader_connects(leader_key):
    feed = W.UpstoxRealtimeFeed()

    def _connect(tok, keys):
        feed._stop_event.set()

    with _as("host:1"), \
         mock.patch.object(feed, "_get_access_token", return_value="tok"), \
         mock.patch.object(feed, "_build_instrument_keys", return_value=["NSE_INDEX|Nifty 50"]), \
         mock.patch.object(feed, "_connect", side_effect=_connect) as connect:
        feed._run_loop()
    assert connect.called


# ── service_health: realtime_feed ───────────────────────────────────────────

IST_OPEN = dt.datetime(2026, 10, 15, 10, 30)
IST_CLOSED = dt.datetime(2026, 10, 15, 20, 0)


def _at(naive):
    from autotrade.algo_health import IST

    return IST.localize(naive)


def test_realtime_feed_idle_when_market_closed():
    from autotrade.service_health import check_realtime_feed

    row = check_realtime_feed(now=_at(IST_CLOSED))
    assert row["ok"] and "idle" in row["detail"]


def test_realtime_feed_fails_when_ticks_missing_in_market_hours():
    from autotrade.service_health import check_realtime_feed

    with mock.patch("autotrade.services.execution_guard.check_ws_freshness",
                    return_value=(False, "WS heartbeat missing for NIFTY — no tick yet or WS disconnected")), \
         mock.patch("marketdata.holidays.closed_day_reason", return_value=""):
        row = check_realtime_feed(now=_at(IST_OPEN))
    assert not row["ok"] and "entries are blocked" in row["detail"] and "403" in row["detail"]


def test_realtime_feed_ok_with_fresh_ticks():
    from autotrade.service_health import check_realtime_feed

    with mock.patch("autotrade.services.execution_guard.check_ws_freshness", return_value=(True, "")), \
         mock.patch("marketdata.holidays.closed_day_reason", return_value=""):
        row = check_realtime_feed(now=_at(IST_OPEN))
    assert row["ok"] and row["detail"] == "Upstox ticks fresh"


def test_snapshot_includes_realtime_feed():
    from autotrade import service_health as sh

    with mock.patch.object(sh, "check_database", return_value=sh._row("database", True, "")), \
         mock.patch.object(sh, "check_cache", return_value=sh._row("redis_cache", True, "")), \
         mock.patch.object(sh, "check_workers", return_value=sh._row("celery_workers", True, "")), \
         mock.patch.object(sh, "check_backlog", return_value=sh._row("queue_backlog", True, "")), \
         mock.patch.object(sh, "check_heartbeats", return_value=sh._row("heartbeats", True, "")), \
         mock.patch.object(sh, "check_order_proxy", return_value=sh._row("order_proxy", True, "")), \
         mock.patch.object(sh, "check_fastapi", return_value=sh._row("fastapi", True, "")), \
         mock.patch.object(sh, "check_exit_tasks", return_value=sh._row("exit_tasks", True, "")), \
         mock.patch.object(sh, "check_realtime_feed", return_value=sh._row("realtime_feed", False, "down")):
        snap = sh.snapshot(app=object(), web=False)
    assert "realtime_feed" in [c["name"] for c in snap["checks"]] and snap["ok"] is False
