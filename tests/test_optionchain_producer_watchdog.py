"""
Option-chain producer freeze & watchdog repair tests.

Locks the behavior of ``optionchain.data_cache`` producer telemetry, stall
detection, watch-dog restart/escalation, generation identity, duplicate-restart
protection, external health visibility (``producer_health``), deadline-bounded
blocking calls and the loop-progress watermark.

Root-cause context (2026-09-16 offline analysis):
  * 09:58→10:11 IST the producer stopped refreshing (capture saw ``feed 999s
    old`` every minute) and even the in-process watchdog produced no log line
    — the failure was process-wide, unrecoverable in-process.
  * What CAN be made reliable in-process (and is tested here): thread-level
    stalls, zombie-loop suppression, monotonic progress vs wall-clock data
    freshness, and an external ``optchain:health`` heartbeat so an out-of-
    process observer sees HEALTHY/STALE/STALLED/RECOVERING/FAILED.

REAL_BROKER_CALLS == 0: every network, thread-spawn, Redis and broker
boundary is mocked.  No config-level timeout or freshness constant is
invented by these tests; they only assert the existing contract values.
"""

import threading
import time
from unittest import mock

import pytest

from optionchain import data_cache as dc

pytestmark = pytest.mark.unit


# ── Test doubles ─────────────────────────────────────────────────────────────────
class _FakeCache:
    """Drop-in django.core.cache stand-in (same shape as test_provider_abstraction)."""

    def __init__(self):
        self.data = {}

    def get(self, key, *a, **kw):
        return self.data.get(key)

    def set(self, key, value, timeout=None):
        self.data[key] = value
        return True

    def delete(self, key):
        self.data.pop(key, None)


class _FakeThread:
    """Thread stand-in: start() is a no-op (no real producer thread)."""

    created = 0

    def __init__(self, *a, **kw):
        type(self).created += 1
        self.ident = 9000 + type(self).created
        self._alive = True

    def start(self):
        pass

    def is_alive(self):
        return self._alive


def _patch_thread_factory(monkeypatch, dead=False):
    """Point data_cache's threading.Thread at _FakeThread, optionally dead."""

    def _factory(*a, **kw):
        _t = _FakeThread(*a, **kw)
        if dead:
            _t._alive = False
        return _t

    monkeypatch.setattr(dc.threading, "Thread", _factory)


@pytest.fixture
def fake_cache():
    """Patch django cache for tests that hit optchain:health / L2 writes."""
    _fk = _FakeCache()
    with mock.patch("django.core.cache.cache", new=_fk):
        yield _fk


@pytest.fixture(autouse=True)
def _reset_producer_state():
    """Roll back module-level producer state after every test."""
    _snap = {
        "_cache": dict(dc._cache),
        "_last_refresh": dict(dc._last_refresh),
        "_feed_started": dc._feed_started,
        "_feed_generation": dc._feed_generation,
        "_feed_thread": dc._feed_thread,
        "_restart_count": dc._restart_count,
        "_last_restart_ts": dc._last_restart_ts,
        "_last_escalation_ts": dc._last_escalation_ts,
        "_last_progress_mono": dc._last_progress_mono,
        "_signal_switch_state": dict(dc._signal_switch_state),
    }
    yield
    dc._cache.clear()
    dc._cache.update(_snap["_cache"])
    dc._last_refresh.clear()
    dc._last_refresh.update(_snap["_last_refresh"])
    dc._feed_started = _snap["_feed_started"]
    dc._feed_generation = _snap["_feed_generation"]
    dc._feed_thread = _snap["_feed_thread"]
    dc._restart_count = _snap["_restart_count"]
    dc._last_restart_ts = _snap["_last_restart_ts"]
    dc._last_escalation_ts = _snap["_last_escalation_ts"]
    dc._last_progress_mono = _snap["_last_progress_mono"]
    dc._signal_switch_state.clear()
    dc._signal_switch_state.update(_snap["_signal_switch_state"])
    _FakeThread.created = 0


