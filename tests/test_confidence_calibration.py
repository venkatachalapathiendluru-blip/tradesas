"""Calibrated confidence (accounts/confidence_calibration.py)."""
import datetime as dt

import pytest
import pytz
from django.utils import timezone

pytestmark = [pytest.mark.calibration, pytest.mark.django_db]
IST = pytz.timezone("Asia/Kolkata")


def _sig(src, pnl, hour, vix=15.0, i=0):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", strike=22500 + i, spot=22500,
                                   atm=22500, pcr=1.0, vix=vix, entry_lo=100, entry_hi=103, stop_loss=90,
                                   target1=120, target2=140, strategy_source=src,
                                   outcome="WIN_T1" if pnl > 0 else "LOSS", pnl_pct=pnl)
    at = IST.localize(dt.datetime.combine(timezone.localdate() - dt.timedelta(days=2), dt.time(hour, 30)))
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=at)


def test_buckets():
    from accounts.confidence_calibration import hour_bucket, vix_regime

    assert hour_bucket(IST.localize(dt.datetime(2026, 10, 12, 10, 0))) == "open"
    assert hour_bucket(IST.localize(dt.datetime(2026, 10, 12, 14, 0))) == "late"
    assert vix_regime(12) == "calm" and vix_regime(None) == "normal" and vix_regime(19) == "fear"


def test_small_cell_shrinks_and_never_blocks():
    from accounts.confidence_calibration import calibrate, should_block, table

    for i in range(3):
        _sig("SCALP", -10, 10, i=i)
    t = table(refresh=True)
    at = IST.localize(dt.datetime(2026, 10, 12, 10, 0))
    c = calibrate("SCALP", at, 15, t)
    assert c["n"] == 3 and 0.2 < c["p"] < 0.5          # 0/3 pulled toward the prior, not 0 %
    assert should_block("SCALP", at, 15)[0] is False


def test_well_sampled_losing_cell_blocks():
    from accounts.confidence_calibration import should_block, table

    for i in range(25):
        _sig("TREND", 12 if i < 4 else -10, 14, i=i)     # 4/25 wins in the late cell
    for i in range(25, 45):
        _sig("TREND", 12, 10, i=i)                        # mornings fine
    table(refresh=True)
    late = IST.localize(dt.datetime(2026, 10, 12, 14, 0))
    morning = IST.localize(dt.datetime(2026, 10, 12, 10, 0))
    assert should_block("TREND", late, 15)[0] is True
    assert should_block("TREND", morning, 15)[0] is False
