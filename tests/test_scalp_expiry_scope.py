"""The 15-minute scalp hold applies only to the SCALP engine.

VOLPROFILE / SMARTMONEY / OCCHAIN signals are stored with signal_type="SCALP"
but publish intraday-sized targets; they must not be auto-expired at 15 minutes
(that also tripped the per-engine circuit breaker).  They stay PENDING for the
live T1/SL tracker and the EOD resolver.
"""
import datetime
from unittest.mock import patch

import pytest
import pytz

from accounts.models import TradeSignal

pytestmark = [pytest.mark.django_db]

IST = pytz.timezone("Asia/Kolkata")
NOW = IST.localize(datetime.datetime(2026, 9, 29, 11, 0))  # Tuesday, market hours


def _signal(source):
    sig = TradeSignal.objects.create(
        index="NIFTY", direction="CE", confidence="MEDIUM", confidence_score=60,
        spot=24000.0, atm=24000, strike=24000, entry_lo=100.0, entry_hi=102.0,
        target1=125.0, target2=150.0, stop_loss=80.0, signal_type="SCALP",
        strategy_source=source, outcome="PENDING",
        valid_until=NOW + datetime.timedelta(hours=4),
    )
    TradeSignal.objects.filter(pk=sig.pk).update(generated_at=NOW - datetime.timedelta(minutes=30))
    return sig


@pytest.fixture
def market_at_11(monkeypatch):
    monkeypatch.setattr("django.utils.timezone.now", lambda: NOW)


@pytest.mark.parametrize("source", ["VOLPROFILE", "SMARTMONEY", "OCCHAIN"])
def test_intraday_engines_not_expired_at_15_minutes(source, market_at_11):
    from accounts.tasks import track_live_signal_outcomes

    scalp = _signal("SCALP")
    other = _signal(source)
    # Live premium between SL and T1: neither stop nor target is hit.
    with patch("accounts.tasks._live_strike_ltp", return_value=101.0):
        track_live_signal_outcomes()
    scalp.refresh_from_db()
    other.refresh_from_db()
    assert scalp.outcome == "EXPIRED" and "Scalp auto-expired" in scalp.resolution_note
    assert other.outcome == "PENDING"


def test_intraday_engine_still_resolves_on_its_own_target(market_at_11):
    from accounts.tasks import track_live_signal_outcomes

    sig = _signal("VOLPROFILE")
    with patch("accounts.tasks._live_strike_ltp", return_value=126.0):
        track_live_signal_outcomes()
    sig.refresh_from_db()
    assert sig.outcome in ("WIN_T1", "WIN_T2")
