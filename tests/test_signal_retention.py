"""accounts.cleanup_old_signals keeps RETAIN_SIGNALS_DAYS of history (was 7)."""
import datetime as dt

import pytest
from django.utils import timezone


def _sig(age_days):
    from accounts.models import TradeSignal

    s = TradeSignal.objects.create(index="NIFTY", direction="CE", confidence="HIGH", confidence_score=70,
                                   spot=22600, atm=22600, strike=22600, entry_lo=100, entry_hi=105,
                                   stop_loss=88, target1=115, target2=130)
    TradeSignal.objects.filter(pk=s.pk).update(generated_at=timezone.now() - dt.timedelta(days=age_days))
    return s.pk


@pytest.mark.django_db
def test_default_keeps_a_year(settings):
    from accounts.models import TradeSignal
    from accounts.tasks import cleanup_old_signals

    settings.RETAIN_SIGNALS_DAYS = 365
    week, month, old = _sig(8), _sig(40), _sig(400)
    cleanup_old_signals()
    left = set(TradeSignal.objects.values_list("pk", flat=True))
    assert {week, month} <= left and old not in left


@pytest.mark.django_db
def test_zero_disables_deletion(settings):
    from accounts.models import TradeSignal
    from accounts.tasks import cleanup_old_signals

    settings.RETAIN_SIGNALS_DAYS = 0
    old = _sig(4000)
    assert "disabled" in cleanup_old_signals()
    assert TradeSignal.objects.filter(pk=old).exists()
