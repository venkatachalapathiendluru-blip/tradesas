"""Entry gates added after the 14 Oct 2026 outage (Celery down 09:01–11:07).

1. No new auto/live entry while the SL/target checker is not running:
   the War Room page opened NIFTY 22750 CE at ₹244.50 with a ₹223.50 stop,
   nothing watched it for 82 min, and it closed at ₹119.63 (−₹8,117).
2. A queued TradeSignal entry that is no longer valid is dropped: the 09:44
   SCALP sat in the queue and opened paper trades at 11:06 at half the price.
"""
import json
import time
from datetime import timedelta
from unittest import mock

import pytest
from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import RequestFactory
from django.utils import timezone

from accounts.models import TradeSignal
from autotrade.models import AutoTrade, AutoTradeProfile
from autotrade.services import execution_guard as G

HB = G.EXIT_MONITOR_HB_KEY


@pytest.fixture
def no_heartbeat():
    cache.delete(HB)
    yield
    cache.delete(HB)


# ── check_exit_monitor ───────────────────────────────────────────────────────

@pytest.mark.exit_monitor
def test_missing_heartbeat_blocks(no_heartbeat):
    ok, why = G.check_exit_monitor()
    assert not ok and "not running" in why


@pytest.mark.exit_monitor
def test_fresh_heartbeat_allows(no_heartbeat):
    cache.set(HB, time.time() - 5, 3600)
    assert G.check_exit_monitor() == (True, "")


@pytest.mark.exit_monitor
def test_stale_heartbeat_blocks(no_heartbeat):
    cache.set(HB, time.time() - (G.EXIT_MONITOR_STALE_S + 30), 3600)
    ok, why = G.check_exit_monitor()
    assert not ok and "last ran" in why


@pytest.mark.exit_monitor
def test_cache_error_fails_closed():
    with mock.patch("django.core.cache.cache.get", side_effect=RuntimeError("redis down")):
        assert G.check_exit_monitor()[0] is False


# ── War Room auto entry (quick_execute) ──────────────────────────────────────

@pytest.fixture
def user(db):
    u = get_user_model().objects.create_user("gate_user", password="x")
    AutoTradeProfile.objects.create(user=u, paper_mode=True, indices="NIFTY",
                                    max_open_trades=1, lots_per_trade=1)
    return u


def _sig(minutes_ago=1, source="VOLPROFILE", signal_type=None, outcome="PENDING"):
    kw = {"signal_type": signal_type} if signal_type else {}
    s = TradeSignal.objects.create(
        index="NIFTY", direction="CE", strategy_source=source, confidence="HIGH",
        confidence_score=80, spot=24000, atm=24000, strike=24000, entry_lo=100,
        entry_hi=110, target1=135, target2=150, stop_loss=70, pcr=1.0, vix=14.0,
        outcome=outcome, **kw,
    )
    # generated_at is auto_now_add — backdate after create
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=timezone.now() - timedelta(minutes=minutes_ago))
    s.refresh_from_db()
    return s


def _post(user, ref, paper=True):
    from autotrade.api_views import quick_execute

    r = RequestFactory().post(
        "/autotrade/api/quick-execute/", content_type="application/json",
        data=json.dumps({"index": "NIFTY", "strike": 24000, "option_type": "CE",
                         "entry_price": 105, "paper": paper, "lots": 1, "signal_ref": ref}),
    )
    r.user = user
    with mock.patch("autotrade.api_views._entries_allowed_now", return_value=(True, "")):
        return quick_execute(r)


@pytest.mark.django_db
@pytest.mark.exit_monitor
def test_war_room_auto_entry_refused_without_exit_monitor(user, no_heartbeat):
    s = _sig()
    resp = _post(user, f"WAR_ROOM_AUTO:VOLPROFILE:{s.pk}")
    assert resp.status_code == 503 and b"SL/target monitor" in resp.content
    assert AutoTrade.objects.count() == 0


@pytest.mark.django_db
@pytest.mark.exit_monitor
def test_live_manual_entry_refused_without_exit_monitor(user, no_heartbeat):
    # A Live account — a Paper account's live request is refused earlier (H1).
    AutoTradeProfile.objects.filter(user=user).update(paper_mode=False)
    resp = _post(user, "MANUAL", paper=False)
    assert resp.status_code == 503 and b"SL/target monitor" in resp.content


# ── Celery entry tasks ───────────────────────────────────────────────────────

def _paper(ref):
    from autotrade.tasks import paper_trade_signal

    return paper_trade_signal(index="NIFTY", strike=24000, option_type="CE", entry_price=100,
                              sl_price=70, target_price=150, signal_ref=ref,
                              expiry="2026-10-20", instrument_key="NSE_FO|1", lot_size=65)


@pytest.mark.django_db
@pytest.mark.exit_monitor
def test_paper_task_skips_without_exit_monitor(user, no_heartbeat):
    s = _sig()
    assert "SL/target monitor" in _paper(f"TradeSignal:{s.pk}")
    assert AutoTrade.objects.count() == 0


@pytest.mark.django_db
def test_paper_task_drops_queued_scalp_older_than_window(user):
    s = _sig(minutes_ago=82, source="SCALP", signal_type="SCALP")
    assert "Scalp entry window has expired" in _paper(f"TradeSignal:{s.pk}")
    assert AutoTrade.objects.count() == 0


@pytest.mark.django_db
def test_paper_task_drops_resolved_signal(user):
    s = _sig(outcome="LOSS")
    assert "already resolved" in _paper(f"TradeSignal:{s.pk}")


@pytest.mark.django_db
def test_execute_task_drops_queued_scalp(user):
    from autotrade.tasks import execute_auto_trade

    s = _sig(minutes_ago=82, source="SCALP", signal_type="SCALP")
    with mock.patch("autotrade.services.fast_orders.run_fast_execute") as fast:
        out = execute_auto_trade(index="NIFTY", strike=24000, option_type="CE", entry_price=100,
                                 sl_price=70, target_price=150, signal_ref=f"TradeSignal:{s.pk}",
                                 strategy_source="SCALP", expiry="2026-10-20",
                                 instrument_key="NSE_FO|1", lot_size=65)
    assert out == 0 and not fast.called


def test_non_signal_refs_are_not_age_checked():
    from autotrade.tasks import _signal_entry_closed_reason

    assert _signal_entry_closed_reason("MANUAL") is None
    assert _signal_entry_closed_reason("") is None