def _stale_index_refresh():
    return {"NIFTY": time.time() - dc.FEED_STALL_THRESHOLD - 60}


def _fresh_index_refresh():
    return {"NIFTY": time.time() - 5}


def _alive_feed(dead=False):
    dc._feed_started = True
    _t = _FakeThread()
    if dead:
        _t._alive = False
    dc._feed_thread = _t
    return _t


# ── 1. Progress telemetry + health state machine goals ──────────────────────────
class TestHealthStateMachine:
    def test_healthy_when_index_fresh(self):
        dc._feed_started = True
        dc._feed_thread = _FakeThread()
        _p = dc._health_payload()
        _p["last_refresh"] = _fresh_index_refresh()
        _p["data_fresh"] = True
        assert dc._health_state(_p) == "HEALTHY"

    def test_stale_when_loop_iterating_but_no_data(self):
        _alive_feed()
        dc._last_progress_mono = time.monotonic()  # loop advancing
        _p = dc._health_payload()
        _p["last_refresh"] = _stale_index_refresh()
        _p["data_fresh"] = False
        _p["progress_fresh"] = True
        assert dc._health_state(_p) == "STALE"

    def test_stalled_when_loop_frozen_and_data_stale(self):
        _alive_feed()
        dc._last_progress_mono = 0.0  # loop never/stopped ticking
        _p = dc._health_payload()
        _p["last_refresh"] = _stale_index_refresh()
        _p["data_fresh"] = False
        _p["progress_fresh"] = False
        assert dc._health_state(_p) == "STALLED"

    def test_failed_when_thread_dead(self):
        _alive_feed(dead=True)
        _p = dc._health_payload()
        assert dc._health_state(_p) == "FAILED"

    def test_failed_when_never_started(self):
        dc._feed_started = False
        _p = dc._health_payload()
        assert dc._health_state(_p) == "FAILED"

    def test_payload_exposes_progress_and_gen_fields(self):
        _t = _alive_feed()
        dc._last_progress_mono = time.monotonic() - 11
        dc._last_refresh["NIFTY"] = time.time() - 7
        dc._restart_count = 3
        _p = dc._health_payload()
        for _k in (
            "key", "gen", "pid", "started", "thread_alive", "thread_id",
            "last_refresh", "age_max", "progress_ago", "data_fresh",
            "progress_fresh", "restart_count", "last_restart_ts", "ts", "state",
        ):
            assert _k in _p, _k
        assert _p["thread_id"] == _t.ident
        assert _p["data_fresh"] is True
        assert _p["progress_fresh"] is True
        assert _p["progress_ago"] is not None
        assert _p["state"] == "HEALTHY"


