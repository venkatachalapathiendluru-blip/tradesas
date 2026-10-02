"""The IST trading day must win over the UTC date between 00:00 and 05:30 IST.

TIME_ZONE is Asia/Kolkata, so ``__date`` lookups are evaluated in IST while
``timezone.now().date()`` is the UTC date.  These pin the two consumers that
select "today" with ``timezone.localdate()``: at 01:30 IST on 30 Sep the UTC
date is still 29 Sep, and yesterday's IST rows must not be treated as today's.
"""
import datetime
from unittest.mock import patch

import pytest
import pytz
from django.utils import timezone

IST = pytz.timezone("Asia/Kolkata")
# 2026-09-30 01:30 IST == 2026-09-29 20:00 UTC.
NOW = IST.localize(datetime.datetime(2026, 9, 30, 1, 30))
YESTERDAY_IST = IST.localize(datetime.datetime(2026, 9, 29, 11, 0))
TODAY_IST_EARLY = IST.localize(datetime.datetime(2026, 9, 30, 0, 30))


@pytest.fixture
def frozen_now(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)
    assert NOW.astimezone(pytz.utc).date() != NOW.date()  # the boundary under test
    return NOW


def _trend_signal(at, direction="CE"):
    from accounts.models import TradeSignal

    sig = TradeSignal.objects.create(
        index="NIFTY", direction=direction, confidence="HIGH", confidence_score=80,
        spot=1.0, atm=1, strike=1, entry_lo=1, entry_hi=2, target1=3, target2=4,
        stop_loss=0.5, strategy_source="TREND",
        valid_until=at + datetime.timedelta(hours=6),
    )
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=at)
    return sig


@pytest.mark.django_db
def test_algo_engine_does_not_take_yesterdays_ist_signal_as_today(frozen_now):
    from strategy.algo_engine import _signal_direction

    _trend_signal(YESTERDAY_IST, direction="PE")
    assert timezone.localdate() == datetime.date(2026, 9, 30)
    assert _signal_direction("NIFTY") is None


@pytest.mark.django_db
def test_algo_engine_sees_todays_ist_signal_before_0530(frozen_now):
    from strategy.algo_engine import _signal_direction

    _trend_signal(YESTERDAY_IST, direction="PE")
    _trend_signal(TODAY_IST_EARLY, direction="CE")
    assert _signal_direction("NIFTY") == "CE"


@pytest.mark.django_db
def test_paper_dedupe_uses_ist_day_before_0530(frozen_now):
    from django.contrib.auth.models import User

    from autotrade.models import AutoTrade, AutoTradeProfile
    from autotrade.tasks import paper_trade_signal

    user = User.objects.create_user("ist_dedupe")
    AutoTradeProfile.objects.create(user=user, virtual_balance=1_000_000,
                                    max_open_trades=5, enabled=True)
    existing = AutoTrade.objects.create(
        user=user, index="NIFTY", strike=23250, option_type="CE", paper_trade=True,
        status="OPEN", instrument_token="NSE_FO|100", product_type="MIS",
    )
    # Created earlier on the same IST day (still the previous UTC date).
    AutoTrade.objects.filter(pk=existing.pk).update(created_at=TODAY_IST_EARLY)

    with patch("autotrade.services.engine_weights.get_engine_weight",
               return_value={"weight": 1, "reason": ""}), \
         patch("autotrade.tasks._get_live_ltp", return_value=105.0):
        result = paper_trade_signal.run(
            index="NIFTY", strike=23250, option_type="CE",
            entry_price=105, sl_price=78, target_price=140,
        )

    assert "created 0" in str(result)
    assert AutoTrade.objects.filter(user=user, strike=23250).count() == 1
