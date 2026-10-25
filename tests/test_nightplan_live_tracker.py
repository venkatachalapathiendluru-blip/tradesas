"""NIGHTPLAN signals are never booked intraday by the live tracker (S433, 13 Oct 2026).

S433 (SENSEX 72500 CE, NIGHTPLAN, 14:00, "exits at open on Wednesday") was marked
WIN_T1 +42.2 % by accounts.track_live_signal_outcomes at 14:35 the SAME day.
The resolver's documented rule (accounts/tasks.py, resolve_signal_outcomes) is
that an overnight plan stays PENDING on its own day and is resolved after the
next trading session. These tests pin both halves of that rule.
"""
import datetime
from unittest.mock import patch

import pytest
import pytz

from accounts.models import TradeSignal

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
SIGNAL_AT = IST.localize(datetime.datetime(2026, 10, 13, 14, 0, 7))   # S433 generated_at
TRACK_AT = IST.localize(datetime.datetime(2026, 10, 13, 14, 35))      # S433 was booked here


def _signal(source, *, at=SIGNAL_AT, **kw):
    base = dict(index="SENSEX", direction="CE", confidence="LOW", confidence_score=58,
                spot=72531.35, atm=72500, strike=72500, entry_lo=401.7, entry_hi=426.5,
                target1=559.0, target2=683.3, stop_loss=310.6, signal_type="SWING",
                strategy_source=source, outcome="PENDING",
                expiry=datetime.date(2026, 10, 15), instrument_key="BSE_FO|72500CE")
    base.update(kw)
    sig = TradeSignal.objects.create(**base)
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=at)
    sig.refresh_from_db()
    return sig


@pytest.fixture
def clock(monkeypatch):
    """Controlled clock: timezone.now() returns whatever `set` was given."""
    state = {"now": TRACK_AT}
    monkeypatch.setattr("django.utils.timezone.now", lambda: state["now"])
    return state


def _track(ltp):
    from accounts.tasks import track_live_signal_outcomes

    with patch("accounts.tasks._live_strike_ltp", return_value=ltp):
        return track_live_signal_outcomes()


def test_s433_nightplan_target_touch_is_not_booked_intraday(clock):
    plan = _signal("NIGHTPLAN")
    _track(588.75)                       # S433's recorded LTP at 14:35, above T1 559
    plan.refresh_from_db()
    assert plan.outcome == "PENDING"
    assert plan.pnl_pct is None and plan.exit_price is None and plan.resolved_at is None


def test_nightplan_stop_touch_is_not_booked_intraday(clock):
    plan = _signal("NIGHTPLAN")
    _track(300.0)                        # below SL 310.6
    plan.refresh_from_db()
    assert plan.outcome == "PENDING"


@pytest.mark.parametrize("source", ["TREND", "SMARTMONEY"])
def test_intraday_engines_are_still_tracked_live(clock, source):
    """The exclusion is NIGHTPLAN-only: same contract, same tick, other engines resolve."""
    sig = _signal(source)
    _track(588.75)
    sig.refresh_from_db()
    assert sig.outcome == "WIN_T1" and "T1 HIT LIVE" in sig.resolution_note


def test_resolver_leaves_nightplan_pending_on_its_own_day(clock):
    from accounts import tasks

    clock["now"] = IST.localize(datetime.datetime(2026, 10, 13, 15, 45))
    plan = _signal("NIGHTPLAN")
    with patch.object(tasks, "_record_event_move"), \
         patch.object(tasks, "_overnight_close") as overnight:
        tasks.resolve_signal_outcomes()
    plan.refresh_from_db()
    assert plan.outcome == "PENDING"
    overnight.assert_not_called()


def test_resolver_settles_nightplan_after_the_next_session(clock):
    """Legitimate next-session resolution still happens (yfinance mocked)."""
    from accounts import tasks

    clock["now"] = IST.localize(datetime.datetime(2026, 10, 14, 15, 45))
    plan = _signal("NIGHTPLAN")
    next_day = datetime.date(2026, 10, 14)
    with patch.object(tasks, "_record_event_move"), \
         patch.object(tasks, "_overnight_close", return_value=(73200.0, 0.14, next_day)) as overnight, \
         patch.object(tasks, "_check_intraday_sl_hit", return_value=(False, None)):
        tasks.resolve_signal_outcomes()
    plan.refresh_from_db()
    overnight.assert_called_once()
    assert plan.outcome != "PENDING"
    assert "backdated" in plan.resolution_note        # resolved as a past-day signal


def test_live_tracker_ignores_yesterdays_nightplan_during_the_exit_session(clock):
    """During the next session the plan is not tracked live either; only the
    resolver settles it after that session."""
    clock["now"] = IST.localize(datetime.datetime(2026, 10, 14, 10, 0))
    plan = _signal("NIGHTPLAN")
    _track(700.0)
    plan.refresh_from_db()
    assert plan.outcome == "PENDING"