# ── 2. Watchdog detection → ok / restart / escalate ─────────────────────────────
class TestWatchdogTick:
    def test_healthy_loop_not_restarted(self, fake_cache):
        _alive_feed()
        dc._last_refresh = _fresh_index_refresh()
        dc._last_progress_mono = time.monotonic()
        _d = dc._watchdog_tick()
        assert _d["action"] == "ok"

    def test_loop_iterating_no_data_is_ok_not_restart(self, fake_cache):
        _alive_feed()
        dc._last_refresh = _stale_index_refresh()
        dc._last_progress_mono = time.monotonic()  # still iterating
        _d = dc._watchdog_tick()
        assert _d["action"] == "ok"
        assert _d["progress_fresh"] is True

    def test_frozen_loop_restarted_with_new_gen(self, fake_cache, monkeypatch):
        _patch_thread_factory(monkeypatch)
        _alive_feed()
        dc._last_refresh = _stale_index_refresh()
        dc._last_progress_mono = 0.0  # in-place freeze
        _gen_before = dc._feed_generation
        _d = dc._watchdog_tick()
        assert _d["action"] == "restart"
        assert _d["gen"] == _gen_before + 1
        assert dc._feed_generation == _gen_before + 1
        assert dc._restart_count == 1
        assert dc._last_restart_ts > 0
        assert dc._last_progress_mono == 0.0  # watermark reset for new gen
        assert fake_cache.data[dc.HEALTH_KEY]["state"] == "RECOVERING"

    def test_dead_thread_restarted_even_when_data_fresh(self, fake_cache, monkeypatch):
        _patch_thread_factory(monkeypatch)
        _alive_feed(dead=True)
        dc._last_refresh = _fresh_index_refresh()  # data still inside window
        dc._last_progress_mono = time.monotonic() - 5
        _d = dc._watchdog_tick()
        assert _d["action"] == "restart"
        assert _d["reason"] == "loop-thread-dead"

    def test_restart_escalates_when_still_stalled_in_cooldown(self, fake_cache, monkeypatch):
        _patch_thread_factory(monkeypatch)
        dc._restart_count = 1
        dc._last_restart_ts = time.time()  # within RESTART_COOLDOWN_SECONDS
        dc._last_escalation_ts = 0.0
        _alive_feed()
        dc._last_refresh = _stale_index_refresh()
        dc._last_progress_mono = 0.0
        _d = dc._watchdog_tick()
        assert _d["action"] == "escalate"
        assert dc._restart_count == 1  # no second restart
        assert dc._last_escalation_ts > 0
        assert fake_cache.data[dc.HEALTH_KEY]["state"] == "STALLED"

    def test_recovers_after_restart_production_resumes(self, fake_cache):
        _alive_feed()
        dc._last_restart_ts = time.time() - 5  # a restart happened recently
        dc._last_refresh = _fresh_index_refresh()  # ...and production resumed
        dc._last_progress_mono = time.monotonic()
        _d = dc._watchdog_tick()
        assert _d["action"] == "ok"

    def test_not_started_never_restarts(self, fake_cache):
        _d = dc._watchdog_tick()
        assert _d["action"] == "not_started"


# ── 3. Generation identity + duplicate-restart protection ───────────────────────
class TestGenerationGuard:
    def test_superseded_refresh_is_refused_upfront(self):
        _alive_feed()
        dc._feed_generation = 5
        dc._last_refresh = {}
        dc._refresh_one("NIFTY", gen=1)  # old generation caller
        assert dc._last_refresh == {}  # no store path reached

    def test_old_loop_exits_on_supersede_without_refreshing(self, fake_cache, monkeypatch):
        _marked = []
        monkeypatch.setattr(dc, "_refresh_one", lambda idx, gen: _marked.append(idx))
        monkeypatch.setattr(dc.time, "sleep", lambda *a: None)
        dc._feed_generation = 9
        dc._refresh_loop(gen=1)  # superseded loop must return, never refresh
        assert _marked == []  # _refresh_one never called with old gen

    def test_loop_rotates_all_three_indices(self, fake_cache, monkeypatch):
        class _Break(BaseException):
            pass

        _seen = []
        _orig_num = len(_seen)

        def _fake_refresh(idx, gen):
            _seen.append(idx)
            if len(_seen) >= _orig_num + 3:
                raise _Break()  # BaseException → escapes the except handler

        monkeypatch.setattr(dc, "_refresh_one", _fake_refresh)
        monkeypatch.setattr(dc.time, "sleep", lambda *a: None)
        dc._feed_generation = 3
        with pytest.raises(_Break):
            dc._refresh_loop(gen=3)
        assert _seen == ["NIFTY", "SENSEX", "BANKNIFTY"]
        assert dc._last_progress_mono > 0  # watermark advanced by the loop

    def test_start_guards_against_duplicate_producers(self, fake_cache, monkeypatch):
        _patch_thread_factory(monkeypatch)
        dc.start_background_feed()
        _threads_after_first = _FakeThread.created
        assert dc._feed_started is True
        assert _FakeThread.created == 2  # loop + watchdog
        dc.start_background_feed()  # duplicate call must be a no-op
        assert _FakeThread.created == _threads_after_first


