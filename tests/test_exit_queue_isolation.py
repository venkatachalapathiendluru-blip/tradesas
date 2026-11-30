"""C-4: exit tasks on their own queue, plus drop/delay observability.

Routing is opt-in (CELERY_DEDICATED_EXIT_QUEUE) because a route is only safe
when a worker consumes the queue. These tests pin: which tasks move, that
nothing else moves, that publishing really lands on the `exits` queue of the
(in-memory) broker, and that a dropped/late/failed exit check is counted.
The latency-under-load evidence comes from scripts/loadtest_exit_latency.py
(real workers on a disposable Redis), not from these unit tests.
"""
import datetime

import pytest
from celery import Celery

from trading_assistant import celery_routing as cr


def test_routing_is_off_by_default_and_on_with_the_flag():
    assert cr.exit_task_routes({}) == {}
    assert cr.exit_task_routes({cr.ENV_FLAG: "0"}) == {}
    for on in ("1", "true", "YES", "on"):
        assert cr.exit_task_routes({cr.ENV_FLAG: on}) == {
            "autotrade.fast_exit_check": {"queue": "exits"},
            "autotrade.monitor_positions": {"queue": "exits"},
            "autotrade.eod_close_all": {"queue": "exits"},
        }


def test_only_exit_tasks_are_rerouted():
    routes = cr.exit_task_routes({cr.ENV_FLAG: "1"})
    for other in ("accounts.generate_trade_signals", "autotrade.execute_auto_trade",
                  "mbie.realtime_ai_sweep", "marketdata.live_ai_shadow_scan"):
        assert other not in routes


def test_every_routed_task_is_a_registered_project_task():
    """A typo in EXIT_TASKS would silently leave a task on the shared queue."""
    import autotrade.tasks  # noqa: F401 — registers the shared tasks
    from trading_assistant.celery import app

    for name in cr.EXIT_TASKS:
        assert name in app.tasks, name


def test_beat_still_sends_fast_exit_check_every_second_with_expiry():
    """The schedule is unchanged by the queue split (1 s, expires 2 s)."""
    from django.conf import settings

    entry = settings.CELERY_BEAT_SCHEDULE["autotrade-fast-exit-check"]
    assert entry["task"] == "autotrade.fast_exit_check"
    assert entry["schedule"] == 1.0
    assert entry["options"] == {"expires": 2}


def _queue_size(app, queue):
    with app.connection_for_write() as conn:
        return conn.default_channel._size(queue)


def test_publish_lands_on_exits_queue_when_enabled_and_default_queue_when_not():
    """Real Celery routing through the in-memory broker (root conftest)."""
    for flag, expect in (("1", "exits"), ("0", "celery")):
        probe = Celery("route_probe", broker="memory://", set_as_current=False)
        probe.conf.update(task_routes=cr.exit_task_routes({cr.ENV_FLAG: flag}),
                          task_default_queue="celery")
        try:
            before = {q: _queue_size(probe, q) for q in ("exits", "celery")}
            probe.send_task("autotrade.fast_exit_check", expires=2)
            probe.send_task("mbie.realtime_ai_sweep")
            after = {q: _queue_size(probe, q) for q in ("exits", "celery")}
            if expect == "exits":
                assert after["exits"] == before["exits"] + 1
                assert after["celery"] == before["celery"] + 1      # AI task only
            else:
                assert after["exits"] == before["exits"]
                assert after["celery"] == before["celery"] + 2
        finally:
            probe.close()


# ── observability ────────────────────────────────────────────────────────────

class _Task:
    def __init__(self, name, expires=None):
        self.name = name
        self.request = type("R", (), {"expires": expires})()


@pytest.fixture
def obs(settings):
    from django.core.cache import cache

    import trading_assistant.celery as tc

    keys = [tc.obs_key(t, m) for t in cr.EXIT_TASKS
            for m in ("expired", "revoked", "failed", "late", "last_delay_ms", "max_delay_ms")]
    cache.delete_many(keys)
    yield tc
    cache.delete_many(keys)


def test_expired_exit_check_is_counted_and_logged(obs, caplog, monkeypatch):
    from django.core.cache import cache

    monkeypatch.setattr(obs, "_exit_window_open", lambda: True)
    t = _Task("autotrade.fast_exit_check")
    obs.on_task_revoked(sender=t, expired=True)
    obs.on_task_revoked(sender=t, expired=True)
    assert cache.get(obs.obs_key("autotrade.fast_exit_check", "expired")) == 2
    assert "expired before it ran" in caplog.text


