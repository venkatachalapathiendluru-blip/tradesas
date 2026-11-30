"""SCALP maximum hold vs the execution path (S420 / S428, 12–13 Oct 2026).

Finding (2026-10-14): marketdata/scalp_engine.py publishes a manual trading plan
whose rules include "If T1 not hit in 15 min → exit at market"
(SCALP_HOLD_MIN = 15). That constant is read only by the signal grader
(accounts.tasks.track_live_signal_outcomes auto-expires the TradeSignal). The
paper/live trade itself is managed by autotrade.tasks._check_trade_inner, which
applies one platform-wide exit policy to every engine: T1 half-booking + trail,
SL, and TIME_STOP_MINUTES = 45 (deferred up to 90 min when the 5m/15m tape
supports the position). No execution code reads SCALP_HOLD_MIN.

These tests pin the CURRENT execution behaviour with a controlled clock and
mocked quotes, and the divergence between the grader and the trade. Choosing
which policy SCALP trades should follow is an owner decision; nothing here
changes either policy.
"""
import datetime
from unittest.mock import patch

import pytest
import pytz

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")


@pytest.fixture
def user(django_user_model):
    from autotrade.models import AutoTradeProfile

    u = django_user_model.objects.create_user("scalp_hold_user", password="x")
    AutoTradeProfile.objects.get_or_create(user=u)
    return u


def _scalp_signal(**kw):
    from accounts.models import TradeSignal

    base = dict(index="SENSEX", direction="PE", confidence="HIGH", confidence_score=90, spot=71917.06,
                atm=71900, strike=71900, entry_lo=464.4, entry_hi=473.8, target1=516.0, target2=562.9,
                stop_loss=436.3, signal_type="SCALP", strategy_source="SCALP", outcome="PENDING",
                expiry=datetime.date(2026, 10, 15), instrument_key="BSE_FO|71900PE")
    base.update(kw)
    return TradeSignal.objects.create(**base)


def _trade(user, sig, opened_at, **kw):
    from autotrade.models import AutoTrade

    base = dict(user=user, index=sig.index, strike=sig.strike, option_type=sig.direction, lots=1,
                lot_size=20, quantity=20, entry_price=475.82, sl_price=436.30, target_price=562.90,
                t1_price=516.00, status="OPEN", paper_trade=True, product_type="MIS",
                signal_ref=f"TradeSignal:{sig.id}")
    base.update(kw)
    t = AutoTrade.objects.create(**base)
    AutoTrade.objects.filter(pk=t.pk).update(created_at=opened_at)
    t.refresh_from_db()
    return t


def _run(trade, now, ltp, tape_supports=False):
    from autotrade import tasks

    with patch("django.utils.timezone.now", return_value=now), \
         patch.object(tasks, "_ltp_and_quote", return_value=(ltp, {})), \
         patch.object(tasks, "_mtf_tape", return_value="UP" if tape_supports else "DOWN"), \
         patch.object(tasks, "_tape_supports", return_value=tape_supports):
        tasks._check_trade_inner(trade)
    trade.refresh_from_db()
    return trade


S420_OPEN = IST.localize(datetime.datetime(2026, 10, 12, 12, 0, 10))


def test_engine_constant_is_the_documented_15_minutes():
    from marketdata.scalp_engine import SCALP_HOLD_MIN

    assert SCALP_HOLD_MIN == 15                          # policy unchanged by this work


def test_execution_does_not_read_the_scalp_hold():
    """Static evidence: no module under autotrade/ references SCALP_HOLD_MIN."""
    import pathlib

    root = pathlib.Path(__file__).resolve().parent.parent / "autotrade"
    hits = [p for p in root.rglob("*.py") if "SCALP_HOLD_MIN" in p.read_text(encoding="utf-8", errors="ignore")]
    assert hits == []


def test_s420_scalp_trade_stays_open_past_15_minutes_below_t1(user):
    """S420: at 12:15 (15 min) the premium (470.8 recorded) is below T1 and above SL —
    the trade is NOT exited; only the signal row is auto-expired by the grader."""
    sig = _scalp_signal()
    t = _trade(user, sig, S420_OPEN)
    t = _run(t, S420_OPEN + datetime.timedelta(minutes=16), 470.8)
    assert t.status == "OPEN"


def test_s420_then_stops_out_on_the_sl_at_31_minutes(user):
    sig = _scalp_signal()
    t = _trade(user, sig, S420_OPEN)
    t = _run(t, S420_OPEN + datetime.timedelta(minutes=31, seconds=32), 436.0)   # recorded trigger 436.0
    assert t.status == "CLOSED" and t.exit_reason == "SL"


S428_OPEN = IST.localize(datetime.datetime(2026, 10, 13, 9, 50, 5))


def _s428(user):
    sig = _scalp_signal(index="BANKNIFTY", direction="CE", strike=55300, entry_lo=754.8, entry_hi=770.0,
                        target1=800.5, target2=823.4, stop_loss=701.4, confidence="MEDIUM",
                        confidence_score=50, expiry=datetime.date(2026, 10, 27), instrument_key="NSE_FO|55300CE")
    return _trade(user, sig, S428_OPEN, index="BANKNIFTY", strike=55300, option_type="CE", lots=2,
                  lot_size=30, quantity=60, entry_price=767.27, sl_price=701.40, target_price=823.40,
                  t1_price=800.50)


def test_s428_held_until_the_generic_45_minute_time_stop(user):
    """S428: open at 19 min (the signal was auto-expired then at ₹755.5) and
    closed by TIME_STOP at 45 min (recorded LTP 716.7) when the tape did not support it."""
    t = _s428(user)
    t = _run(t, S428_OPEN + datetime.timedelta(minutes=19), 755.5)
    assert t.status == "OPEN"
    t = _run(t, S428_OPEN + datetime.timedelta(minutes=45), 716.7, tape_supports=False)
    assert t.status == "CLOSED" and t.exit_reason == "TIMESTOP"


def test_time_stop_is_deferred_up_to_90_minutes_when_the_tape_supports_the_trade(user):
    """Why a SCALP trade can stay open even longer than 45 min: the trend-aware deferral."""
    t = _s428(user)
    t = _run(t, S428_OPEN + datetime.timedelta(minutes=50), 760.0, tape_supports=True)
    assert t.status == "OPEN"
    t = _run(t, S428_OPEN + datetime.timedelta(minutes=91), 760.0, tape_supports=True)
    assert t.status == "CLOSED" and t.exit_reason == "TIMESTOP"


def test_grader_and_execution_diverge_on_the_same_scalp(user, monkeypatch):
    """At 16 min the grader books the SCALP signal EXPIRED while its trade stays OPEN —
    signal statistics and trade P&L measure different exit rules."""
    from accounts.tasks import track_live_signal_outcomes

    sig = _scalp_signal()
    from accounts.models import TradeSignal

    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=S420_OPEN)
    t = _trade(user, sig, S420_OPEN)
    now = S420_OPEN + datetime.timedelta(minutes=16)
    monkeypatch.setattr("django.utils.timezone.now", lambda: now)
    with patch("accounts.tasks._live_strike_ltp", return_value=470.8):
        track_live_signal_outcomes()
    sig.refresh_from_db()
    assert sig.outcome == "EXPIRED" and "Scalp auto-expired" in sig.resolution_note
    t = _run(t, now, 470.8)
    assert t.status == "OPEN"
