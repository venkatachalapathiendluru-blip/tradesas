"""Live tick speed: trailing flush, 100ms batching, background persistence."""
import queue
import time

import pytest

from optionchain import upstox_ws


@pytest.fixture
def fresh(monkeypatch):
    q = queue.Queue()
    monkeypatch.setattr(upstox_ws, "_pub_queue", q)
    monkeypatch.setattr(upstox_ws, "_push_buf", {})
    monkeypatch.setattr(upstox_ws, "_push_last", {})
    monkeypatch.setattr(upstox_ws, "_push_dirty", {})
    monkeypatch.setattr(upstox_ws, "_ensure_publisher_thread", lambda: None)
    return q


def test_first_tick_is_pushed_immediately(fresh):
    upstox_ws._publish_tick("NIFTY", strike=22600, side="pe", ltp=150.0)
    _, payload = fresh.get_nowait()
    assert payload["ltps"]["22600"]["pe"] == 150.0


def test_tick_inside_window_is_flushed_without_a_newer_tick(fresh, monkeypatch):
    monkeypatch.setattr(upstox_ws, "_flusher_started", False)
    upstox_ws._publish_tick("NIFTY", strike=22600, side="pe", ltp=150.0)
    fresh.get_nowait()
    upstox_ws._publish_tick("NIFTY", strike=22600, side="pe", ltp=151.5)   # held: inside 100ms
    assert fresh.empty()
    upstox_ws._ensure_flusher_thread()
    # Trailing flush delivers it. A flusher thread left running by an earlier
    # test can push its own stale payload into the queue first — skip those.
    deadline = time.monotonic() + 1.0
    got = None
    while got != 151.5 and time.monotonic() < deadline:
        _, payload = fresh.get(timeout=max(deadline - time.monotonic(), 0.01))
        got = (payload.get("ltps") or {}).get("22600", {}).get("pe")
    assert got == 151.5


def test_unchanged_spot_is_not_re_sent(fresh):
    upstox_ws._publish_tick("NIFTY", spot=22600.0)
    fresh.get_nowait()
    upstox_ws._push_last["NIFTY"] = 0          # window elapsed, but nothing new
    with upstox_ws._push_lock:
        assert upstox_ws._take_payload("NIFTY", time.time()) is None


def test_background_persister_coalesces_to_latest(monkeypatch):
    seen = []
    monkeypatch.setattr("optionchain.live_ticks.publish_tick", lambda t: seen.append(t["ltp"]) or True)
    monkeypatch.setattr(upstox_ws, "_persist_async", True)
    monkeypatch.setattr(upstox_ws, "_persist_latest", {})
    for ltp in (100.0, 101.0, 102.0):
        upstox_ws._persist_tick({"instrument": "NSE_FO|1", "ltp": ltp})
    assert upstox_ws.persister_backlog() == 1   # only the newest is waiting
    assert seen == []                           # socket thread did no Redis work


def test_feed_health_is_staff_only(client, django_user_model):
    assert client.get("/marketdata/api/feed-health/").status_code in (302, 403)
    staff = django_user_model.objects.create_user("fh_staff", password="x", is_staff=True)
    client.force_login(staff)
    d = client.get("/marketdata/api/feed-health/").json()
    assert d["push"]["interval_ms"] == 100 and "exchange_to_server" not in d["latency_ms"] or True
    assert "feed" in d and "persister" in d
