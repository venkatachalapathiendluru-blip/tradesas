"""2026-09-30 SENSEX: CE signals fired into a reversal, beside a PE, on expiry eve."""

import datetime
from unittest import mock

import pytest
from django.utils import timezone

from accounts.models import TradeSignal
from marketdata import secondary_signal_tasks as sst
from marketdata.models import MarketRecord


def _setup(spot, ema20, high, low):
    patches = [
        mock.patch("optionchain.data_cache.get", return_value={"spot": spot}),
        mock.patch("marketdata.night_engine._compute_technicals", return_value={"ema20": ema20}),
        mock.patch.object(sst.cache, "get", return_value=[{"close": 1}]),
    ]
    MarketRecord.objects.create(index="SENSEX", interval="5m", date=timezone.localdate(),
                                hour=datetime.time(12, 45), open=high - 10, high=high,
                                low=low, close=high - 5)
    return patches


def _run(fn, *a, patches):
    for p in patches:
        p.start()
    try:
        return fn(*a)
    finally:
        for p in patches:
            p.stop()


@pytest.mark.django_db
def test_counter_trend_ce_blocked_after_reversal_from_high():
    # 14:00: spot 72,837, high 73,062 (-0.31%), EMA20 74,514
    p = _setup(72837, 74514, 73062, 72366)
    assert _run(sst._counter_trend_reversal_blocked, "SENSEX", "CE", patches=p) is True


@pytest.mark.django_db
def test_counter_trend_ce_allowed_while_rally_intact():
    # 12:20: spot 72,738, high so far 72,840 (-0.14%)
    p = _setup(72738, 74514, 72840, 72366)
    assert _run(sst._counter_trend_reversal_blocked, "SENSEX", "CE", patches=p) is False


@pytest.mark.django_db
def test_with_trend_pe_never_blocked_by_reversal_guard():
    p = _setup(72837, 74514, 73062, 72366)
    assert _run(sst._counter_trend_reversal_blocked, "SENSEX", "PE", patches=p) is False


@pytest.mark.django_db
def test_opposite_side_within_window_blocks():
    TradeSignal.objects.create(
        index="SENSEX", direction="PE", strategy_source="SCALP", confidence="HIGH",
        confidence_score=70, spot=72837, atm=72800, strike=72800, entry_lo=243,
        entry_hi=250, target1=263, target2=276, stop_loss=231, pcr=0.9, vix=13.4,
        outcome="PENDING",
    )
    assert sst._opposite_side_recent("SENSEX", "CE") is True
    assert sst._opposite_side_recent("SENSEX", "PE") is False
    assert sst._opposite_side_recent("NIFTY", "CE") is False