def test_expired_exit_check_outside_market_hours_is_not_counted(obs, monkeypatch):
    """Checks queued across an overnight worker restart expire unused — not a starved checker."""
    from django.core.cache import cache

    monkeypatch.setattr(obs, "_exit_window_open", lambda: False)
    obs.on_task_revoked(sender=_Task("autotrade.fast_exit_check"), expired=True)
    assert cache.get(obs.obs_key("autotrade.fast_exit_check", "expired")) is None


def test_revoked_non_exit_task_is_ignored(obs):
    from django.core.cache import cache

    obs.on_task_revoked(sender=_Task("mbie.realtime_ai_sweep"), expired=True)
    assert cache.get(obs.obs_key("mbie.realtime_ai_sweep", "expired")) is None


def test_exit_task_failure_is_counted(obs):
    from django.core.cache import cache

    obs.on_task_failure(sender=_Task("autotrade.monitor_positions"), task_id="abc123",
                        exception=RuntimeError("boom"), args=(), kwargs={}, traceback=None, einfo=None)
    assert cache.get(obs.obs_key("autotrade.monitor_positions", "failed")) == 1


def test_scheduling_delay_is_derived_from_message_expiry(obs):
    now = datetime.datetime(2026, 10, 14, 10, 0, 5, tzinfo=datetime.timezone.utc)
    published = now - datetime.timedelta(seconds=1.5)
    expires = (published + datetime.timedelta(seconds=2)).isoformat()
    assert obs.scheduling_delay_secs(expires, 2.0, now=now) == pytest.approx(1.5)
    assert obs.scheduling_delay_secs(None, 2.0) is None
    assert obs.scheduling_delay_secs("not-a-date", 2.0) is None


def test_prerun_records_delay_and_flags_late_checks(obs, caplog):
    from django.core.cache import cache

    late = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(seconds=1)).isoformat()
    obs.on_task_prerun(task=_Task("autotrade.fast_exit_check", expires=late))   # published 3 s ago
    assert cache.get(obs.obs_key("autotrade.fast_exit_check", "late")) == 1
    assert cache.get(obs.obs_key("autotrade.fast_exit_check", "max_delay_ms")) >= 2900
    assert "after it was scheduled" in caplog.text

    on_time = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=1.9)).isoformat()
    obs.on_task_prerun(task=_Task("autotrade.fast_exit_check", expires=on_time))
    assert cache.get(obs.obs_key("autotrade.fast_exit_check", "late")) == 1    # unchanged
    assert cache.get(obs.obs_key("autotrade.fast_exit_check", "last_delay_ms")) < 500


def test_observability_never_raises_into_the_task(obs, monkeypatch):
    """A broken cache must not fail the exit check it is measuring."""
    from django.core.cache import cache

    def boom(*a, **k):
        raise ConnectionError("cache down")

    monkeypatch.setattr(cache, "set", boom)
    monkeypatch.setattr(cache, "add", boom)
    t = _Task("autotrade.fast_exit_check", expires=datetime.datetime.now(datetime.timezone.utc).isoformat())
    obs.on_task_prerun(task=t)
    obs.on_task_revoked(sender=t, expired=True)


@pytest.mark.django_db
def test_failed_run_does_not_block_the_next_exit_check(monkeypatch):
    """The per-run lock is released even when a run raises, so a failure
    cannot suppress the following checks."""
    from django.core.cache import cache

    from autotrade import tasks

    cache.delete("fast_exit_check:run")
    monkeypatch.setattr(tasks, "_is_market_hours", lambda: True)

    class Boom:
        def filter(self, **kw):
            raise RuntimeError("db hiccup")

    import autotrade.models as models

    monkeypatch.setattr(models.AutoTrade, "objects", Boom())
    with pytest.raises(RuntimeError):
        tasks.fast_exit_check()
    assert cache.get("fast_exit_check:run") is None
    monkeypatch.undo()
    monkeypatch.setattr(tasks, "_is_market_hours", lambda: True)
    assert tasks.fast_exit_check().startswith("checked")
    cache.delete("fast_exit_check:run")