# ── 4. Deadline-bounded blocking calls ───────────────────────────────────────────
class TestRunWithDeadline:
    def test_fast_call_returns_value(self):
        assert dc._run_with_deadline(lambda: 42, 0.2) == 42

    def test_timeout_returns_on_timeout_and_does_not_raise(self):
        def _slow():
            time.sleep(1)

        assert dc._run_with_deadline(_slow, 0.05, on_timeout="T-O") == "T-O"

    def test_exception_in_target_is_propagated(self):
        def _boom():
            raise ValueError("boom")

        with pytest.raises(ValueError):
            dc._run_with_deadline(_boom, 0.2)

    def test_services_yfinance_fallback_is_bounded(self, fake_cache, monkeypatch):
        """_fetch_live_spot_and_vix must route yfinance through _run_with_deadline
        (no unbounded fast_info call inside the producer path)."""
        import optionchain.services as svc

        # Tier 0 (WS-fed in-memory cache) may hold a real quote left by earlier
        # tests in the same process; empty it so the fallback path is exercised.
        monkeypatch.setattr(dc, "get", lambda *_a, **_k: {})
        monkeypatch.setattr(svc, "requests", mock.MagicMock())  # NSE walk raises
        svc.requests.get.side_effect = RuntimeError("nse down")
        monkeypatch.setattr(
            dc, "_run_with_deadline", mock.Mock(side_effect=[29500.25, 15.75])
        )
        _spot, _vix = svc._fetch_live_spot_and_vix("NIFTY")
        assert (_spot, _vix) == (29500.25, 15.75)
        assert dc._run_with_deadline.call_count == 2  # spot + vix lookups


# ── 5. External health visibility (producer_health) ─────────────────────────────
class TestProducerHealthReader:
    def test_no_heartbeat_is_failed(self, fake_cache):
        _h = dc.producer_health()
        assert _h["status"] == "FAILED"
        assert _h["reason"] == "no_heartbeat"

    def test_expired_heartbeat_is_failed(self, fake_cache):
        fake_cache.data[dc.HEALTH_KEY] = {
            "ts": time.time() - dc.HEALTH_TTL - 60, "state": "HEALTHY",
        }
        _h = dc.producer_health()
        assert _h["status"] == "FAILED"
        assert _h["reason"] == "heartbeat_expired"

    def test_present_fresh_healthy(self, fake_cache):
        fake_cache.data[dc.HEALTH_KEY] = {"ts": time.time(), "state": "HEALTHY"}
        assert dc.producer_health()["status"] == "HEALTHY"

    def test_present_fresh_stalled_passthrough(self, fake_cache):
        fake_cache.data[dc.HEALTH_KEY] = {"ts": time.time(), "state": "STALLED"}
        assert dc.producer_health()["status"] == "STALLED"

    def test_present_fresh_recovering_passthrough(self, fake_cache):
        fake_cache.data[dc.HEALTH_KEY] = {"ts": time.time(), "state": "RECOVERING"}
        assert dc.producer_health()["status"] == "RECOVERING"


# ── 6. Observability: thread-stack dump + heartbeat publish ─────────────────────
class TestObservability:
    def test_stack_dump_returns_bounded_frames(self, caplog):
        # The label goes to the log line; the returned text is the (bounded)
        # stack dump, which may be truncated when many threads are alive.
        with caplog.at_level("WARNING"):
            _txt = dc._dump_thread_stacks("stall-test")
        assert any("stall-test" in r.getMessage() for r in caplog.records)
        assert "tid=" in _txt
        assert 0 < len(_txt) <= 8000 + len("\n…(dump truncated)")

    def test_publish_health_writes_ttl_and_payload(self, fake_cache):
        _alive_feed()
        dc._last_refresh = _fresh_index_refresh()
        dc._last_progress_mono = time.monotonic()
        _p = dc._publish_health()
        assert _p is not None
        assert fake_cache.data[dc.HEALTH_KEY]["state"] == "HEALTHY"

    def test_publish_health_never_raises(self):
        with mock.patch("django.core.cache.cache", new=None):
            # cache is None → the lazy `import cache` yields None → getattr blows
            dc._last_progress_mono = time.monotonic()
            _p = dc._publish_health("WEIRD")
            assert _p is None